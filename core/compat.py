"""
SnapWay — Compatibilidad
Detecta sesión (Wayland/X11), escritorio y qué método de captura sirve en cada caso.

Métodos de captura:
  wlroots  grim/slurp/wf-recorder   Sway, Hyprland, River, Wayfire, labwc, niri…
  portal   xdg-desktop-portal       GNOME, KDE Plasma, COSMIC y cualquier Wayland no-wlroots
  x11      ffmpeg x11grab (+slop opcional; si no, selector integrado)   Xfce, MATE, Cinnamon, LXQt, i3, KDE/GNOME en X11…
"""

import functools
import os
import shutil
import subprocess
import threading

_WLROOTS_MARKERS = ("sway", "hypr", "river", "wayfire", "labwc", "niri",
                    "dwl", "hikari", "cage", "mir", "wlroots")


def which(cmd):
    return shutil.which(cmd) is not None


def _cached(fn):
    """lru_cache de un solo valor, seguro entre hilos: si dos hilos piden lo mismo a la vez,
    el segundo espera al resultado del primero en vez de repetir una sonda lenta."""
    cached = functools.lru_cache(maxsize=1)(fn)
    lock = threading.Lock()

    @functools.wraps(fn)
    def wrapper():
        with lock:
            return cached()
    wrapper.cache_clear = cached.cache_clear
    return wrapper


def session_type():
    """'wayland' | 'x11' | 'unknown' (XDG_SESSION_TYPE, con fallback por variables)."""
    t = os.environ.get("XDG_SESSION_TYPE", "").lower()
    if t in ("wayland", "x11"):
        # XDG_SESSION_TYPE=x11 pero sin DISPLAY y con WAYLAND_DISPLAY → mentiría
        if t == "x11" and not os.environ.get("DISPLAY") and os.environ.get("WAYLAND_DISPLAY"):
            return "wayland"
        return t
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "unknown"


def desktop_name():
    """Nombre en minúsculas del escritorio (XDG_CURRENT_DESKTOP / DESKTOP_SESSION)."""
    xdg = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    ses = os.environ.get("DESKTOP_SESSION", "").lower()
    return (xdg + ":" + ses).strip(":")


def desktop_family():
    d = desktop_name()
    if os.environ.get("SWAYSOCK") or os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") \
            or os.environ.get("WAYFIRE_SOCKET") or os.environ.get("NIRI_SOCKET"):
        return "wlroots"
    if any(m in d for m in _WLROOTS_MARKERS):
        return "wlroots"
    if any(k in d for k in ("gnome", "unity", "budgie", "ubuntu")):
        return "gnome"
    if any(k in d for k in ("kde", "plasma")):
        return "kde"
    if "cosmic" in d:
        return "cosmic"
    if "lxqt" in d:
        return "lxqt"
    return "other"


def is_lxqt():
    """Sesión de LXQt (X11 con Openbox/KWin… o Wayland con labwc, KWin, Wayfire…)."""
    return "lxqt" in desktop_name()


def desktop_label():
    """Nombre del escritorio para mostrar (XDG_CURRENT_DESKTOP tal cual, o 'desconocido')."""
    return os.environ.get("XDG_CURRENT_DESKTOP") or os.environ.get("DESKTOP_SESSION") or "?"


def system_line(t):
    """Línea de diagnóstico: sesión, escritorio y método de captura (t = traductor)."""
    return t("rep_system", s=session_type(), d=desktop_label(), m=capture_method())


@_cached
def _grim_works():
    """
    Prueba funcional: ¿el compositor expone wlr-screencopy / ext-image-copy-capture?
    Captura 1 píxel. Es más fiable que adivinar por el nombre del escritorio.
    """
    if not which("grim"):
        return False
    try:
        r = subprocess.run(["grim", "-g", "0,0 1x1", "-t", "ppm", "-"],
                           capture_output=True, timeout=4)
        return r.returncode == 0 and bool(r.stdout)
    except Exception:
        return False


@_cached
def capture_method():
    """'wlroots' | 'portal' | 'x11' | 'none'"""
    st = session_type()
    if st == "wayland":
        fam = desktop_family()
        if fam == "wlroots" or _grim_works():
            return "wlroots"
        return "portal"
    if st == "x11":
        return "x11"
    return "none"


# ── Capacidades del sistema ────────────────────────────────────────────────

@_cached
def has_gi_portal():
    """PyGObject disponible (necesario para hablar con xdg-desktop-portal)."""
    try:
        import importlib
        import gi
        gi.require_version("Gio", "2.0")
        importlib.import_module("gi.repository.Gio")
        importlib.import_module("gi.repository.GLib")
        return True
    except (ImportError, ValueError):
        return False


@_cached
def has_gst_pipewire():
    """gst-launch-1.0 con el plugin pipewiresrc."""
    if not (which("gst-launch-1.0") and which("gst-inspect-1.0")):
        return False
    try:
        r = subprocess.run(["gst-inspect-1.0", "pipewiresrc"],
                           capture_output=True, timeout=5)
        return r.returncode == 0
    except Exception:
        return False


def portal_available():
    return has_gi_portal() and has_gst_pipewire()


def portal_missing():
    """Qué falta para grabar con el portal (lista vacía = todo listo)."""
    missing = []
    if not has_gi_portal():
        missing.append("python-gobject (PyGObject)")
    if not has_gst_pipewire():
        missing.append("gst-launch-1.0 + pipewiresrc")
    return missing


def portal_selectable():
    """¿Ofrecer 'Usar el portal' como modo de grabación? Wayland + portal funcional."""
    return session_type() == "wayland" and portal_available()


def window_capture_backend():
    """Cómo obtener la geometría de la ventana activa: 'hyprland' | 'sway' | 'x11' | None.
    Solo comprueba entorno y binarios (sin lanzar procesos). Los compositores que no
    exponen la geometría de las ventanas (labwc, river, GNOME, KDE…) devuelven None."""
    st = session_type()
    if st == "x11":
        return "x11" if (which("xdotool") or (which("xprop") and which("xwininfo"))) else None
    if st == "wayland":
        if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and which("hyprctl"):
            return "hyprland"
        if os.environ.get("SWAYSOCK") and which("swaymsg"):
            return "sway"
    return None


def supports_pause():
    """La pausa por segmentos solo es viable sin diálogo de selección por segmento."""
    return capture_method() != "portal"


def _pkg_hint(pkgs):
    """Comando de instalación según la distro."""
    joined = " ".join(pkgs)
    if which("pacman"):
        return f"sudo pacman -S {joined}"
    if which("dnf"):
        return f"sudo dnf install {joined}"
    if which("zypper"):
        return f"sudo zypper install {joined}"
    if which("apt"):
        return f"sudo apt install {joined}"
    return joined


# Nombre de paquete según gestor (los nombres no coinciden entre distros)
_PKG = {
    "gst": {"apt": ["gstreamer1.0-pipewire", "gstreamer1.0-tools", "gstreamer1.0-plugins-base"],
            "pacman": ["gst-plugin-pipewire", "gst-plugins-base"],
            "dnf": ["gstreamer1-plugin-pipewire", "gstreamer1-plugins-base"],
            "zypper": ["gstreamer-plugin-pipewire", "gstreamer-plugins-base"]},
    "gi": {"apt": ["python3-gi", "gir1.2-glib-2.0"],
           "pacman": ["python-gobject"],
           "dnf": ["python3-gobject"],
           "zypper": ["python3-gobject"]},
}


def _pkgs(key):
    for mgr in ("pacman", "dnf", "zypper", "apt"):
        if which(mgr):
            return _PKG[key][mgr]
    return _PKG[key]["apt"]


def missing_dependencies():
    """
    Devuelve (faltantes, sugerencia_de_instalación) según el método de captura
    del sistema actual. Solo se piden las herramientas que realmente hacen falta.
    """
    method = capture_method()
    missing, pkgs = [], []

    if not which("ffmpeg"):
        missing.append("ffmpeg"); pkgs.append("ffmpeg")

    if method == "wlroots":
        for t in ("grim", "slurp", "wf-recorder"):
            if not which(t):
                missing.append(t); pkgs.append(t)
    elif method == "portal":
        if not has_gi_portal():
            missing.append("python-gobject (PyGObject)"); pkgs += _pkgs("gi")
        if not has_gst_pipewire():
            missing.append("gst-launch-1.0 + pipewiresrc"); pkgs += _pkgs("gst")
    # x11: nada más que ffmpeg; el área usa slop si existe o el selector integrado
    elif method == "none":
        missing.append("sesión gráfica (DISPLAY / WAYLAND_DISPLAY)")

    hint = _pkg_hint(pkgs) if pkgs else ""
    return missing, hint
