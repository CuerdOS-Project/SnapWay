#!/usr/bin/env python3
"""
SnapWay — Helper de xdg-desktop-portal (GNOME, KDE Plasma, COSMIC… en Wayland)

Se ejecuta como subproceso para que la sesión D-Bus del portal viva mientras dure
la grabación (si el proceso muere, el portal cierra la sesión de forma limpia).

Uso:
  portal_helper.py screenshot <destino.png> [--interactive]
  portal_helper.py screencast '<json>'

JSON de screencast:
  {"fps": 30, "cursor": true, "max_w": 1920, "max_h": 1080,
   "restore_token": "...", "persist": true, "monitor_only": true,
   "ffmpeg": ["ffmpeg", "-y", "-f", "rawvideo", ..., "-video_size", "{W}x{H}", ...]}
  Los marcadores {W} y {H} se sustituyen por el tamaño real tras escalar.

Eventos (una línea JSON por stdout, solo en screencast):
  {"event": "selected", "node": N, "type": 1|2|4, "size": [w, h], "pos": [x, y] | null}
      el usuario ya eligió en el diálogo del sistema (type: 1 monitor, 2 ventana)
  {"event": "token", "value": "..."}
      token de restauración (si el portal lo da): permite repetir la misma elección sin diálogo
  {"event": "recording", "width": W, "height": H}
      la captura está en marcha

Flujo: portal ScreenCast → nodo PipeWire → GStreamer (pipewiresrc, I420 crudo)
       → stdin de ffmpeg (que codifica con los mismos ajustes que el resto de backends).
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import time

import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

BUS_NAME  = "org.freedesktop.portal.Desktop"
OBJ_PATH  = "/org/freedesktop/portal/desktop"
IFACE_REQ = "org.freedesktop.portal.Request"
IFACE_SES = "org.freedesktop.portal.Session"
IFACE_SC  = "org.freedesktop.portal.ScreenCast"
IFACE_SS  = "org.freedesktop.portal.Screenshot"

EXIT_CANCELLED = 3


def emit(event, **data):
    print(json.dumps({"event": event, **data}), flush=True)


class PortalError(Exception):
    pass


class Cancelled(Exception):
    pass


class Portal:
    def __init__(self, abort=None):
        self._abort = abort or (lambda: False)
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.loop = GLib.MainLoop()
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self._n = 0

    def _poll_abort(self):
        if self._abort():
            self.loop.quit()
        return True

    def token(self):
        self._n += 1
        return f"snapway{os.getpid()}_{self._n}"

    def request(self, iface, method, build_params, timeout=300):
        """
        Llama a un método del portal y espera su señal Response.
        build_params(handle_token) → GLib.Variant con los argumentos.
        Devuelve el dict de resultados; lanza Cancelled / PortalError.
        """
        tok = self.token()
        req_path = f"{OBJ_PATH}/request/{self.sender}/{tok}"
        out = {}

        def on_response(_c, _s, _p, _i, _sig, params):
            out["code"], out["res"] = params.unpack()
            self.loop.quit()

        sub = self.bus.signal_subscribe(
            BUS_NAME, IFACE_REQ, "Response", req_path, None,
            Gio.DBusSignalFlags.NONE, on_response)
        timer = poll = None
        try:
            self.bus.call_sync(BUS_NAME, OBJ_PATH, iface, method,
                               build_params(tok), None,
                               Gio.DBusCallFlags.NONE, -1, None)
            timer = GLib.timeout_add_seconds(timeout, self.loop.quit)
            poll = GLib.timeout_add(200, self._poll_abort)
            self.loop.run()
        finally:
            self.bus.signal_unsubscribe(sub)
            if poll is not None:
                GLib.source_remove(poll)
            if timer is not None and "code" in out:
                GLib.source_remove(timer)
        if "code" not in out and self._abort():
            raise Cancelled()
        if "code" not in out:
            raise PortalError(f"{iface}.{method}: tiempo de espera agotado")
        if out["code"] == 1:
            raise Cancelled()
        if out["code"] != 0:
            raise PortalError(f"{iface}.{method}: el portal respondió con error ({out['code']})")
        return out["res"]

    def get_property(self, iface, name, default=0):
        try:
            r = self.bus.call_sync(
                BUS_NAME, OBJ_PATH, "org.freedesktop.DBus.Properties", "Get",
                GLib.Variant("(ss)", (iface, name)), None,
                Gio.DBusCallFlags.NONE, 2000, None)
            return r.unpack()[0]
        except Exception:
            return default

    def close_session(self, session_handle):
        try:
            self.bus.call_sync(BUS_NAME, session_handle, IFACE_SES, "Close",
                               None, None, Gio.DBusCallFlags.NONE, 2000, None)
        except Exception:
            pass


# ── Captura de pantalla ────────────────────────────────────────────────────

def cmd_screenshot(dest, interactive):
    p = Portal()

    def params(tok):
        opts = {"handle_token": GLib.Variant("s", tok),
                "interactive": GLib.Variant("b", bool(interactive))}
        return GLib.Variant("(sa{sv})", ("", opts))

    res = p.request(IFACE_SS, "Screenshot", params)
    uri = res.get("uri")
    if not uri:
        raise PortalError("el portal no devolvió ninguna imagen")
    src = GLib.filename_from_uri(uri)[0]
    shutil.copyfile(src, dest)
    try:
        os.remove(src)       # el portal deja una copia en ~/Pictures; la nuestra es temporal
    except OSError:
        pass
    print(dest)
    return 0


# ── Grabación de pantalla ──────────────────────────────────────────────────

def _fit(w, h, max_w, max_h):
    """
    Escala dentro de (max_w, max_h) sin upscale. El ancho es múltiplo de 8: GStreamer
    alinea los strides de I420 a 4 bytes y ffmpeg espera filas contiguas, así que con
    otro ancho (áreas y ventanas) las filas se desplazan y el vídeo sale roto.
    """
    k = min(1.0, max_w / w, max_h / h)
    nw, nh = int(w * k), int(h * k)
    return max(8, nw - nw % 8), max(2, nh - nh % 2)


def cmd_screencast(cfg):
    stop = {"flag": False}

    def _sig(_n, _f):
        stop["flag"] = True
    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)

    p = Portal(abort=lambda: stop["flag"])
    session_handle = None
    gst = ff = None

    try:
        # 1. Sesión
        def p_create(tok):
            return GLib.Variant("(a{sv})", ({
                "handle_token": GLib.Variant("s", tok),
                "session_handle_token": GLib.Variant("s", tok + "_s"),
            },))
        session_handle = p.request(IFACE_SC, "CreateSession", p_create)["session_handle"]

        # 2. Qué compartir (pantalla o ventana; lo elige el usuario en el diálogo del sistema)
        modes = p.get_property(IFACE_SC, "AvailableCursorModes", 0)

        def p_select(tok):
            opts = {"handle_token": GLib.Variant("s", tok),
                    "types": GLib.Variant("u", 1 if cfg.get("monitor_only") else 3),  # 1 monitor | 2 ventana
                    "multiple": GLib.Variant("b", False)}
            if cfg.get("persist"):                          # portal v4+: recordar la elección
                opts["persist_mode"] = GLib.Variant("u", 2)
                if cfg.get("restore_token"):
                    opts["restore_token"] = GLib.Variant("s", str(cfg["restore_token"]))
            want = 2 if cfg.get("cursor") else 1            # 2 embebido, 1 oculto
            if modes & want:
                opts["cursor_mode"] = GLib.Variant("u", want)
            return GLib.Variant("(oa{sv})", (session_handle, opts))
        p.request(IFACE_SC, "SelectSources", p_select)

        # 3. Start → aquí el compositor muestra su selector
        def p_start(tok):
            return GLib.Variant("(osa{sv})", (
                session_handle, "", {"handle_token": GLib.Variant("s", tok)}))
        res = p.request(IFACE_SC, "Start", p_start)
        if cfg.get("persist") and res.get("restore_token"):
            emit("token", value=str(res["restore_token"]))
        streams = res.get("streams") or []
        if not streams:
            raise PortalError("el portal no devolvió ningún flujo de vídeo")
        node_id, props = streams[0]
        size = props.get("size")
        if not size:
            raise PortalError("el portal no informó el tamaño de la pantalla")
        pos = props.get("position")
        emit("selected", node=node_id, type=props.get("source_type"),
             size=list(size), pos=list(pos) if pos else None)
        w, h = _fit(size[0], size[1], int(cfg.get("max_w", 1920)), int(cfg.get("max_h", 1080)))
        fps = int(cfg.get("fps", 30))

        # 4. Descriptor de PipeWire
        reply, fdlist = p.bus.call_with_unix_fd_list_sync(
            BUS_NAME, OBJ_PATH, IFACE_SC, "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (session_handle, {})),
            GLib.VariantType("(h)"), Gio.DBusCallFlags.NONE, -1, None, None)
        fd = fdlist.get(reply.unpack()[0])

        # 5. GStreamer → ffmpeg
        gst_cmd = [
            "gst-launch-1.0", "-q", "-e",
            "pipewiresrc", f"fd={fd}", f"path={node_id}",
            "do-timestamp=true", "keepalive-time=1000", "!",
            # hilo propio para la conversión: pipewiresrc no espera al escalado
            "queue", "max-size-buffers=3", "max-size-bytes=0", "max-size-time=0",
            "leaky=downstream", "!",
            "videoconvert", "!", "videoscale", "add-borders=true", "!", "videorate", "!",
            f"video/x-raw,format=I420,width={w},height={h},framerate={fps}/1", "!",
            # colchón (~0,5 s) para absorber picos del codificador; el límite por
            # bytes por defecto (10 MB) equivalía a solo 3 fotogramas de 1080p
            "queue", f"max-size-buffers={max(8, fps // 2)}", "max-size-bytes=0",
            "max-size-time=0", "leaky=downstream", "!",
            "fdsink", "fd=1",
        ]
        ff_cmd = [a.replace("{W}", str(w)).replace("{H}", str(h)) for a in cfg["ffmpeg"]]

        ff = subprocess.Popen(ff_cmd, stdin=subprocess.PIPE)
        # Pipe mayor (por defecto 64 KB < 1 fotograma): menos bloqueos entre gst y ffmpeg
        try:
            import fcntl
            for sz in (8 << 20, 4 << 20, 1 << 20):
                try:
                    fcntl.fcntl(ff.stdin.fileno(), 1031, sz)      # F_SETPIPE_SZ
                    break
                except OSError:
                    continue
        except ImportError:
            pass
        gst = subprocess.Popen(gst_cmd, stdout=ff.stdin, pass_fds=(fd,))
        ff.stdin.close()       # la copia viva ahora es solo la de gst
        emit("recording", width=w, height=h)

        while not stop["flag"]:
            if gst.poll() is not None or ff.poll() is not None:
                break
            time.sleep(0.2)

        # 6. Parada limpia: EOS en gst → EOF en ffmpeg → ffmpeg cierra el contenedor
        if gst.poll() is None:
            gst.send_signal(signal.SIGINT)
            try:
                gst.wait(timeout=8)
            except subprocess.TimeoutExpired:
                gst.kill()
        try:
            ff.wait(timeout=30)
        except subprocess.TimeoutExpired:
            ff.send_signal(signal.SIGINT)
            try:
                ff.wait(timeout=10)
            except subprocess.TimeoutExpired:
                ff.kill()
        return ff.returncode or 0

    finally:
        for proc in (gst, ff):
            if proc is not None and proc.poll() is None:
                proc.kill()
        if session_handle:
            p.close_session(session_handle)


def main(argv):
    try:
        if len(argv) >= 3 and argv[1] == "screenshot":
            return cmd_screenshot(argv[2], "--interactive" in argv[3:])
        if len(argv) >= 3 and argv[1] == "screencast":
            return cmd_screencast(json.loads(argv[2]))
        print("uso: portal_helper.py screenshot <dest> [--interactive] | screencast '<json>'",
              file=sys.stderr)
        return 2
    except Cancelled:
        print("Selección cancelada.", file=sys.stderr)
        return EXIT_CANCELLED
    except PortalError as e:
        print(f"Error del portal: {e}", file=sys.stderr)
        return 1
    except GLib.Error as e:
        print(f"Error D-Bus: {e.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
