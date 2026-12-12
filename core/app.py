"""Arranque de SnapWay: argumentos de línea de órdenes, instancia única y ventana principal."""
import argparse
import fcntl
import os
import subprocess
import sys

from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from core.meta import __version__, APP_NAME
from core import capturelock, codecs, compat, desktop, envcfg, ipc, lastcapture
from core.config import cfg_load
from core.hotkeys import CLI_COMMANDS
from core.i18n import T
from core.paths import ICON_PATH

LOCK_PATH = f"/tmp/snapway-{os.getuid()}.lock"

_QUICK_CAPTURE_MODES = {"capture": "screen", "capture-screen": "screen",
                        "capture-area": "area", "capture-window": "window"}


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="snapway", description="Estación para grabar vídeo y audio y capturar la pantalla en Linux.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Con SnapWay abierto, estos comandos controlan la instancia en ejecución.\n"
               "Si no está abierto, las capturas se hacen al instante sin abrir la ventana\n"
               "(solo la vista previa) y --record / --record-audio empiezan a grabar directamente;\n"
               "--pause y --mute no hacen nada sin una grabación en curso.\n"
               "Solo hay una captura a la vez: si ya hay una en curso, SnapWay avisa.\n\n"
               + envcfg.help_text())
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    parser.add_argument("--codecs", action="store_true",
                        help="mostrar los codecs y formatos que este ffmpeg puede usar y salir")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--show", dest="command", action="store_const", const="show",
                       help="traer la ventana al frente")
    help_for = {
        "capture": "captura con el modo elegido en la ventana",
        "capture-screen": "captura de pantalla completa",
        "capture-area": "captura de un área",
        "capture-window": "captura de la ventana activa",
        "record": "iniciar o detener la grabación",
        "record-audio": "iniciar o detener una grabación de solo audio",
        "pause": "pausar o reanudar la grabación",
        "mute": "silenciar o activar el micrófono durante la grabación",
    }
    for cmd in CLI_COMMANDS:
        group.add_argument(f"--{cmd}", dest="command", action="store_const", const=cmd,
                           help=help_for.get(cmd))
    return parser.parse_known_args(argv)       # lo que no es nuestro (-platform…) es de Qt


def _acquire_lock():
    """Lock exclusivo no bloqueante. Devuelve el fd, o None si otra instancia lo tiene."""
    try:
        fd = os.open(LOCK_PATH, os.O_CREAT | os.O_WRONLY, 0o600)
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.ftruncate(fd, 0)
        os.write(fd, str(os.getpid()).encode())
        return fd
    except OSError:
        return None


def _release_lock(fd):
    try:
        fcntl.lockf(fd, fcntl.LOCK_UN)
        os.close(fd)
    except OSError:
        pass


def _open_main_window():
    """Abre la ventana principal en un proceso aparte (o la trae al frente si ya existe)."""
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "snapway.py")
    subprocess.Popen([sys.executable, script, "--show"], start_new_session=True)


def _hold_clipboard():
    """Sin wl-copy/xclip, la imagen copiada vive solo mientras viva este proceso:
    se queda en segundo plano hasta que otra aplicación tome el portapapeles."""
    clipboard = QApplication.clipboard()
    loop = QEventLoop()
    timer = QTimer()
    timer.setInterval(1500)
    timer.timeout.connect(lambda: None if clipboard.ownsClipboard() else loop.quit())
    timer.start()
    loop.exec()


def _quick_capture(cfg, command):
    """Captura directa desde la línea de órdenes: sin construir la ventana principal.
    Hace la captura y enseña solo la vista previa."""
    from core.engine import CancelledError, PICTURES_DIR, do_screenshot, notify_send
    from ui.alerts import capture_busy
    from ui.preview import PreviewDialog

    lock = capturelock.CaptureLock()
    if not lock.acquire():                 # otra captura ganó la carrera
        capture_busy()
        return 0
    try:
        try:
            tmp, name = do_screenshot(_QUICK_CAPTURE_MODES[command], None,
                                      cfg.get("cursor", False), cfg.get("ss_fmt", "png"))
        except CancelledError:
            return 0
        except Exception as e:
            QMessageBox.critical(None, T.t("err_capture"), str(e))
            return 1
        return _quick_preview(cfg, tmp, name, lock, PreviewDialog, PICTURES_DIR, notify_send)
    finally:
        lock.release()


def _quick_preview(cfg, tmp, name, lock, PreviewDialog, PICTURES_DIR, notify_send):
    """Vista previa de una captura por comando. La captura sigue «en curso» (bloqueo
    tomado) hasta cerrarla; después se suelta, aunque el proceso aún espere al portapapeles."""

    # Mientras la vista previa está abierta la captura aún no está guardada: se anota
    # para que la ventana principal, si se abre ahora, lo muestre.
    lastcapture.write(lastcapture.PENDING, name=name)

    # «Abrir SnapWay» cierra la vista previa sin guardar y luego abre la ventana principal.
    dialog = PreviewDialog(None, tmp, cfg.get("ss_save_dir") or PICTURES_DIR, name,
                           on_open_app=_open_main_window)
    result = dialog.exec()
    lock.release()
    saved = dialog.get_saved_path()
    try:
        os.unlink(tmp)
    except OSError:
        pass
    if result == QDialog.DialogCode.Accepted and saved:
        lastcapture.write(lastcapture.SAVED, path=saved, name=name)
    elif result == QDialog.DialogCode.Accepted:
        lastcapture.write(lastcapture.COPIED, name=name)
    else:
        lastcapture.write(lastcapture.DISCARDED, name=name)
    if dialog.open_app_requested:
        _open_main_window()          # ya cerrada la vista previa y con el estado anotado
    if result == QDialog.DialogCode.Accepted and cfg.get("notify", True):
        notify_send(T.t("st_saved", f=os.path.basename(saved)) if saved else T.t("st_copied"))
    if dialog.holds_clipboard:
        _hold_clipboard()
    return 0


def main(argv=None):
    args, qt_args = _parse_args(sys.argv[1:] if argv is None else argv)

    if args.codecs:                      # informe por terminal: no hace falta Qt ni sesión gráfica
        lang = {**cfg_load(), **envcfg.from_environ()}.get("lang", "auto")
        T.setup(None if lang == "auto" else lang)
        print(codecs.format_report(codecs.summary(), T.t, compat.system_line(T.t)))
        return 0

    app = QApplication([sys.argv[0]] + qt_args)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName("CuerdOS")
    app.setDesktopFileName("snapway")          # asocia la ventana con snapway.desktop
    app.setWindowIcon(QIcon(ICON_PATH))
    desktop.apply_lxqt_integration(app)    # tema de iconos y estilo de LXQt si Qt no los trae

    # Variables SNAPWAY_*: por encima de la configuración guardada, sin modificarla.
    env = envcfg.from_environ()
    cfg = {**cfg_load(), **env}
    T.setup(None if cfg.get("lang", "auto") == "auto" else cfg["lang"])

    # Con una orden explícita, o con «una sola instancia» activada, se le habla a la
    # instancia que ya esté abierta en vez de abrir otra ventana.
    # Una captura a la vez: si ya hay una en curso (en la ventana o en otro proceso),
    # solo se avisa; no se reenvía ni se empieza otra.
    if args.command in _QUICK_CAPTURE_MODES and capturelock.is_busy():
        from ui.alerts import capture_busy
        capture_busy()
        return 0

    forward = args.command or ("show" if cfg.get("single_instance", False) else None)
    if forward and ipc.send_command(forward, env or None):
        return 0

    if args.command in ("pause", "mute"):
        print("snapway: no hay ninguna grabación en curso.", file=sys.stderr)
        return 0

    if compat.capture_method() == "none":
        err = QMessageBox(QMessageBox.Icon.Critical, T.t("no_session_title"), T.t("no_session_msg"))
        err.exec()
        return 1

    if args.command in _QUICK_CAPTURE_MODES:
        return _quick_capture(cfg, args.command)

    lock_fd = None
    if cfg.get("single_instance", False):
        lock_fd = _acquire_lock()
        if lock_fd is None:           # instancia sin socket (arrancó antes de activar la opción)
            QMessageBox.information(None, APP_NAME, T.t("single_instance_msg"))
            return 0

    # Consultas lentas (monitores, codecs, audio, dependencias) en paralelo, ya mientras
    # se importa y construye la ventana, en vez de una detrás de otra al abrirla.
    from core import engine
    engine.prewarm()

    from ui.mainwindow import SnapWayQt           # import tardío: arranque más rápido para órdenes ya entregadas
    window = SnapWayQt(env_overrides=env)

    server = ipc.CommandServer(window)
    if server.start():
        server.command.connect(window.handle_command)

    if args.command in ("record", "record-audio"):
        window.start_recording_on_launch(audio=args.command == "record-audio")
    else:
        window.show()

    ret = app.exec()
    server.stop()
    if lock_fd is not None:
        _release_lock(lock_fd)
    return ret
