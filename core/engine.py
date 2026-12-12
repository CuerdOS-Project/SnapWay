"""
SnapWay — Engine
Config, detección de monitores, captura, grabación.

Captura según el sistema (ver compat.py):
  · Wayland wlroots (Sway, Hyprland…)  → grim / slurp / wf-recorder
  · Wayland GNOME / KDE / COSMIC       → xdg-desktop-portal + PipeWire + GStreamer → ffmpeg
  · X11 (Xfce, MATE, Cinnamon, i3…)    → ffmpeg x11grab (+ slop para áreas)
Audio: PipeWire (nativo o vía capa pulse) o PulseAudio en todos los casos.
"""

import subprocess, os, sys, json, signal, threading, datetime, tempfile, shutil, time, atexit
import functools
import re

from . import codecs, compat
from .config import CFG_DIR
from core import paths

SS_FMTS   = ["png", "jpg", "webp", "avif", "bmp"]
REC_FMTS  = ["mp4", "mkv", "webm", "ogv"]

CODECS = [
    "libx264",
    "libx265",
    "libvpx-vp9",
    "libvpx",
    "libtheora",
    "av1 (libaom)",
    "copy",
]

# Presets de calidad de vídeo, por resolución objetivo.
# w/h: resolución máxima (no se hace upscale si la fuente es menor).
# crf: factor de calidad por defecto para ese nivel.
# preset: velocidad/calidad del encoder x264/x265 (rápido por defecto).
QUALITIES = ["720p", "1080p", "1440p", "2k", "4k", "8k"]

RESOLUTION_PRESETS = {
    "720p":  {"w": 1280, "h": 720,  "crf": "23", "preset": "veryfast"},
    "1080p": {"w": 1920, "h": 1080, "crf": "21", "preset": "veryfast"},
    "1440p": {"w": 2560, "h": 1440, "crf": "20", "preset": "faster"},
    "2k":    {"w": 2048, "h": 1080, "crf": "20", "preset": "faster"},
    "4k":    {"w": 3840, "h": 2160, "crf": "18", "preset": "fast"},
    "8k":    {"w": 7680, "h": 4320, "crf": "16", "preset": "fast"},
}

# Etiquetas legibles por preset (para la UI)
RESOLUTION_LABELS = {
    "720p":  "720p (HD)",
    "1080p": "1080p (Full HD)",
    "1440p": "1440p (QHD)",
    "2k":    "2K (DCI)",
    "4k":    "4K (UHD)",
    "8k":    "8K (UHD-2)",
}

# Bitrates de audio de alta calidad (PipeWire/WirePlumber → AAC/Opus/Vorbis)
AUDIO_BITRATES = {
    "medium":    "128k",
    "high":      "192k",
    "very_high": "320k",
}

_CRF = {
    "baja": "35", "media": "23", "alta": "18",
    "low": "35", "medium": "23", "high": "18",
}

_PRESET_LADDER = ["ultrafast", "superfast", "veryfast", "faster", "fast", "medium"]

def effective_preset(name, fps):
    """
    Con más de 30 fps el codificador tiene la mitad de tiempo por fotograma:
    se baja un escalón (veryfast → superfast) y a ≥90 fps dos. Evita que x264
    se quede atrás, la cola se vacíe por la fuerza y el vídeo dé tirones.
    """
    try:
        i = _PRESET_LADDER.index(name)
    except ValueError:
        return name
    steps = 2 if fps >= 90 else (1 if fps > 30 else 0)
    return _PRESET_LADDER[max(0, i - steps)]


def resolution_preset(key):
    return RESOLUTION_PRESETS.get(key, RESOLUTION_PRESETS["1080p"])

def scale_filter_for(preset):
    """
    Devuelve la expresión de escalado ffmpeg/lavfi para no exceder la resolución
    del preset, sin hacer upscale si la fuente es menor. Mantiene relación de
    aspecto (par de píxeles) con el lado ausente calculado automáticamente.
    """
    w, h = preset["w"], preset["h"]
    return f"scale='min({w},iw)':'min({h},ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"

# Mapeo de nombre de interfaz al codec real de ffmpeg
_CODEC_REAL = codecs.VIDEO_CODEC_REAL

# Formatos de solo audio (ver core/codecs.py)
AUDIO_FMTS = codecs.AUDIO_ORDER

CODEC_CONTAINERS = {
    "libx264":      ["mp4", "mkv"],
    "libx265":      ["mp4", "mkv"],
    "libvpx-vp9":   ["webm", "mkv"],
    "libvpx":       ["webm", "mkv"],
    "libtheora":    ["ogv"],
    "av1 (libaom)": ["mp4", "mkv", "webm"],
    "copy":         ["mp4", "mkv", "webm", "ogv"],
}

AUDIO_CODEC_FOR_FMT = {
    "mp4":  "aac",
    "mkv":  "aac",
    "webm": "libopus",
    "ogv":  "libvorbis",
}

MUXER_FOR_FMT = {
    "mp4":  "mp4",
    "mkv":  "matroska",
    "webm": "webm",
    "ogv":  "ogg",
}

def validate_codec_fmt(codec, fmt):
    allowed = CODEC_CONTAINERS.get(codec)
    if allowed and fmt not in allowed:
        return (f"El codec '{codec}' no es compatible con el formato '{fmt}'.\n"
                f"Formatos válidos: {', '.join(allowed)}")
    return None


def get_available_encoders(force=False):
    """Subconjunto de CODECS que este ffmpeg puede codificar (ver core/codecs.py)."""
    if force:
        codecs.report(force=True)
    return codecs.video_codecs(CODECS)


_USER_DIRS_FILE = os.path.expanduser("~/.config/user-dirs.dirs")
_XDG_FALLBACK = {"PICTURES": "Pictures", "VIDEOS": "Videos", "MUSIC": "Music"}


def get_xdg_dir(name):
    """Carpeta de usuario XDG (PICTURES, VIDEOS…) leyendo user-dirs.dirs; sin lanzar procesos."""
    home = os.path.expanduser("~")
    try:
        with open(_USER_DIRS_FILE, encoding="utf-8") as f:
            for line in f:
                m = re.match(r'\s*XDG_%s_DIR\s*=\s*"?([^"\n]+)"?' % re.escape(name), line)
                if m:
                    path = m.group(1).replace("$HOME", home)
                    if os.path.isabs(path):
                        return path
    except OSError:
        pass
    return os.path.join(home, _XDG_FALLBACK.get(name, name.lower().capitalize()))


PICTURES_DIR = get_xdg_dir("PICTURES")
VIDEOS_DIR   = get_xdg_dir("VIDEOS")
MUSIC_DIR    = get_xdg_dir("MUSIC")
for _d in (PICTURES_DIR, VIDEOS_DIR, MUSIC_DIR):
    try:
        os.makedirs(_d, exist_ok=True)
    except OSError:
        pass


class CancelledError(Exception):
    pass


# Tokens de restauración del portal: uno por monitor, para no repetir el diálogo.
# Archivo aparte: cfg_save solo conserva las claves de DEFAULTS.
PORTAL_TOKENS_FILE = os.path.join(CFG_DIR, "portal_tokens.json")

def _load_tokens():
    try:
        with open(PORTAL_TOKENS_FILE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}

def _save_token(name, token):
    if not name or not token:
        return
    d = _load_tokens()
    if d.get(name) == token:
        return
    d[name] = token
    try:
        os.makedirs(CFG_DIR, exist_ok=True)
        with open(PORTAL_TOKENS_FILE, "w") as f:
            json.dump(d, f, indent=2)
    except OSError:
        pass

def which(cmd):
    return shutil.which(cmd) is not None

def check_deps():
    """Herramientas que faltan para el método de captura de ESTA sesión."""
    return compat.missing_dependencies()[0]

def deps_install_hint():
    """Comando de instalación sugerido para las dependencias faltantes."""
    return compat.missing_dependencies()[1]

def quality_crf(quality_key):
    if quality_key in RESOLUTION_PRESETS:
        return RESOLUTION_PRESETS[quality_key]["crf"]
    return _CRF.get(quality_key, "21")

def auto_filename(prefix, fmt):
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{prefix}_{ts}.{fmt}"


# Detección del servidor de audio
_PROBE_ERRORS = (OSError, subprocess.SubprocessError, ValueError, KeyError,
                 TypeError, AttributeError, IndexError)


def _probe(cmd, timeout=2):
    """Ejecuta una orden de diagnóstico; None si no existe o falla de forma inesperada."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None


def _ttl_cache(seconds):
    """Cachea un resultado sin argumentos unos segundos (evita relanzar pgrep/pactl a cada consulta)."""
    def deco(fn):
        state = {"t": -1e9, "v": None}
        lock = threading.Lock()      # una sola consulta a la vez; el resto espera su resultado

        @functools.wraps(fn)
        def wrapper():
            with lock:
                now = time.monotonic()
                if now - state["t"] > seconds:
                    state["v"], state["t"] = fn(), time.monotonic()
                return state["v"]
        return wrapper
    return deco


@_ttl_cache(5)
def is_pipewire():
    r = _probe(["pgrep", "-x", "pipewire"])
    if r and r.returncode == 0:
        return True
    r = _probe(["wpctl", "status"])
    if r and r.returncode == 0 and r.stdout.strip():
        return True
    r = _probe(["pactl", "info"])
    return bool(r and r.returncode == 0 and "PipeWire" in r.stdout)


@_ttl_cache(5)
def audio_backend():
    """'pulse' (PulseAudio o pipewire-pulse) | 'pipewire' (nativo, sin capa pulse) | None."""
    r = _probe(["pactl", "info"])
    if r and r.returncode == 0:
        return "pulse"
    if which("pw-record") and which("pw-dump") and is_pipewire():
        return "pipewire"
    return None


def audio_server():
    """Nombre legible del servidor de audio activo, o None."""
    if is_pipewire():
        return "PipeWire"
    return "PulseAudio" if audio_backend() == "pulse" else None


def pw_audio_nodes(media_class):
    """Nodos PipeWire de una clase ('Audio/Source', 'Audio/Sink') como dicts name/id/properties."""
    try:
        r = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=4)
        data = json.loads(r.stdout) if r.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return []
    nodes = []
    for obj in data:
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        props = (obj.get("info") or {}).get("props") or {}
        if props.get("media.class") == media_class and props.get("node.name"):
            nodes.append({"id": obj["id"], "name": props["node.name"], "properties": props})
    return nodes

def _pw_source_id(name):
    if not name:
        return "@DEFAULT_AUDIO_SOURCE@"
    for n in pw_audio_nodes("Audio/Source"):
        if n["name"] == name:
            return str(n["id"])
    return None

def pactl_json_list(kind):
    try:
        r = subprocess.run(['pactl', '--format=json', 'list', kind],
                           capture_output=True, text=True, timeout=4)
        if r.returncode == 0 and r.stdout.strip():
            data = json.loads(r.stdout)
            if isinstance(data, list):
                return data
    except _PROBE_ERRORS:
        pass
    return []

def pactl_get_default(kind):
    try:
        r = subprocess.run(['pactl', 'get-default-' + kind], capture_output=True, text=True, timeout=2)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except _PROBE_ERRORS:
        pass
    return None

def device_display_name(device, kind):
    props = device.get('properties', {})
    candidates = [
        props.get('device.description'),
        props.get('node.description'),
        props.get('device.product.name'),
        device.get('description'),
        props.get('alsa.card_name'),
        props.get('alsa.long_card_name'),
    ]
    for c in candidates:
        if c and isinstance(c, str) and c.strip():
            return c.strip()
    raw = device.get('name', '')
    for pfx in ('alsa_output.', 'alsa_input.', 'bluez_output.', 'bluez_input.', 'pipewire-', 'jack-'):
        if raw.startswith(pfx):
            raw = raw[len(pfx):]
            break
    raw = raw.replace('.analog-stereo', '').replace('.analog-mono', '').replace('.iec958-stereo', '')
    raw = raw.replace('_', ' ').replace('.', ' ')
    return raw.strip() or 'Desconocido'

def get_audio_sources():
    """Retorna lista de (descripción, nombre_dispositivo) de micrófonos."""
    devices = []
    if audio_backend() == "pipewire":
        for n in pw_audio_nodes('Audio/Source'):
            devices.append((device_display_name(n, 'source'), n['name']))
        if not devices:
            devices.append(("Entrada por defecto", ""))
        return devices
    for s in pactl_json_list('sources'):
        name = s.get('name', '')
        if '.monitor' in name:
            continue
        desc = device_display_name(s, 'source')
        if desc and name:
            devices.append((desc, name))
    if not devices:
        default = pactl_get_default('source')
        if default:
            devices.append(("Dispositivo por defecto", default))
        else:
            devices.append(("Entrada por defecto", "@DEFAULT_SOURCE@"))
    return devices

def get_audio_monitors():
    """Retorna lista de (descripción, nombre_monitor) de sinks (loopback)."""
    devices = []
    if audio_backend() == "pipewire":
        for n in pw_audio_nodes('Audio/Sink'):
            devices.append((f"Monitor de: {device_display_name(n, 'sink')}", n['name']))
        return devices
    for s in pactl_json_list('sinks'):
        sink_name = s.get('name', '')
        monitor_name = f"{sink_name}.monitor"
        desc = f"Monitor de: {device_display_name(s, 'sink')}"
        devices.append((desc, monitor_name))
    if not devices:
        default_sink = pactl_get_default('sink')
        if default_sink:
            devices.append(("Monitor del sink por defecto", f"{default_sink}.monitor"))
    return devices


# Monitores — Helpers de detección por compositor/DE

def _detect_de():
    """Detecta el entorno de escritorio. Retorna 'gnome', 'kde' o 'other'."""
    xdg = os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    session = os.environ.get("DESKTOP_SESSION", "").lower()
    combined = xdg + " " + session
    if "gnome" in combined or "unity" in combined or "budgie" in combined:
        return "gnome"
    if "kde" in combined or "plasma" in combined:
        return "kde"
    return "other"


def _parse_wlr_randr_output(stdout):
    """
    Parsea la salida de wlr-randr o wl-randr.
    Ambas herramientas usan un formato compatible:
      OUTPUT-NAME [descripción]
        Mode: WxH px, Hz (preferred, current)
        Enabled: yes/no
        Position: X,Y
    """
    results = []
    cur_name = ""
    cur_res = ""
    cur_pos = ""
    cur_enabled = True

    for line in stdout.splitlines():
        # Línea de cabecera de output (no sangrada)
        if line and not line[0].isspace():
            if cur_name and cur_enabled and cur_res:
                info = cur_res + (" @ " + cur_pos if cur_pos else "")
                results.append((cur_name, info))
            elif cur_name and cur_enabled:
                results.append((cur_name, cur_res))
            cur_name = line.split()[0]
            cur_res = ""
            cur_pos = ""
            cur_enabled = True
        else:
            s = line.strip()
            if s.startswith("Enabled:"):
                cur_enabled = "yes" in s.lower()
            elif s.startswith("Mode:"):
                # "Mode: 1920x1080 px, 59.94 Hz (preferred, current)"
                m = re.search(r'(\d+x\d+)', s)
                if m:
                    # Si ya tenemos resolución, solo sobreescribir si es "current"
                    if not cur_res or "current" in s.lower():
                        cur_res = m.group(1)
            elif re.match(r'\s*\d+x\d+', line):
                # wl-randr: "  1920x1080 @ 60 Hz (preferred, current)"
                m = re.search(r'(\d+x\d+)', s)
                if m and (not cur_res or "current" in s.lower()):
                    cur_res = m.group(1)
            elif s.startswith("Position:") or s.startswith("Pos:"):
                cur_pos = s.split(":", 1)[1].strip()

    if cur_name and cur_enabled:
        info = cur_res + (" @ " + cur_pos if cur_pos else "")
        results.append((cur_name, info))

    return results


def _get_outputs_gnome():
    """
    Detecta monitores en GNOME Wayland.
    Intenta: gnome-randr → gdbus Mutter DisplayConfig
    """
    # 1. gnome-randr (herramienta de la comunidad, formato legible)
    try:
        r = subprocess.run(["gnome-randr"], capture_output=True, text=True, timeout=3)
        if r.returncode == 0 and r.stdout.strip():
            results = []
            cur_name = None
            for line in r.stdout.splitlines():
                # Nombre de output (línea no sangrada terminada en ':')
                stripped = line.strip()
                if not line.startswith(" ") and not line.startswith("\t"):
                    cur_name = stripped.rstrip(":")
                elif cur_name and ("Geometry:" in stripped or "geometry:" in stripped):
                    m = re.search(r'(\d+)x(\d+)\+(\d+)\+(\d+)', stripped)
                    if m:
                        w, h, x, y = m.groups()
                        results.append((cur_name, f"{w}x{h} @ {x},{y}"))
                        cur_name = None
            if results:
                return results
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    # 2. gdbus → org.gnome.Mutter.DisplayConfig.GetCurrentState
    try:
        r = subprocess.run([
            "gdbus", "call", "--session",
            "--dest", "org.gnome.Mutter.DisplayConfig",
            "--object-path", "/org/gnome/Mutter/DisplayConfig",
            "--method", "org.gnome.Mutter.DisplayConfig.GetCurrentState"
        ], capture_output=True, text=True, timeout=5)
        if r.returncode == 0 and r.stdout.strip():
            raw = r.stdout
            results = []
            # Extraer logical_monitors: cada uno tiene (x, y, scale, transform, primary, [specs])
            # Buscamos patrones (int32 x, int32 y, ...) y conectores 'CONNECTOR-N'
            logical_blocks = re.findall(
                r'\((-?\d+),\s*(-?\d+),\s*[\d.]+,\s*\d+,\s*(?:true|false),\s*\[([^\]]*)\]',
                raw
            )
            for x, y, specs_block in logical_blocks:
                # Extraer conector del primer spec en el bloque
                conn_m = re.search(r"'([A-Za-z]+-?\d+(?:-\d+)?)'", specs_block)
                if conn_m:
                    conn = conn_m.group(1)
                    # Intentar encontrar resolución para este conector
                    res_pattern = re.compile(
                        re.escape(conn) + r"[^)]*?\((\d+),\s*(\d+)"
                    )
                    res_m = res_pattern.search(raw)
                    if res_m:
                        w, h = res_m.group(1), res_m.group(2)
                        results.append((conn, f"{w}x{h} @ {x},{y}"))
                    else:
                        results.append((conn, f"@ {x},{y}"))
            if results:
                return results
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    return []


def _kscreen_mode_size(o):
    """
    Resolución física de un output del JSON de kscreen-doctor.
    Plasma 5: currentMode.size. Plasma 6: currentModeId + modes[] (o 'size').
    Se intercambia ancho/alto si la pantalla está girada (left/right).
    """
    size = None
    mode_id = o.get("currentModeId")
    if mode_id is not None:
        for m in o.get("modes", []) or []:
            if str(m.get("id")) == str(mode_id):
                size = m.get("size")
                break
    if not size:
        size = (o.get("currentMode") or {}).get("size")
    if not size:
        size = o.get("size")
    try:
        w, h = int(size["width"]), int(size["height"])
    except (TypeError, KeyError, ValueError):
        return None
    if w <= 0 or h <= 0:
        return None
    if o.get("rotation") in (2, 8, "Left", "Right", "left", "right"):
        w, h = h, w
    return w, h


def _get_outputs_kde():
    """
    Detecta monitores en KDE Plasma.
    Intenta: kscreen-doctor -j (JSON) → kscreen-doctor --outputs (texto)
    """
    # 1. kscreen-doctor en formato JSON
    try:
        r = subprocess.run(["kscreen-doctor", "-j"],
                           capture_output=True, text=True, timeout=3)
        if r.returncode == 0 and r.stdout.strip():
            data = json.loads(r.stdout)
            results = []
            for o in data.get("outputs", []):
                if not o.get("enabled") or o.get("connected") is False:
                    continue
                name = o.get("name", "?")
                size = _kscreen_mode_size(o)
                pos  = o.get("pos", {}) or {}
                x, y = pos.get("x", 0), pos.get("y", 0)
                info = f"{size[0]}x{size[1]} @ {x},{y}" if size else f"@ {x},{y}"
                results.append((name, info))
            if results:
                return results
    except (FileNotFoundError, subprocess.TimeoutExpired, json.JSONDecodeError, ValueError):
        pass

    # 2. kscreen-doctor en formato texto (--outputs)
    try:
        r = subprocess.run(["kscreen-doctor", "--outputs"],
                           capture_output=True, text=True, timeout=3)
        if r.returncode == 0 and r.stdout.strip():
            results = []
            cur_name = ""
            cur_size = ""
            cur_pos  = ""
            enabled  = True
            for raw_line in r.stdout.splitlines():
                line = re.sub(r'\x1b\[[0-9;]*m', '', raw_line)
                m = re.match(r'\s*Output:\s*\d+\s+(\S+)', line)
                if m:
                    if cur_name and cur_size and enabled:
                        info = cur_size + (" @ " + cur_pos if cur_pos else "")
                        results.append((cur_name, info))
                    cur_name = m.group(1)
                    cur_size = ""
                    cur_pos  = ""
                    enabled  = not re.search(r'\bdisabled\b', line)
                    continue
                g = re.search(r'Geometry:\s*(-?\d+)\s*,\s*(-?\d+)\s+(\d+)x(\d+)', line)
                if g:
                    cur_pos = f"{g.group(1)},{g.group(2)}"
                    cur_size = f"{g.group(3)}x{g.group(4)}"
                    continue
                if re.search(r'enabled:\s*false', line, re.I):
                    enabled = False
                elif re.search(r'\bsize:', line, re.I):
                    m2 = re.search(r'(\d+)x(\d+)', line)
                    if m2:
                        cur_size = f"{m2.group(1)}x{m2.group(2)}"
                elif re.search(r'\bpos(?:ition)?:', line, re.I):
                    m2 = re.search(r'(-?\d+)\s*,\s*(-?\d+)', line)
                    if m2:
                        cur_pos = f"{m2.group(1)},{m2.group(2)}"
            if cur_name and cur_size and enabled:
                info = cur_size + (" @ " + cur_pos if cur_pos else "")
                results.append((cur_name, info))
            if results:
                return results
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    return []


_QT_SNAP = []


def snapshot_qt_screens():
    """Pantallas según Qt. Debe llamarse desde el hilo principal; deja una copia que
    _get_outputs_qt devuelve al instante desde cualquier hilo."""
    try:
        from PySide6.QtGui import QGuiApplication
    except ImportError:
        return
    if QGuiApplication.instance() is None:
        return
    snap = []
    for scr in QGuiApplication.screens():
        g = scr.geometry()
        snap.append((scr.name() or scr.model() or "?",
                     f"{g.width()}x{g.height()} @ {g.x()},{g.y()}"))
    _QT_SNAP[:] = snap


def _get_outputs_qt():
    """Pantallas según Qt: sirve en cualquier compositor sin herramientas externas."""
    if threading.current_thread() is threading.main_thread():
        snapshot_qt_screens()
    return list(_QT_SNAP)


def _get_outputs_drm(base="/sys/class/drm"):
    """Conectores activos desde /sys/class/drm: no necesita sesión gráfica ni compositor."""
    try:
        entries = sorted(os.listdir(base))
    except OSError:
        return []
    results = []
    for entry in entries:
        if "-" not in entry:
            continue
        try:
            with open(os.path.join(base, entry, "status")) as f:
                if f.read().strip() != "connected":
                    continue
            with open(os.path.join(base, entry, "modes")) as f:
                m = re.match(r'(\d+x\d+)', f.readline())
        except OSError:
            continue
        if m:
            results.append((entry.split("-", 1)[1], m.group(1)))
    return results


def _get_outputs_xrandr():
    """
    Fallback universal: detecta monitores via xrandr.
    Funciona en X11 y en Wayland con XWayland (GNOME, KDE, etc.).
    """
    try:
        r = subprocess.run(["xrandr", "--current"],
                           capture_output=True, text=True, timeout=3)
        if r.returncode != 0 or not r.stdout.strip():
            return []
        results = []
        for line in r.stdout.splitlines():
            # "HDMI-1 connected primary 1920x1080+0+0 normal ..."
            m = re.match(
                r'^(\S+)\s+connected\s+(?:primary\s+)?(\d+)x(\d+)\+(\d+)\+(\d+)',
                line
            )
            if m:
                name = m.group(1)
                w, h, x, y = m.group(2), m.group(3), m.group(4), m.group(5)
                results.append((name, f"{w}x{h} @ {x},{y}"))
        return results
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return []


def _get_outputs_compositor():
    """
    Displays activos según las herramientas del compositor / escritorio. Solo se
    lanzan las que están instaladas y tienen sentido en la sesión actual, para no
    esperar a procesos que van a fallar.
    """
    de = _detect_de()

    for cmd in ("wl-randr", "wlr-randr"):
        if not which(cmd):
            continue
        try:
            r = subprocess.run([cmd], capture_output=True, text=True, timeout=2)
            if r.returncode == 0 and r.stdout.strip():
                results = _parse_wlr_randr_output(r.stdout)
                if results:
                    return results
        except (OSError, subprocess.TimeoutExpired):
            pass

    if os.environ.get("SWAYSOCK") and which("swaymsg"):
        try:
            r = subprocess.run(["swaymsg", "-t", "get_outputs"],
                               capture_output=True, text=True, timeout=2)
            if r.returncode == 0 and r.stdout.strip():
                results = []
                for o in json.loads(r.stdout):
                    if not o.get("active", True):
                        continue
                    rc = o.get("rect", {})
                    info = (f"{rc.get('width','?')}x{rc.get('height','?')}"
                            f" @ {rc.get('x',0)},{rc.get('y',0)}")
                    results.append((o.get("name", "?"), info))
                if results:
                    return results
        except _PROBE_ERRORS:
            pass

    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and which("hyprctl"):
        try:
            r = subprocess.run(["hyprctl", "monitors", "-j"],
                               capture_output=True, text=True, timeout=2)
            if r.returncode == 0 and r.stdout.strip():
                results = [(m.get("name", "?"),
                            f"{m.get('width','?')}x{m.get('height','?')}"
                            f" @ {m.get('x',0)},{m.get('y',0)}")
                           for m in json.loads(r.stdout)]
                if results:
                    return results
        except _PROBE_ERRORS:
            pass

    if de == "kde" or which("kscreen-doctor"):
        results = _get_outputs_kde()
        if results:
            return results

    if de == "gnome" or which("gnome-randr"):
        results = _get_outputs_gnome()
        if results:
            return results

    return []


_HAS_RES = re.compile(r'\d+x\d+')
_HAS_POS = re.compile(r'@\s*-?\d+,\s*-?\d+')


def _complete_outputs(results):
    """
    Rellena resolución/posición que falten ("?x?") con otras fuentes
    (xrandr, Qt, /sys/class/drm) casando por nombre de conector.
    """
    if not results or all(_HAS_RES.search(i) and _HAS_POS.search(i) for _, i in results):
        return results
    extra = {}
    for fn in (_get_outputs_drm, _get_outputs_qt, _get_outputs_xrandr):  # el último gana
        try:
            for n, i in fn():
                extra.setdefault(n, {}).update(
                    {k: v for k, v in (("res", _HAS_RES.search(i)), ("pos", _HAS_POS.search(i))) if v})
        except Exception:
            pass
    out = []
    for n, i in results:
        res, pos = _HAS_RES.search(i), _HAS_POS.search(i)
        e = extra.get(n, {})
        r_txt = res.group(0) if res else (e["res"].group(0) if "res" in e else "")
        p_txt = pos.group(0) if pos else (e["pos"].group(0) if "pos" in e else "")
        out.append((n, " ".join(t for t in (r_txt, p_txt) if t) or i))
    return out


_OUT_CACHE = {"t": 0.0, "v": None}
_OUT_TTL = 60.0     # tras este tiempo se refresca EN SEGUNDO PLANO; mientras, se usa lo último
_OUT_LOCK = threading.Lock()
_OUT_REFRESHING = False


def _dbg(label, t0):
    if os.environ.get("SNAPWAY_DEBUG"):
        print(f"[snapway] {label}: {time.monotonic() - t0:.2f}s", file=sys.stderr, flush=True)


def _refresh_outputs():
    t0 = time.monotonic()
    res = _get_outputs_uncached()
    if res:
        _OUT_CACHE.update(t=time.monotonic(), v=list(res))
        _disk_cache_save(res)
    _dbg("detectar monitores", t0)
    return res


_OUT_LISTENERS = []


def set_outputs_listener(fn):
    """fn(outputs) se llama (desde un hilo) cuando el refresco en segundo plano trae
    una lista distinta de la que ya se había entregado."""
    _OUT_LISTENERS.append(fn)


def _disk_cache_path():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "snapway", "outputs.json")


def _disk_cache_key():
    return "|".join((compat.session_type(), os.environ.get("WAYLAND_DISPLAY", ""),
                     os.environ.get("DISPLAY", "")))


def _disk_cache_load():
    try:
        with open(_disk_cache_path()) as f:
            d = json.load(f)
        if d.get("key") == _disk_cache_key():
            return [(str(n), str(i)) for n, i in d["v"]]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def _disk_cache_save(res):
    path = _disk_cache_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump({"key": _disk_cache_key(), "v": [list(o) for o in res]}, f)
        os.replace(tmp, path)
    except OSError:
        pass


def get_outputs(force=False):
    """Lista de monitores. Se devuelve al instante lo último conocido (memoria o, en el
    primer arranque, disco) y se renueva en segundo plano; force=True espera al dato nuevo."""
    global _OUT_REFRESHING
    cached = _OUT_CACHE["v"]
    if not force and not cached:
        disk = _disk_cache_load()
        if disk:
            _OUT_CACHE.update(t=float("-inf"), v=disk)
            cached = disk
    if not force and cached:
        if time.monotonic() - _OUT_CACHE["t"] >= _OUT_TTL and not _OUT_REFRESHING:
            _OUT_REFRESHING = True

            def _bg():
                global _OUT_REFRESHING
                try:
                    with _OUT_LOCK:
                        res = _refresh_outputs()
                    if res and res != cached:
                        for fn in list(_OUT_LISTENERS):
                            try:
                                fn(res)
                            except Exception:
                                pass
                finally:
                    _OUT_REFRESHING = False
            threading.Thread(target=_bg, daemon=True).start()
        return list(cached)
    with _OUT_LOCK:                      # si otro hilo ya está consultando, se espera a su resultado
        if not force and _OUT_CACHE["v"]:
            return list(_OUT_CACHE["v"])
        return _refresh_outputs()


def _get_outputs_uncached():
    """
    Lista de (nombre, "WxH @ X,Y") de los displays activos.
    X11: xrandr (exacto y sin depender del escritorio), luego KDE/GNOME/otros.
    Wayland: herramientas del compositor (wl-randr, wlr-randr, swaymsg, hyprctl,
    kscreen-doctor, GNOME), luego Qt, xrandr y /sys/class/drm.
    """
    wayland = compat.session_type() == "wayland"
    results = []
    if not wayland:
        results = _get_outputs_xrandr()
    if not results:
        results = _get_outputs_compositor()
    if not results:
        fallbacks = ((_get_outputs_qt, _get_outputs_xrandr, _get_outputs_drm) if wayland
                     else (_get_outputs_qt, _get_outputs_drm))
        for fn in fallbacks:
            results = fn()
            if results:
                break
    return _complete_outputs(results)


def prewarm():
    """Lanza en paralelo, en hilos, las consultas lentas del arranque (monitores, codecs,
    servidor de audio, dependencias, dispositivos). Dejan su resultado en caché, así que la
    ventana ya no las espera una detrás de otra."""
    def _safe(fn):
        def run():
            try:
                fn()
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    snapshot_qt_screens()
    for fn in (get_outputs, get_available_encoders, audio_server,
               compat.missing_dependencies, compat.portal_missing):
        _safe(fn)


def portal_stream_label(outputs, stream):
    """
    Qué eligió el usuario en el portal. stream es el evento 'selected' del helper.
    Devuelve ('monitor', nombre) | ('window', '') | ('unknown', '').
    """
    if stream.get("type") == 2:
        return "window", ""
    pos, size = stream.get("pos"), stream.get("size")
    if pos:
        for name, info in outputs:
            m = re.search(r'@\s*(-?\d+),\s*(-?\d+)', info)
            if m and [int(m.group(1)), int(m.group(2))] == list(pos):
                return "monitor", name
    if len(outputs) == 1:
        return "monitor", outputs[0][0]
    if size:
        return "monitor", f"{size[0]}x{size[1]}"
    return "unknown", ""


# Captura de pantalla
_GRIM_NATIVE_FMT = {"png": "png", "jpg": "jpeg"}

def grim(filepath, cursor=False, output=None, geometry=None, fmt="png"):
    cmd = ["grim"]
    native = _GRIM_NATIVE_FMT.get(fmt)
    if native:
        cmd += ["-t", native]
    if cursor:   cmd += ["-c"]
    if output:   cmd += ["-o", output]
    if geometry: cmd += ["-g", geometry]
    cmd.append(filepath)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("grim: " + r.stderr.strip())

_OWN_APP_IDS = ("snapway",)


def _sway_focused(node):
    if node.get("focused") and (node.get("pid") or node.get("app_id")):
        return node
    for child in (node.get("nodes") or []) + (node.get("floating_nodes") or []):
        found = _sway_focused(child)
        if found:
            return found
    return None


def _active_window_once():
    """(geometría 'X,Y WxH', app_id/clase) de la ventana con foco, o None."""
    backend = compat.window_capture_backend()
    try:
        if backend == "hyprland":
            r = subprocess.run(["hyprctl", "activewindow", "-j"],
                               capture_output=True, text=True, timeout=1.5)
            w = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else {}
            if w.get("at") and w.get("size"):
                (x, y), (ww, hh) = w["at"], w["size"]
                if ww > 0 and hh > 0:
                    return f"{x},{y} {ww}x{hh}", w.get("class", "")
        elif backend == "sway":
            r = subprocess.run(["swaymsg", "-t", "get_tree"],
                               capture_output=True, text=True, timeout=1.5)
            node = _sway_focused(json.loads(r.stdout)) if r.returncode == 0 else None
            if node:
                rc = node["rect"]
                if rc["width"] > 0 and rc["height"] > 0:
                    app = node.get("app_id") or (node.get("window_properties") or {}).get("class", "")
                    return f"{rc['x']},{rc['y']} {rc['width']}x{rc['height']}", app or ""
        elif backend == "x11":
            return _active_window_x11()
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        pass
    return None


def _active_window_x11():
    if which("xdotool"):
        r = subprocess.run(["xdotool", "getactivewindow", "getwindowgeometry", "--shell"],
                           capture_output=True, text=True, timeout=1.5)
        v = dict(re.findall(r"^(\w+)=(-?\d+)$", r.stdout, re.M))
        if r.returncode == 0 and {"X", "Y", "WIDTH", "HEIGHT"} <= v.keys():
            c = subprocess.run(["xdotool", "getactivewindow", "getwindowclassname"],
                               capture_output=True, text=True, timeout=1.5)
            return (f"{v['X']},{v['Y']} {v['WIDTH']}x{v['HEIGHT']}", c.stdout.strip())
        return None
    r = subprocess.run(["xprop", "-root", "_NET_ACTIVE_WINDOW"],
                       capture_output=True, text=True, timeout=1.5)
    m = re.search(r"(0x[0-9a-fA-F]+)", r.stdout)
    if not m or int(m.group(1), 16) == 0:
        return None
    wid = m.group(1)
    r = subprocess.run(["xwininfo", "-id", wid], capture_output=True, text=True, timeout=1.5)
    g = {k: re.search(rf"{k}:\s*(-?\d+)", r.stdout) for k in
         ("Absolute upper-left X", "Absolute upper-left Y", "Width", "Height")}
    if not all(g.values()):
        return None
    c = subprocess.run(["xprop", "-id", wid, "WM_CLASS"], capture_output=True, text=True, timeout=1.5)
    cls = re.findall(r'"([^"]*)"', c.stdout)
    return (f"{g['Absolute upper-left X'].group(1)},{g['Absolute upper-left Y'].group(1)} "
            f"{g['Width'].group(1)}x{g['Height'].group(1)}", cls[-1] if cls else "")


def notify_send(msg):
    """Notificación de escritorio (notify-send); no falla si no está instalado."""
    try:
        subprocess.run(["notify-send", "-i", "camera-photo", "SnapWay", msg], check=False)
    except OSError:
        pass


def active_window_geometry(timeout=1.5):
    """Geometría 'X,Y WxH' de la ventana con foco que no sea SnapWay. Si el foco aún
    no ha vuelto tras ocultar SnapWay, reintenta unos instantes."""
    if not compat.window_capture_backend():
        raise RuntimeError("Este escritorio no permite obtener la ventana activa.")
    deadline = time.monotonic() + timeout
    while True:
        found = _active_window_once()
        if found and not any(k in found[1].lower() for k in _OWN_APP_IDS):
            return found[0]
        if time.monotonic() >= deadline:
            raise RuntimeError("No hay ninguna ventana activa que capturar.")
        time.sleep(0.03)


def slurp():
    r = subprocess.run(["slurp", "-d"], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        raise CancelledError()
    return r.stdout.strip()

def _x11_tool_area():
    """Primer selector de área externo disponible en X11 → 'X,Y WxH' (o None si no hay ninguno)."""
    for cmd in (["slop", "-f", "%x,%y %wx%h"],
                ["hacksaw", "-f", "%x,%y %wx%h"]):
        if not which(cmd[0]):
            continue
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0 or not r.stdout.strip():
            raise CancelledError()
        return r.stdout.strip()
    if which("xrectsel"):
        r = subprocess.run(["xrectsel", "%x,%y %wx%h"], capture_output=True, text=True)
        out = r.stdout.strip()
        if r.returncode != 0 or not _parse_geometry(out):
            raise CancelledError()
        return out
    return None

def _builtin_area():
    """Selector de área integrado de SnapWay (helpers/area_selector.py, PySide6)."""
    helper = paths.helper("area_selector.py")
    r = subprocess.run([sys.executable, helper], capture_output=True, text=True)
    out = r.stdout.strip()
    if r.returncode == 1 or (r.returncode == 0 and not out):
        raise CancelledError()
    if r.returncode != 0 or not _parse_geometry(out):
        raise RuntimeError("selector de área: " + (r.stderr.strip() or "error desconocido"))
    return out

def slop():
    """Selección de área en X11: slop/hacksaw/xrectsel si existen, si no el selector integrado."""
    geom = _x11_tool_area()
    return geom if geom else _builtin_area()

def select_area():
    """
    Selecciona un área con la herramienta adecuada a la sesión.
    En portal (GNOME/KDE) no existe selector propio: devuelve None y la elección
    la hace el diálogo del sistema.
    """
    method = compat.capture_method()
    if method == "wlroots":
        return slurp()
    if method == "x11":
        return slop()
    return None

def _convert_screenshot_qt(src_png, fmt):
    """Conversión rápida en proceso con Qt (sin lanzar ffmpeg). None si Qt no puede."""
    qt_fmt = {"webp": "WEBP", "jpg": "JPEG", "bmp": "BMP"}.get(fmt)
    if not qt_fmt:
        return None
    try:
        from PySide6.QtGui import QImage
        img = QImage(src_png)
        if img.isNull():
            return None
        fd, dst = tempfile.mkstemp(suffix=f".{fmt}", prefix="snapway_")
        os.close(fd)
        # WebP con calidad 100 = sin pérdida; JPEG 95
        ok = img.save(dst, qt_fmt, 95 if fmt == "jpg" else (100 if fmt == "webp" else -1))
        if not ok or not os.path.getsize(dst):
            os.remove(dst)
            return None
        os.remove(src_png)
        return dst
    except Exception:
        return None

def _convert_screenshot(src_png, fmt):
    """Convierte un PNG capturado al formato final: Qt si puede (rápido), si no ffmpeg."""
    fast = _convert_screenshot_qt(src_png, fmt)
    if fast:
        return fast
    fd, dst = tempfile.mkstemp(suffix=f".{fmt}", prefix="snapway_")
    os.close(fd)
    if fmt == "avif":
        # AVIF en muy alta calidad (still picture, casi sin pérdida)
        cmd = ["ffmpeg", "-y", "-i", src_png,
               "-c:v", "libaom-av1", "-still-picture", "1",
               "-crf", "12", "-b:v", "0", dst]
    elif fmt == "bmp":
        cmd = ["ffmpeg", "-y", "-i", src_png, dst]
    elif fmt == "webp":
        cmd = ["ffmpeg", "-y", "-i", src_png, "-lossless", "1", dst]
    elif fmt == "jpg":
        cmd = ["ffmpeg", "-y", "-i", src_png, "-q:v", "2", dst]
    else:
        return src_png
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg (conversión de captura): " + r.stderr.strip())
    try:
        os.remove(src_png)
    except OSError:
        pass
    return dst

def _x11_screen_size():
    """Tamaño total del escritorio X11. libX11 vía ctypes (sin herramientas externas)."""
    try:
        import ctypes, ctypes.util
        lib = ctypes.util.find_library("X11")
        if lib:
            x = ctypes.CDLL(lib)
            x.XOpenDisplay.restype = ctypes.c_void_p
            x.XOpenDisplay.argtypes = [ctypes.c_char_p]
            d = x.XOpenDisplay(None)
            if d:
                x.XDisplayWidth.argtypes = x.XDisplayHeight.argtypes = [ctypes.c_void_p, ctypes.c_int]
                w, h = x.XDisplayWidth(d, 0), x.XDisplayHeight(d, 0)
                x.XCloseDisplay.argtypes = [ctypes.c_void_p]
                x.XCloseDisplay(d)
                if w > 0 and h > 0:
                    return w, h
    except Exception:
        pass
    for cmd, pat in ((["xdpyinfo"], r'dimensions:\s+(\d+)x(\d+)'),
                     (["xrandr", "--current"], r'current\s+(\d+)\s+x\s+(\d+)')):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
            m = re.search(pat, r.stdout)
            if m:
                return int(m.group(1)), int(m.group(2))
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None

def _x11_fullscreen_geometry():
    wh = _x11_screen_size()
    return f"0,0 {wh[0]}x{wh[1]}" if wh else None

def _output_geometry(output_name):
    """'X,Y WxH' del monitor indicado, o None. Prueba get_outputs y luego xrandr directo."""
    for source in (get_outputs, _get_outputs_xrandr):
        for name, info in source():
            if output_name and name != output_name:
                continue
            m = re.search(r'(\d+)x(\d+)\s*@\s*(-?\d+),\s*(-?\d+)', info)
            if m:
                w, h, x, y = m.groups()
                return f"{x},{y} {w}x{h}"
            if not output_name:
                break
    return None

def _x11_display_input(geom):
    """('X,Y WxH') → (video_size 'WxH', input ':0.0+X,Y')."""
    x, y, w, h = _parse_geometry(geom)
    if x < 0:
        w, x = w + x, 0
    if y < 0:
        h, y = h + y, 0
    w -= w % 2
    h -= h % 2
    disp = os.environ.get("DISPLAY", ":0")
    return f"{w}x{h}", f"{disp}+{x},{y}"

def _screenshot_x11(dest, mode, output_name, cursor):
    if mode == "window":
        geom = active_window_geometry()
    else:
        geom = slop() if mode == "area" else (
            _output_geometry(output_name) or _x11_fullscreen_geometry())
    if not geom or not _parse_geometry(geom):
        raise RuntimeError("No se pudo determinar la geometría de pantalla en X11.")
    size, inp = _x11_display_input(geom)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "x11grab",
           "-draw_mouse", "1" if cursor else "0",
           "-video_size", size, "-i", inp, "-frames:v", "1", dest]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg (x11grab): " + r.stderr.strip())

def _image_size(path):
    """(w, h) de una imagen: cabecera PNG o, si no, ffprobe."""
    try:
        with open(path, "rb") as f:
            head = f.read(24)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
    except OSError:
        pass
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                            "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", path],
                           capture_output=True, text=True, timeout=10)
        m = re.match(r"(\d+)x(\d+)", r.stdout.strip())
        if m:
            return int(m.group(1)), int(m.group(2))
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None

def _crop_image(path, x, y, w, h):
    """Recorta la imagen en su sitio: QImage (rápido, sin proceso extra) y ffmpeg de respaldo."""
    t0 = time.monotonic()
    try:
        from PySide6.QtGui import QImage
        img = QImage(path)
        if not img.isNull():
            tmp = path + ".crop.png"
            if img.copy(x, y, w, h).save(tmp, "PNG"):
                os.replace(tmp, path)
                _dbg("recorte (Qt)", t0)
                return
    except Exception:
        pass
    _crop_image_ffmpeg(path, x, y, w, h)
    _dbg("recorte (ffmpeg)", t0)

def _crop_image_ffmpeg(path, x, y, w, h):
    fd, tmp = tempfile.mkstemp(suffix=os.path.splitext(path)[1] or ".png", prefix="snapway_crop_")
    os.close(fd)
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", path,
                        "-vf", f"crop={w}:{h}:{x}:{y}", "-frames:v", "1", tmp],
                       capture_output=True, text=True)
    if r.returncode != 0 or not os.path.getsize(tmp):
        try: os.remove(tmp)
        except OSError: pass
        raise RuntimeError("ffmpeg (recorte): " + r.stderr.strip())
    os.replace(tmp, path)

def _output_rects_in_image(outputs, img_w, img_h):
    """
    {nombre: (x, y, w, h)} de cada monitor en píxeles de la captura del portal
    (que cubre todo el escritorio). Se deduce la escala imagen/escritorio.
    """
    boxes = {}
    for name, info in outputs:
        m = re.search(r'(\d+)x(\d+)\s*@\s*(-?\d+),\s*(-?\d+)', info)
        if m:
            w, h, x, y = (int(v) for v in m.groups())
            boxes[name] = (x, y, w, h)
    if not boxes:
        return {}
    minx = min(b[0] for b in boxes.values())
    miny = min(b[1] for b in boxes.values())
    bw = max(b[0] + b[2] for b in boxes.values()) - minx
    k = img_w / bw if bw else 1.0
    if abs(k - 1.0) < 0.01:
        k = 1.0
    out = {}
    for name, (x, y, w, h) in boxes.items():
        rx, ry = max(0, round((x - minx) * k)), max(0, round((y - miny) * k))
        rw, rh = min(round(w * k), img_w - rx), min(round(h * k), img_h - ry)
        if rw > 0 and rh > 0:
            out[name] = (rx, ry, rw, rh)
    return out

def _pick_area_in_image(path, crop=None, screen=None):
    """Selector integrado sobre una imagen → 'X,Y WxH' en píxeles de la imagen."""
    helper = paths.helper("area_selector.py")
    cmd = [sys.executable, helper, "--image", path]
    if crop:
        cmd += ["--crop", f"{crop[0]},{crop[1]} {crop[2]}x{crop[3]}"]
    if screen:
        cmd += ["--screen", screen]
    r = subprocess.run(cmd, capture_output=True, text=True)
    out = r.stdout.strip()
    if r.returncode == 1 or (r.returncode == 0 and not out):
        raise CancelledError()
    if r.returncode != 0 or not _parse_geometry(out):
        raise RuntimeError("selector de área: " + (r.stderr.strip() or "error desconocido"))
    return out

def _portal_shot(dest, interactive=False):
    if not compat.has_gi_portal():
        raise RuntimeError("Falta PyGObject (python3-gi / python-gobject) para usar "
                           "xdg-desktop-portal en esta sesión.")
    helper = paths.helper("portal_helper.py")
    cmd = [sys.executable, helper, "screenshot", dest]
    if interactive:
        cmd.append("--interactive")
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if r.returncode == 3:
        raise CancelledError()
    if r.returncode != 0 or not os.path.getsize(dest):
        raise RuntimeError("portal: " + (r.stderr.strip() or "captura fallida"))

def _screenshot_portal(dest, mode, output_name=None):
    """
    GNOME/KDE Wayland: el portal solo entrega el escritorio completo, así que
    SnapWay lo recorta: al monitor elegido (modo pantalla) o al área que se
    marca sobre ese monitor con el selector integrado (modo área).
    Si el recorte no se puede calcular, se cae al diálogo propio del portal.
    """
    t0 = time.monotonic()
    _portal_shot(dest)                       # sin diálogo: escritorio completo
    _dbg("captura del portal", t0)
    size = _image_size(dest)
    outputs = get_outputs()
    rects = _output_rects_in_image(outputs, *size) if size else {}
    if not rects:
        if mode == "area":                   # sin datos de monitores: herramienta del portal
            _portal_shot(dest, interactive=True)
        return

    monitor = rects.get(output_name) if output_name else None
    if monitor is None and len(rects) == 1:
        monitor = next(iter(rects.values())); output_name = next(iter(rects))
    if mode == "screen":
        if monitor and len(rects) > 1:
            _crop_image(dest, *monitor)
        return

    t1 = time.monotonic()
    geom = _pick_area_in_image(dest, crop=monitor, screen=output_name if monitor else None)
    _dbg("selector de área (incluye tu tiempo de arrastre)", t1)
    x, y, w, h = _parse_geometry(geom)
    _crop_image(dest, x, y, w, h)

def select_area_portal(output_name):
    """
    Área para grabar en sesiones con portal: captura del portal → selector integrado
    sobre el monitor elegido. Devuelve (fx, fy, fw, fh, w, h): fracciones del monitor
    (válidas sea cual sea la escala del flujo) y tamaño en píxeles.
    """
    fd, tmp = tempfile.mkstemp(suffix=".png", prefix="snapway_area_")
    os.close(fd)
    try:
        _portal_shot(tmp)
        size = _image_size(tmp)
        rects = _output_rects_in_image(get_outputs(), *size) if size else {}
        mon = rects.get(output_name) if output_name else None
        if mon is None and len(rects) == 1:
            output_name, mon = next(iter(rects.items()))
        if mon is None:
            raise RuntimeError("No se pudo determinar el monitor sobre el que elegir el área.")
        x, y, w, h = _parse_geometry(_pick_area_in_image(tmp, crop=mon, screen=output_name))
    finally:
        try: os.remove(tmp)
        except OSError: pass
    rx, ry, rw, rh = mon
    fx, fy = max(0.0, (x - rx) / rw), max(0.0, (y - ry) / rh)
    fw, fh = min(w / rw, 1.0 - fx), min(h / rh, 1.0 - fy)
    return fx, fy, fw, fh, w, h

def do_screenshot(mode, output_name, cursor, ss_fmt):
    method = compat.capture_method()
    if method == "none":
        raise RuntimeError("No hay sesión gráfica (DISPLAY / WAYLAND_DISPLAY).")

    grim_fmt = ss_fmt if (method == "wlroots" and ss_fmt in _GRIM_NATIVE_FMT) else "png"
    fd, tmp = tempfile.mkstemp(suffix=f".{grim_fmt}", prefix="snapway_")
    os.close(fd)
    name = auto_filename("snap", ss_fmt)
    try:
        if method == "wlroots":
            if mode == "screen":
                grim(tmp, cursor=cursor, output=output_name if output_name else None, fmt=grim_fmt)
            elif mode == "window":
                grim(tmp, cursor=cursor, geometry=active_window_geometry(), fmt=grim_fmt)
            else:
                grim(tmp, cursor=cursor, geometry=slurp(), fmt=grim_fmt)
        elif method == "x11":
            _screenshot_x11(tmp, mode, output_name, cursor)
        else:
            if mode == "window":
                raise RuntimeError("La ventana activa no está disponible en sesiones portal.")
            _screenshot_portal(tmp, mode, output_name)
    except BaseException:
        try: os.remove(tmp)
        except OSError: pass
        raise

    # Formatos que el método no produce de forma nativa → ffmpeg
    native = _GRIM_NATIVE_FMT.get(ss_fmt) if method == "wlroots" else "png"
    if ss_fmt in ("webp", "avif", "bmp") or (ss_fmt == "jpg" and native != "jpeg"):
        tmp = _convert_screenshot(tmp, ss_fmt)
    return tmp, name


# Backends de grabación

def _parse_geometry(geom_str):
    "'X,Y WxH' → (x, y, w, h) o None."
    m = re.match(r'(-?\d+),(-?\d+)\s+(\d+)x(\d+)', geom_str or "")
    if m:
        return int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    return None

class RecorderBackend:
    """Interfaz base para backends de grabación."""

    supports_pause = True

    def build_cmd(self, seg_path, cfg, output_name, geometry, audio_active, audio_dev):
        raise NotImplementedError

    def name(self):
        raise NotImplementedError


class WfRecorderBackend(RecorderBackend):
    """Backend: wf-recorder (nativo wlroots, soporte Wayland directo)."""

    supports_pause = True

    def name(self):
        return "wf-recorder"

    def build_cmd(self, seg_path, cfg, output_name, geometry, audio_active, audio_dev):
        codec = cfg.get("rec_codec", "libx264")
        real_codec = _CODEC_REAL.get(codec, codec)
        fps = int(cfg.get("rec_fps", 30))
        q_key = cfg.get("rec_quality", "1080p")
        preset = resolution_preset(q_key)
        crf = quality_crf(q_key)
        fmt = cfg.get("rec_fmt", "mp4")

        cmd = [
            "wf-recorder",
            f"--file={seg_path}",
            f"--framerate={fps}",
            f"--codec={real_codec}",
            f"--muxer={MUXER_FOR_FMT.get(fmt, 'mp4')}",
        ]
        if cfg.get("rec_no_damage", False):
            cmd += ["--no-damage"]
        if real_codec not in ("libtheora", "copy"):
            cmd += ["-p", f"crf={crf}"]
        if real_codec in ("libx264", "libx265"):
            # Preset rápido: mantiene la grabación fluida en cualquier WM
            # y evita el "renderizando..." largo al detener.
            cmd += ["-p", f"preset={effective_preset(preset['preset'], fps)}"]
        # Escalado al techo de resolución del preset elegido (sin upscale).
        cmd += ["-F", scale_filter_for(preset)]
        if output_name:
            cmd += [f"--output={output_name}"]
        if geometry:
            cmd += [f"--geometry={geometry}"]
        if audio_active:
            if audio_dev:
                cmd += [f"--audio={audio_dev}"]
            else:
                cmd += ["--audio"]
            acodec = AUDIO_CODEC_FOR_FMT.get(fmt, "aac")
            cmd += [f"--audio-codec={acodec}"]
            bitrate = AUDIO_BITRATES.get(cfg.get("audio_quality", "high"), "192k")
            cmd += ["-p", f"ab={bitrate.replace('k', '000')}"]
        return cmd


def _encode_args(cfg, audio_active, audio_dev):
    """
    Argumentos de salida de ffmpeg (códec, calidad, audio) compartidos por los
    backends basados en ffmpeg. Devuelve (args_entrada_audio, args_salida).
    Ajustes pensados para grabación en vivo y reproducción amplia (yuv420p).
    """
    codec = cfg.get("rec_codec", "libx264")
    real = _CODEC_REAL.get(codec, codec)
    fmt = cfg.get("rec_fmt", "mp4")
    fps = int(cfg.get("rec_fps", 30))
    q_key = cfg.get("rec_quality", "1080p")
    preset = resolution_preset(q_key)
    crf = quality_crf(q_key)

    # 'copy' no tiene sentido con vídeo crudo (x11grab / PipeWire): se codifica
    if real == "copy":
        real = "libvpx-vp9" if fmt == "webm" else ("libtheora" if fmt == "ogv" else "libx264")

    out = ["-c:v", real]
    if real in ("libx264", "libx265"):
        out += ["-preset", effective_preset(preset["preset"], fps), "-crf", crf,
                "-g", str(max(1, fps * 2))]
    elif real in ("libvpx-vp9", "libvpx"):
        # b:v 0 → calidad constante (sin él, crf queda limitado a ~256 kbps)
        out += ["-crf", crf, "-b:v", "0", "-deadline", "realtime", "-cpu-used", "8"]
        if real == "libvpx-vp9":
            out += ["-row-mt", "1"]
    elif real == "libaom-av1":
        out += ["-crf", crf, "-b:v", "0", "-cpu-used", "8", "-usage", "realtime",
                "-row-mt", "1"]
    elif real == "libtheora":
        out += ["-q:v", "7"]
    # Sin esto x264 puede producir yuv444 (no se reproduce en navegadores/móviles)
    if real != "libtheora":
        out += ["-pix_fmt", "yuv420p"]
    out += ["-r", str(fps)]

    a_in = []
    if audio_active:
        dev = audio_dev if audio_dev else "default"
        a_in = ["-thread_queue_size", "1024", "-use_wallclock_as_timestamps", "1",
                "-f", "pulse", "-i", dev]
        bitrate = AUDIO_BITRATES.get(cfg.get("audio_quality", "high"), "192k")
        out += ["-c:a", AUDIO_CODEC_FOR_FMT.get(fmt, "aac"), "-b:a", bitrate]
    if fmt == "mp4":
        out += ["-movflags", LIVE_MOVFLAGS, "-frag_duration", "2000000", "-flush_packets", "1"]
    out += ["-f", MUXER_FOR_FMT.get(fmt, "mp4")]
    return a_in, out


class X11GrabBackend(RecorderBackend):
    """Backend X11: ffmpeg x11grab (Xfce, MATE, Cinnamon, i3, KDE/GNOME en X11…)."""

    supports_pause = True

    def name(self):
        return "ffmpeg+x11grab"

    def build_cmd(self, seg_path, cfg, output_name, geometry, audio_active, audio_dev):
        fps = int(cfg.get("rec_fps", 30))
        preset = resolution_preset(cfg.get("rec_quality", "1080p"))

        geom = (geometry
                or (_output_geometry(output_name) if output_name else None)
                or _x11_fullscreen_geometry())
        if not geom or not _parse_geometry(geom):
            raise RuntimeError("No se pudo determinar el tamaño de pantalla de X11.")
        size, inp = _x11_display_input(geom)

        a_in, out = _encode_args(cfg, audio_active, audio_dev)
        return (["ffmpeg", "-y", "-loglevel", "warning",
                 "-thread_queue_size", "1024",
                 "-f", "x11grab", "-framerate", str(fps),
                 "-draw_mouse", "1" if cfg.get("cursor") else "0",
                 "-video_size", size, "-i", inp]
                + a_in
                + ["-vf", scale_filter_for(preset)]
                + out + [seg_path])


class PortalBackend(RecorderBackend):
    """
    Backend xdg-desktop-portal (GNOME, KDE Plasma, COSMIC… en Wayland).
    Modos:
      · «Usar el portal»: el compositor muestra su selector de pantalla/ventana tal cual.
      · «Una pantalla» / «Seleccionar área»: se pide el monitor elegido en SnapWay
        (con token de restauración no hay diálogo tras la primera vez) y, para el
        área, se recorta el flujo con ffmpeg.
    Pausa: cada reanudación abre una sesión nueva; el token de restauración hace que el
    sistema repita la misma elección sin diálogo (si el compositor no lo respeta, se
    vuelve a preguntar y, si se cancela, la grabación vuelve a la pausa sin perder nada).
    """

    supports_pause = False

    def name(self):
        return "portal+pipewire"

    def build_cmd(self, seg_path, cfg, output_name, geometry, audio_active, audio_dev):
        if not compat.portal_available():
            missing, hint = compat.missing_dependencies()
            raise RuntimeError("Faltan dependencias para grabar en esta sesión: "
                               + ", ".join(missing) + ("\n" + hint if hint else ""))
        fps = int(cfg.get("rec_fps", 30))
        preset = resolution_preset(cfg.get("rec_quality", "1080p"))
        crop = cfg.get("_portal_crop")

        a_in, out = _encode_args(cfg, audio_active, audio_dev)
        vf = []
        max_w, max_h = preset["w"], preset["h"]
        if crop:
            fx, fy, fw, fh = crop
            e = lambda v: f"'trunc(%s*{v:.6f}/2)*2'"
            vf = ["-vf", (f"crop=w={e(fw) % 'iw'}:h={e(fh) % 'ih'}:x={e(fx) % 'iw'}:y={e(fy) % 'ih'},"
                          + scale_filter_for(preset))]
            max_w, max_h = 7680, 4320       # no reducir antes de recortar
        ffmpeg = (["ffmpeg", "-y", "-loglevel", "warning",
                   "-thread_queue_size", "1024", "-use_wallclock_as_timestamps", "1",
                   "-f", "rawvideo", "-pix_fmt", "yuv420p",
                   "-video_size", "{W}x{H}", "-framerate", str(fps), "-i", "-"]
                  + a_in + vf + out + [seg_path])
        job = {"fps": fps, "cursor": bool(cfg.get("cursor")),
               "max_w": max_w, "max_h": max_h, "ffmpeg": ffmpeg}
        if cfg.get("_portal_target"):
            job.update(persist=True, monitor_only=True,
                       restore_token=cfg.get("_portal_token") or "")
        elif cfg.get("_portal_persist"):
            # Selector del sistema: se recuerda la elección (pantalla o ventana) para poder
            # pausar y reanudar sin que el sistema vuelva a preguntar
            job.update(persist=True, restore_token=cfg.get("_portal_session_token") or "")
        helper = paths.helper("portal_helper.py")
        return [sys.executable, helper, "screencast", json.dumps(job)]


def _signal_group(proc, sig):
    try:
        os.killpg(proc.pid, sig)
    except OSError:
        pass


PORTAL_CANCELLED = 3
LIVE_MOVFLAGS = "+frag_keyframe+empty_moov+default_base_moof"


def detect_best_backend(cfg, force_portal=False):
    """
    Elige el backend según el método de captura de la sesión (compat.capture_method)
    y la preferencia del usuario. Un backend forzado que no sirve en esta sesión se
    ignora (se usa el automático) en vez de fallar con un error críptico.
    """
    if force_portal:
        return PortalBackend()
    method = compat.capture_method()
    pref = cfg.get("rec_backend", "auto")

    valid = {
        "wf-recorder": method == "wlroots" and which("wf-recorder"),
        "portal":      method == "portal",
        "x11grab":     method == "x11",
    }
    if pref in valid and valid[pref]:
        pass
    else:
        pref = "auto"

    if pref == "auto":
        pref = {"wlroots": "wf-recorder", "portal": "portal", "x11": "x11grab"}.get(
            method, "wf-recorder")

    return {"wf-recorder": WfRecorderBackend,
            "portal": PortalBackend,
            "x11grab": X11GrabBackend}[pref]()


# Grabador principal con segmentos y pausa/reanuda
class Recorder:
    def __init__(self):
        self._proc_video = None   # proceso de captura de vídeo
        self._proc_audio = None   # pw-record, solo con PipeWire nativo (sin capa pulse)
        self._audio_mode = "off"  # 'pulse' | 'pipewire' | 'off'
        self._audio_node = None   # id de nodo PipeWire de la entrada (para silenciar)
        self._audio_file = ""
        self._video_t0 = None
        self._audio_t0 = None
        self._portal_ready = False
        self._portal_stream = None
        self._portal_target = None     # monitor pedido en SnapWay (None = diálogo del portal)
        self._portal_sel_name = ""
        self._portal_outs = []
        self._final_path = None
        self._seg_dir = None
        self._segments = []
        self._seg_idx = 0
        self._cfg_snap = {}
        self._out_snap = ""
        self._geom_snap = None
        self._portal_session_token = ""
        self._paused = False
        self._resumed_once = False
        self._stopping = False
        self._audio_active = False
        self._audio_dev = ""
        self._muted = False
        self._mute_spans = []
        self._mute_lock = threading.Lock()
        self._current_seg = ""
        self._backend = None
        self._audio_only = False  # grabación de solo audio (sin vídeo)
        self._audio_fmt = "mp3"
        self.notice = None        # aviso de sustitución de codec/formato: (tipo, pedido, usado)
        self._stderr_lines = []   # buffer de errores para diagnóstico
        self._stderr_lock = threading.Lock()
        atexit.register(self.kill_all)

    def kill_all(self):
        for p in (self._proc_video, self._proc_audio):
            if p is not None and p.poll() is None:
                _signal_group(p, signal.SIGKILL)

    # Propiedades
    def _main_proc(self):
        """Proceso cuya vida es la grabación: el de vídeo, o el de audio en solo audio."""
        return self._proc_audio if self._audio_only else self._proc_video

    @property
    def is_recording(self):
        p = self._main_proc()
        return p is not None and p.poll() is None

    @property
    def audio_only(self):
        return self._audio_only

    @property
    def audio_fmt(self):
        return self._audio_fmt

    @property
    def main_pid(self):
        """PID del proceso de captura en marcha (para medir su CPU), o None."""
        p = self._main_proc()
        return p.pid if p is not None and p.poll() is None else None

    @property
    def active(self):
        """Hay una grabación en curso o en pausa (en pausa no hay proceso de vídeo vivo)."""
        return self._paused or self.is_recording

    @property
    def paused(self):
        return self._paused

    @property
    def size_bytes(self):
        """Tamaño acumulado de lo grabado hasta ahora (segmentos cerrados + el actual)."""
        total = 0
        extra = [self._audio_file] if (self._audio_only and self._audio_file) else []
        for path in list(self._segments) + extra + (
                [self._current_seg] if not self._paused and not self._audio_only else []):
            try:
                total += os.path.getsize(path)
            except OSError:
                pass
        return total

    @property
    def final_dir(self):
        return os.path.dirname(self._final_path) if self._final_path else ""

    # Audio mute
    @property
    def portal_ready(self):
        return self._portal_ready or not isinstance(self._backend, PortalBackend)

    @property
    def portal_stream(self):
        return self._portal_stream

    @property
    def cancelled(self):
        p = self._proc_video
        return (isinstance(self._backend, PortalBackend)
                and p is not None and p.returncode == PORTAL_CANCELLED)

    def discard(self):
        self._stop_audio_proc()
        if self._seg_dir:
            shutil.rmtree(self._seg_dir, ignore_errors=True)

    def _audio_cmd(self, path):
        dev = self._audio_dev
        monitor = self._cfg_snap.get("audio_type") == "monitor"
        if self._audio_mode == "pipewire":
            cmd = ["pw-record", "--rate", "48000", "--channels", "2", "--format", "s16"]
            if dev:
                cmd += ["--target", dev]
            if monitor:
                cmd += ["-P", "{ stream.capture.sink=true }"]
            return cmd + [path]
        if not dev and monitor:
            sink = pactl_get_default("sink")
            dev = f"{sink}.monitor" if sink else ""
        return ["ffmpeg", "-y", "-loglevel", "error", "-thread_queue_size", "1024",
                "-f", "pulse", "-i", dev or "default",
                "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", path]

    def _start_audio_file(self):
        self._audio_file = self._current_seg + ".wav"
        try:
            self._proc_audio = subprocess.Popen(
                self._audio_cmd(self._audio_file), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
        except OSError:
            self._proc_audio = None
            return
        self._audio_t0 = time.monotonic()
        with self._mute_lock:
            self._mute_spans = [[self._audio_t0, None]] if self._muted else []
        threading.Thread(target=self._stderr_reader, args=(self._proc_audio,),
                         daemon=True).start()

    def _stop_audio_proc(self):
        p, self._proc_audio = self._proc_audio, None
        if p is None:
            return
        if p.poll() is None:
            p.send_signal(signal.SIGINT)
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _signal_group(p, signal.SIGTERM)
                try:
                    p.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    pass
        _signal_group(p, signal.SIGKILL)
        try:
            p.wait(timeout=3)
        except subprocess.TimeoutExpired:
            pass

    def _mute_filter(self, offset=0.0):
        """Filtro ffmpeg que silencia los tramos en que se pulsó «silenciar» ('' si no hubo)."""
        with self._mute_lock:
            spans = [list(sp) for sp in self._mute_spans]
        t0 = self._audio_t0 if self._audio_t0 is not None else 0.0
        parts = []
        for st, en in spans:
            a = max(0.0, st - t0) + offset
            e = "1e9" if en is None else f"{max(0.0, en - t0) + offset:.3f}"
            parts.append(f"volume=enable='between(t,{a:.3f},{e})':volume=0")
        return ",".join(parts)

    def _encode_audio_segment(self, seg):
        """Solo audio: pasa el WAV del segmento al formato elegido aplicando el silenciado.
        Si falla, el WAV se conserva (se puede recuperar a mano)."""
        wav, self._audio_file = self._audio_file, ""
        if not wav or not os.path.exists(wav):
            return
        if os.path.getsize(wav) < 100:
            try: os.remove(wav)
            except OSError: pass
            return
        af = self._mute_filter()
        bitrate = AUDIO_BITRATES.get(self._cfg_snap.get("audio_quality", "high"), "192k")
        cmd = (["ffmpeg", "-y", "-loglevel", "error", "-i", wav]
               + (["-af", af] if af else []) + ["-vn"]
               + codecs.audio_encode_args(self._audio_fmt, bitrate) + [seg])
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0 and os.path.exists(seg) and os.path.getsize(seg) > 0:
            try: os.remove(wav)
            except OSError: pass
            return
        with self._stderr_lock:
            self._stderr_lines.append("codificación de audio: " + r.stderr.strip()[-300:])

    def _mux_audio(self, seg):
        wav, self._audio_file = self._audio_file, ""
        if not wav or not os.path.exists(seg) or not os.path.exists(wav):
            return
        if os.path.getsize(wav) < 100:
            return
        fmt = self._cfg_snap.get("rec_fmt", "mp4")
        out = f"{seg}.mux.{fmt}"
        offset = 0.0
        if self._video_t0 is not None and self._audio_t0 is not None:
            offset = max(-5.0, min(5.0, self._audio_t0 - self._video_t0))
        mute_af = self._mute_filter(offset)
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", seg,
               "-itsoffset", f"{offset:.3f}", "-i", wav,
               "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
               *(["-af", mute_af] if mute_af else []),
               "-c:a", AUDIO_CODEC_FOR_FMT.get(fmt, "aac"),
               "-b:a", AUDIO_BITRATES.get(self._cfg_snap.get("audio_quality", "high"), "192k"),
               "-shortest"]
        if fmt == "mp4":
            cmd += ["-movflags", LIVE_MOVFLAGS]
        r = subprocess.run(cmd + [out], capture_output=True, text=True)
        if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 0:
            os.replace(out, seg)
            return
        with self._stderr_lock:
            self._stderr_lines.append("mux de audio: " + r.stderr.strip()[-300:])

    # Segmentos
    def _new_seg_path(self):
        fmt = self._audio_fmt if self._audio_only else self._cfg_snap.get("rec_fmt", "mp4")
        self._seg_idx += 1
        return os.path.join(self._seg_dir, f"seg_{self._seg_idx:04d}.{fmt}")

    def _stderr_reader(self, proc):
        """Lee stderr del proceso en background y lo guarda."""
        try:
            for line in proc.stderr:
                decoded = line.decode(errors="replace").rstrip()
                with self._stderr_lock:
                    self._stderr_lines.append(decoded)
                    if len(self._stderr_lines) > 200:
                        self._stderr_lines.pop(0)
        except (OSError, ValueError):
            pass

    def _stdout_reader(self, proc):
        """Eventos JSON del helper del portal: 'selected' (qué eligió el usuario) y 'recording'."""
        try:
            for line in proc.stdout:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                kind = ev.get("event")
                if kind == "selected":
                    self._portal_stream = ev
                    k, label = portal_stream_label(self._portal_outs, ev)
                    self._portal_sel_name = label if k == "monitor" else ""
                elif kind == "token":
                    # Se guarda bajo el monitor realmente elegido (no el pedido)
                    if self._portal_target and self._portal_sel_name:
                        _save_token(self._portal_sel_name, ev.get("value"))
                    elif not self._portal_target:
                        self._portal_session_token = ev.get("value") or ""
                elif kind == "recording":
                    self._video_t0 = time.monotonic()
                    if self._audio_active:
                        self._start_audio_file()
                    self._portal_ready = True
        except (OSError, ValueError):
            pass

    def _start_segment(self):
        seg_path = self._new_seg_path()
        if self._audio_only:
            self._current_seg = seg_path
            self._video_t0 = None
            self._start_audio_file()
            if self._proc_audio is None:
                raise RuntimeError("No se pudo iniciar la captura de audio "
                                   "(¿están instalados ffmpeg y pw-record/pactl?).")
            return
        cmd = self._backend.build_cmd(
            seg_path,
            self._cfg_snap,
            self._out_snap,
            self._geom_snap,
            False,
            "",
        )

        portal = isinstance(self._backend, PortalBackend)
        self._proc_video = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE if portal else subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        self._current_seg = seg_path
        self._audio_t0 = None
        self._video_t0 = None
        threading.Thread(target=self._stderr_reader, args=(self._proc_video,), daemon=True).start()
        if portal:
            threading.Thread(target=self._stdout_reader, args=(self._proc_video,), daemon=True).start()
        else:
            self._video_t0 = time.monotonic()
            if self._audio_active:
                self._start_audio_file()

    def _stop_segment(self, timeout=90, on_done=None):
        if self._audio_only:
            def _wait_audio():
                self._stop_audio_proc()
                self._encode_audio_segment(self._current_seg)
                try:
                    if os.path.exists(self._current_seg) and os.path.getsize(self._current_seg) > 0:
                        self._segments.append(self._current_seg)
                except OSError:
                    pass
                if on_done:
                    on_done()
            threading.Thread(target=_wait_audio, daemon=True).start()
            return
        if not self._proc_video or self._proc_video.poll() is not None:
            self._stop_audio_proc()
            if on_done: on_done()
            return

        try:
            self._proc_video.send_signal(signal.SIGINT)
        except ProcessLookupError:
            pass

        def _wait():
            try:
                self._proc_video.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                _signal_group(self._proc_video, signal.SIGTERM)
                try:
                    self._proc_video.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            _signal_group(self._proc_video, signal.SIGKILL)
            try:
                self._proc_video.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
            self._stop_audio_proc()
            self._mux_audio(self._current_seg)
            try:
                if os.path.exists(self._current_seg) and os.path.getsize(self._current_seg) > 0:
                    self._segments.append(self._current_seg)
            except OSError:
                pass
            if on_done:
                on_done()

        threading.Thread(target=_wait, daemon=True).start()

    # API pública
    @property
    def portal_target(self):
        return self._portal_target

    def start(self, cfg, mode, output_name, geometry=None):
        """
        mode: 'screen' | 'area' | 'window' | 'portal' (diálogo del sistema tal cual).
        Con portal, 'screen'/'area' usan el monitor elegido en SnapWay (output_name).
        """
        cfg = dict(cfg)
        self.notice = None
        if cfg.get("rec_kind", "video") == "audio":
            return self._start_audio_only(cfg)
        self._audio_only = False
        force_portal = (mode == "portal")
        use_portal = force_portal or compat.capture_method() == "portal"
        target = None
        if use_portal and not force_portal:
            target = output_name or None
            if mode == "area":
                fx, fy, fw, fh, aw, ah = select_area_portal(target)
                cfg["_portal_crop"] = (fx, fy, fw, fh)
                geometry = f"0,0 {aw}x{ah}"          # solo informativo (estado)
            if target:
                cfg["_portal_target"] = target
                cfg["_portal_token"] = _load_tokens().get(target, "")
        elif mode == "area" and not use_portal:
            geometry = select_area()
        elif mode == "window":
            if use_portal:
                raise RuntimeError("La ventana activa no está disponible en sesiones portal.")
            geometry = active_window_geometry()

        fmt = cfg.get("rec_fmt", "mp4")
        codec = cfg.get("rec_codec", "libx264")
        err = validate_codec_fmt(codec, fmt)
        if err:
            raise ValueError(err)
        if not codecs.container_available(fmt):
            raise ValueError(f"Este ffmpeg no puede escribir el formato '{fmt}'.")
        usable, changed = codecs.resolve_video_codec(codec, fmt, CODEC_CONTAINERS)
        if usable is None:
            raise ValueError(f"Este ffmpeg no tiene ningún codec de vídeo disponible para '{fmt}'.")
        if changed:
            self.notice = ("codec", codec, usable)
            cfg["rec_codec"] = usable

        audio_mode = "off"
        if cfg.get("audio", False):
            audio_mode = audio_backend()
            if not audio_mode:
                raise RuntimeError("No hay PipeWire ni PulseAudio activo para capturar audio.")

        name = auto_filename("rec", fmt)
        save_dir = (cfg.get("rec_save_dir") or "").strip()
        if save_dir and os.path.isdir(save_dir):
            dest_dir = save_dir
        else:
            dest_dir = VIDEOS_DIR
        final_path = os.path.join(dest_dir, name)

        self._final_path = final_path
        try:
            self._seg_dir = tempfile.mkdtemp(prefix=".snapway_segs_", dir=dest_dir)
        except OSError:
            self._seg_dir = tempfile.mkdtemp(prefix="snapway_segs_")
        self._segments = []
        self._seg_idx = 0
        self._paused = False
        self._resumed_once = False
        self._stopping = False
        self._cfg_snap = dict(cfg)
        self._out_snap = output_name or ""
        self._geom_snap = geometry
        self._audio_active = cfg.get("audio", False)
        self._audio_dev = cfg.get("audio_dev", "").strip() if self._audio_active else ""
        self._audio_mode = audio_mode
        self._audio_node = (_pw_source_id(self._audio_dev)
                            if audio_mode == "pipewire" else None)
        self._audio_file = ""
        self._portal_ready = False
        self._portal_stream = None
        self._muted = False
        self._mute_spans = []
        self._current_seg = ""
        self._stderr_lines = []

        with self._stderr_lock:
            self._stderr_lines = []

        self._portal_target = target
        self._portal_session_token = ""
        if use_portal and not target:
            cfg["_portal_persist"] = True
            self._cfg_snap["_portal_persist"] = True
        self._portal_sel_name = ""
        self._portal_outs = get_outputs() if use_portal else []
        self._backend = detect_best_backend(cfg, force_portal)
        try:
            self._start_segment()
        except BaseException:
            shutil.rmtree(self._seg_dir, ignore_errors=True)
            raise

        if isinstance(self._backend, PortalBackend):
            if not target:
                mode_str = "selección del sistema"
            elif geometry:
                g = _parse_geometry(geometry)
                mode_str = f"área {g[2]}x{g[3]} en {target}"
            else:
                mode_str = f"output {target}"
        elif geometry:
            g = _parse_geometry(geometry)
            kind = "ventana" if mode == "window" else "área"
            mode_str = f"{kind} {g[2]}x{g[3]}" if g else f"{kind} seleccionada"
        else:
            mode_str = f"output {output_name}" if output_name else "pantalla completa"
        return final_path, name, mode_str

    def _start_audio_only(self, cfg):
        """Grabación de solo audio: sin captura de pantalla, portal ni backend de vídeo.
        Cada tramo (entre pausas) se graba en WAV y se codifica al parar; al final se unen."""
        if not which("ffmpeg"):
            raise RuntimeError("ffmpeg no está instalado: hace falta para codificar el audio.")
        audio_mode = audio_backend()
        if not audio_mode:
            raise RuntimeError("No hay PipeWire ni PulseAudio activo para capturar audio.")
        fmt, changed = codecs.resolve_audio_format(cfg.get("audio_fmt", "mp3"))
        if changed:
            self.notice = ("audio_fmt", cfg.get("audio_fmt", "mp3"), fmt)
        cfg["audio"] = True

        name = auto_filename("audio", fmt)
        save_dir = (cfg.get("audio_save_dir") or "").strip()
        dest_dir = save_dir if save_dir and os.path.isdir(save_dir) else MUSIC_DIR
        self._final_path = os.path.join(dest_dir, name)
        try:
            self._seg_dir = tempfile.mkdtemp(prefix=".snapway_segs_", dir=dest_dir)
        except OSError:
            self._seg_dir = tempfile.mkdtemp(prefix="snapway_segs_")
        self._segments = []
        self._seg_idx = 0
        self._paused = False
        self._resumed_once = False
        self._stopping = False
        self._audio_only = True
        self._audio_fmt = fmt
        self._cfg_snap = dict(cfg)
        self._out_snap = ""
        self._geom_snap = None
        self._audio_active = True
        self._audio_dev = (cfg.get("audio_dev") or "").strip()
        self._audio_mode = audio_mode
        self._audio_node = (_pw_source_id(self._audio_dev)
                            if audio_mode == "pipewire" else None)
        self._audio_file = ""
        self._portal_ready = False
        self._portal_stream = None
        self._portal_target = None
        self._portal_session_token = ""
        self._portal_sel_name = ""
        self._muted = False
        self._mute_spans = []
        self._current_seg = ""
        self._backend = None
        with self._stderr_lock:
            self._stderr_lines = []
        try:
            self._start_segment()
        except BaseException:
            self._stop_audio_proc()
            shutil.rmtree(self._seg_dir, ignore_errors=True)
            raise
        return self._final_path, name, "audio"

    @property
    def supports_pause(self):
        if self._audio_only:
            return True
        if not self._backend:
            return False
        return True if isinstance(self._backend, PortalBackend) else self._backend.supports_pause

    def pause(self, on_paused=None):
        if self._paused or self._stopping or not self.supports_pause:
            return
        self._paused = True
        self._stop_segment(on_done=on_paused)

    def resume(self):
        if not self._paused or self._stopping:
            return
        self._paused = False
        self._resumed_once = True
        if isinstance(self._backend, PortalBackend):
            if self._portal_target:
                self._cfg_snap["_portal_token"] = _load_tokens().get(self._portal_target, "")
            else:
                self._cfg_snap["_portal_session_token"] = self._portal_session_token
            self._portal_ready = False
        self._start_segment()

    def recover_to_pause(self):
        """Si falla el segmento tras reanudar (p. ej. se cancela el diálogo del portal),
        se conserva lo grabado y se vuelve a la pausa en vez de perderlo todo."""
        if self._resumed_once and self._segments and not self._stopping:
            self._paused = True
            self._stop_audio_proc()
            return True
        return False

    def cancel_recording(self, on_done=None):
        """Detiene y borra todo lo grabado (no se guarda ningún archivo)."""
        if self._stopping:
            return
        self._stopping = True

        def _after():
            self._paused = False
            self.discard()
            if on_done:
                on_done()

        if self._paused:
            _after()
        else:
            self._kill_segment(on_done=_after)

    def _kill_segment(self, on_done=None):
        """Descartar: se mata la captura y el audio de inmediato.

        No hace falta finalizar el archivo (SIGINT + esperar al codificador, hasta 90 s)
        ni mezclar el audio con ffmpeg: todo se va a borrar igualmente.
        """
        procs = [p for p in (self._proc_video, self._proc_audio) if p is not None]
        self._proc_audio = None
        for p in procs:
            _signal_group(p, signal.SIGKILL)

        def _reap():
            for p in procs:
                try:
                    p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            if on_done:
                on_done()

        threading.Thread(target=_reap, daemon=True).start()

    def set_mute(self, mute: bool):
        if mute == self._muted:
            return
        self._muted = mute
        if not self._audio_active:
            return
        now = time.monotonic()
        with self._mute_lock:
            if mute:
                self._mute_spans.append([now, None])
            elif self._mute_spans and self._mute_spans[-1][1] is None:
                self._mute_spans[-1][1] = now

    def stop(self, on_done=None):
        if self._stopping:
            return
        self._stopping = True

        def _after_last_segment():
            self._concat_and_cleanup(on_done)

        if self._paused:
            self._paused = False
            _after_last_segment()
        else:
            self._stop_segment(on_done=_after_last_segment)

    def _faststart(self, path):
        tmp = path + ".fs.part"
        try:
            r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", path, "-c", "copy",
                                "-movflags", "+faststart", "-f", "mp4", tmp],
                               capture_output=True, text=True)
            if r.returncode == 0 and os.path.getsize(tmp) > 0:
                os.replace(tmp, path)
        except OSError:
            pass
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def _concat_and_cleanup(self, on_done=None):
        segments = self._segments
        final = self._final_path
        seg_dir = self._seg_dir
        audio_only = self._audio_only
        fmt = self._audio_fmt if audio_only else self._cfg_snap.get("rec_fmt", "mp4")
        out_args = (["-f", codecs.audio_muxer(fmt)]
                    + (["-movflags", "+faststart"] if fmt == "m4a" else [])) if audio_only else []

        def _run():
            stderr_out = ""
            try:
                if not segments:
                    if audio_only:
                        with self._stderr_lock:
                            stderr_out = "\n".join(self._stderr_lines)
                elif len(segments) == 1:
                    shutil.move(segments[0], final)
                else:
                    list_path = os.path.join(seg_dir, "concat.txt")
                    with open(list_path, "w") as f:
                        for s in segments:
                            esc = s.replace("'", "'\\''")
                            f.write(f"file '{esc}'\n")
                    r = subprocess.run(
                        ["ffmpeg", "-y", "-f", "concat", "-safe", "0",
                         "-i", list_path, "-c", "copy", *out_args, final],
                        capture_output=True, text=True)
                    if r.returncode != 0:
                        stderr_out = r.stderr
                if not stderr_out and segments and fmt == "mp4" and not audio_only:
                    self._faststart(final)
            except Exception as e:
                stderr_out = str(e)
            if stderr_out:
                stderr_out += f"\nLos segmentos se conservaron en {seg_dir}"
            else:
                shutil.rmtree(seg_dir, ignore_errors=True)
            if on_done:
                on_done(final, stderr_out)

        threading.Thread(target=_run, daemon=True).start()

    def check_alive(self):
        if self._paused or self._stopping:
            return True
        proc = self._main_proc()
        if proc is None:
            return False
        if proc.poll() is None:
            return True
        _signal_group(proc, signal.SIGKILL)
        self._stop_audio_proc()
        return False

    def read_stderr(self):
        with self._stderr_lock:
            return "\n".join(self._stderr_lines[-50:])
