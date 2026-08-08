"""
SnapWay — Engine
Config, detección de monitores, captura, grabación.
Backend de grabación: ffmpeg + PipeWire (xdg-desktop-portal screencast)
con fallback a wf-recorder. Audio exclusivamente PipeWire/PulseAudio.
"""

import subprocess, os, json, signal, threading, datetime, tempfile, shutil, time
import re

VERSION   = "2.0"
WEBSITE   = "https://cuerdos.github.io"
COPYRIGHT = "© CuerdOS 2026"
LICENSE   = "GNU GPL 3.0"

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

def resolution_preset(key):
    return RESOLUTION_PRESETS.get(key, RESOLUTION_PRESETS["1080p"])

def scale_filter_for(preset, src_w=None, src_h=None):
    """
    Devuelve la expresión de escalado ffmpeg/lavfi para no exceder la resolución
    del preset, sin hacer upscale si la fuente es menor. Mantiene relación de
    aspecto (par de píxeles) con el lado ausente calculado automáticamente.
    """
    w, h = preset["w"], preset["h"]
    return f"scale='min({w},iw)':'min({h},ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"

# Mapeo de nombre de interfaz al codec real de ffmpeg
_CODEC_REAL = {
    "libx264":     "libx264",
    "libx265":     "libx265",
    "libvpx-vp9":  "libvpx-vp9",
    "libvpx":      "libvpx",
    "libtheora":   "libtheora",
    "av1 (libaom)": "libaom-av1",
    "copy":        "copy",
}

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


_available_encoders_cache = None

def get_available_encoders(force=False):
    """
    Consulta `ffmpeg -encoders` y devuelve el subconjunto de CODECS que
    ffmpeg realmente tiene compilados/disponibles en este sistema.
    Se cachea en memoria (el resultado no cambia durante la ejecución).
    Si la detección falla por algún motivo, se asume que todos los
    codecs declarados en CODECS están disponibles (comportamiento
    anterior, sin filtrado) para no romper la app.
    """
    global _available_encoders_cache
    if _available_encoders_cache is not None and not force:
        return _available_encoders_cache

    available = set()
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"],
                            capture_output=True, text=True, timeout=5)
        output = r.stdout if r.returncode == 0 else ""
    except Exception:
        output = ""

    if output:
        for name in CODECS:
            if name == "copy":
                available.add(name)
                continue
            real = _CODEC_REAL.get(name, name)
            if re.search(r'\b' + re.escape(real) + r'\b', output):
                available.add(name)
    else:
        # No se pudo consultar ffmpeg: no filtramos, dejamos todo disponible.
        available = set(CODECS)

    _available_encoders_cache = available
    return available


def get_xdg_dir(name):
    try:
        r = subprocess.run(['xdg-user-dir', name], capture_output=True, text=True, timeout=2)
        if r.returncode == 0:
            path = r.stdout.strip()
            if os.path.isabs(path) and os.path.exists(path):
                return path
    except:
        pass
    if name == "PICTURES":
        return os.path.expanduser("~/Pictures")
    elif name == "VIDEOS":
        return os.path.expanduser("~/Videos")
    return os.path.expanduser(f"~/{name.lower().capitalize()}")

PICTURES_DIR = get_xdg_dir("PICTURES")
VIDEOS_DIR   = get_xdg_dir("VIDEOS")
os.makedirs(PICTURES_DIR, exist_ok=True)
os.makedirs(VIDEOS_DIR, exist_ok=True)


CFG_DIR  = os.path.expanduser("~/.config/snapway")
CFG_FILE = os.path.join(CFG_DIR, "config.json")

DEFAULTS = {
    "lang":           "auto",
    "ss_fmt":         "png",
    "rec_fmt":        "mp4",
    "rec_codec":      "libx264",
    "rec_fps":        30,
    "rec_quality":    "1080p",
    "cursor":         False,
    "notify":         True,
    "audio":          False,
    "audio_type":     "source",   # 'source' (mic) o 'monitor' (loopback)
    "audio_dev":      "",
    "audio_quality":  "medium",   # 'medium' (128k), 'high' (192k), 'very_high' (320k)
    "rec_backend":    "auto",     # 'auto', 'ffmpeg-pw', 'wf-recorder'
    "single_instance": False,
    "rec_save_dir":   "",        # carpeta de destino personalizada ('' = VIDEOS_DIR)
    "rec_max_duration": 0,       # límite de duración en minutos (0 = sin límite)
    "rec_no_damage":  False,     # forzar tasa de fotogramas constante (wf-recorder -D)
}

def cfg_load():
    cfg = dict(DEFAULTS)
    try:
        with open(CFG_FILE) as f:
            saved = json.load(f)
            for k in DEFAULTS:
                if k in saved:
                    cfg[k] = saved[k]
    except:
        pass
    return cfg

def cfg_save(cfg):
    try:
        os.makedirs(CFG_DIR, exist_ok=True)
        with open(CFG_FILE, "w") as f:
            json.dump(cfg, f, indent=2)
    except:
        pass


class CancelledError(Exception):
    pass

def which(cmd):
    return subprocess.run(["which", cmd], capture_output=True).returncode == 0

def short_path(path):
    h = os.path.expanduser("~")
    return "~" + path[len(h):] if path.startswith(h) else path

def check_deps():
    missing = []
    # Siempre necesarios
    for t in ("grim", "slurp", "ffmpeg"):
        if not which(t):
            missing.append(t)
    # wf-recorder es opcional (fallback)
    return missing

def quality_crf(quality_key):
    if quality_key in RESOLUTION_PRESETS:
        return RESOLUTION_PRESETS[quality_key]["crf"]
    return _CRF.get(quality_key, "21")

def auto_filename(prefix, fmt):
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{prefix}_{ts}.{fmt}"


# Detección de PipeWire / WirePlumber
def is_pipewire():
    try:
        if subprocess.run(["pgrep", "-x", "pipewire"], capture_output=True).returncode == 0:
            return True
    except:
        pass
    try:
        r = subprocess.run(["wpctl", "status"], capture_output=True, text=True, timeout=2)
        if r.returncode == 0 and r.stdout.strip():
            return True
    except:
        pass
    try:
        r = subprocess.run(["pactl", "info"], capture_output=True, text=True, timeout=2)
        if r.returncode == 0 and "PipeWire" in r.stdout:
            return True
    except:
        pass
    return False

def is_wireplumber():
    try:
        return subprocess.run(["pgrep", "-x", "wireplumber"], capture_output=True).returncode == 0
    except:
        return False

def pactl_json_list(kind):
    try:
        r = subprocess.run(['pactl', '--format=json', 'list', kind],
                           capture_output=True, text=True, timeout=4)
        if r.returncode == 0 and r.stdout.strip():
            data = json.loads(r.stdout)
            if isinstance(data, list):
                return data
    except:
        pass
    return []

def pactl_get_default(kind):
    try:
        r = subprocess.run(['pactl', 'get-default-' + kind], capture_output=True, text=True, timeout=2)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except:
        pass
    return None

def pactl_cmd(*args):
    try:
        subprocess.run(['pactl'] + list(args), capture_output=True, timeout=2)
        return True
    except:
        return False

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
                if not o.get("enabled"):
                    continue
                name = o.get("name", "?")
                sz   = o.get("currentMode", {}).get("size", {})
                pos  = o.get("pos", {})
                w    = sz.get("width", "?")
                h    = sz.get("height", "?")
                x    = pos.get("x", 0)
                y    = pos.get("y", 0)
                results.append((name, f"{w}x{h} @ {x},{y}"))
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
            for line in r.stdout.splitlines():
                # "Output: 1 DP-1" o "Output: 2 HDMI-A-1"
                m = re.match(r'\s*Output:\s*\d+\s+(\S+)', line)
                if m:
                    if cur_name and cur_size and enabled:
                        info = cur_size + (" @ " + cur_pos if cur_pos else "")
                        results.append((cur_name, info))
                    cur_name = m.group(1)
                    cur_size = ""
                    cur_pos  = ""
                    enabled  = True
                elif re.search(r'enabled:\s*false', line, re.I):
                    enabled = False
                elif re.search(r'size:', line, re.I):
                    m2 = re.search(r'(\d+)x(\d+)', line)
                    if m2:
                        cur_size = f"{m2.group(1)}x{m2.group(2)}"
                elif re.search(r'\bpos(?:ition)?:', line, re.I):
                    m2 = re.search(r'(\d+)\s*,\s*(\d+)', line)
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


def get_outputs():
    """
    Retorna lista de (nombre, info) para todos los displays activos.
    Orden de intentos:
      1. wl-randr  (más compatible, usa xdg-output)
      2. wlr-randr (wlroots: sway, hyprland, etc.)
      3. swaymsg   (Sway nativo)
      4. hyprctl   (Hyprland nativo)
      5. kscreen-doctor (KDE Plasma)
      6. GNOME via gnome-randr / gdbus Mutter
      7. xrandr    (fallback X11/XWayland)
    """
    de = _detect_de()

    # 1+2. wl-randr / wlr-randr
    for cmd in ["wl-randr", "wlr-randr"]:
        try:
            r = subprocess.run([cmd], capture_output=True, text=True, timeout=3)
            if r.returncode == 0 and r.stdout.strip():
                results = _parse_wlr_randr_output(r.stdout)
                if results:
                    return results
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass

    # 3. Sway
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
    except:
        pass

    # 4. Hyprland
    try:
        r = subprocess.run(["hyprctl", "monitors", "-j"],
                           capture_output=True, text=True, timeout=2)
        if r.returncode == 0 and r.stdout.strip():
            results = []
            for m in json.loads(r.stdout):
                results.append((
                    m.get("name", "?"),
                    f"{m.get('width','?')}x{m.get('height','?')}"
                    f" @ {m.get('x',0)},{m.get('y',0)}"
                ))
            if results:
                return results
    except:
        pass

    # 5. KDE (prioritario si DE es KDE)
    if de == "kde":
        results = _get_outputs_kde()
        if results:
            return results

    # 6. GNOME (prioritario si DE es GNOME)
    if de == "gnome":
        results = _get_outputs_gnome()
        if results:
            return results

    # Intentar KDE y GNOME independientemente del DE detectado
    results = _get_outputs_kde()
    if results:
        return results
    results = _get_outputs_gnome()
    if results:
        return results

    # 7. xrandr fallback (X11 / XWayland)
    results = _get_outputs_xrandr()
    if results:
        return results

    return []


def find_current_output(outputs, connector, geom_x, geom_y):
    if connector:
        for i, (name, _) in enumerate(outputs):
            if name == connector:
                return i
    tag = f"@ {geom_x},{geom_y}"
    for i, (_, info) in enumerate(outputs):
        if tag in info:
            return i
    return 0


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

def slurp():
    r = subprocess.run(["slurp", "-d"], capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        raise CancelledError()
    return r.stdout.strip()

def _convert_screenshot(src_png, fmt):
    """Convierte un PNG capturado con grim al formato final via ffmpeg."""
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

def do_screenshot(mode, output_name, cursor, ss_dir, ss_fmt):
    grim_fmt = ss_fmt if ss_fmt in _GRIM_NATIVE_FMT else "png"
    fd, tmp = tempfile.mkstemp(suffix=f".{grim_fmt}", prefix="snapway_")
    os.close(fd)
    name = auto_filename("snap", ss_fmt)
    if mode == "screen":
        grim(tmp, cursor=cursor, output=output_name if output_name else None, fmt=grim_fmt)
    else:
        geom = slurp()
        grim(tmp, cursor=cursor, geometry=geom, fmt=grim_fmt)
    if ss_fmt in ("webp", "avif", "bmp"):
        tmp = _convert_screenshot(tmp, ss_fmt)
    return tmp, name


# Backends de grabación

def _parse_geometry(geom_str):
    "'X,Y WxH' → (x, y, w, h) o None."
    m = re.match(r'(\d+),(\d+)\s+(\d+)x(\d+)', geom_str or "")
    if m:
        return int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    return None

def _get_pipewire_node_for_output(output_name):
    """
    Intenta obtener el nodo PipeWire que corresponde a un output Wayland.
    Usa pw-cli list-objects para encontrar el nodo de captura de pantalla.
    Retorna el node id (str) o None.
    """
    try:
        r = subprocess.run(["pw-cli", "list-objects", "Node"],
                           capture_output=True, text=True, timeout=4)
        if r.returncode != 0:
            return None
        current_id = None
        current_props = {}
        for line in r.stdout.splitlines():
            line = line.strip()
            id_m = re.match(r'id\s+(\d+),', line)
            if id_m:
                cls = current_props.get("media.class", "")
                nname = current_props.get("node.name", "")
                ndesc = current_props.get("node.description", "")
                if "Video/Source" in cls or "Video/Output" in cls:
                    if output_name and (output_name in nname or output_name in ndesc):
                        return current_id
                current_id = id_m.group(1)
                current_props = {}
            prop_m = re.search(r'"([^"]+)"\s*=\s*"([^"]*)"', line)
            if prop_m:
                current_props[prop_m.group(1)] = prop_m.group(2)
    except:
        pass
    return None


class RecorderBackend:
    """Interfaz base para backends de grabación."""

    def build_cmd(self, seg_path, cfg, output_name, geometry, audio_active, audio_dev):
        raise NotImplementedError

    def name(self):
        raise NotImplementedError


class WfRecorderBackend(RecorderBackend):
    """Backend: wf-recorder (nativo wlroots, soporte Wayland directo)."""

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
            cmd += ["-p", f"preset={preset['preset']}"]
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


class FfmpegPipeWireBackend(RecorderBackend):
    """
    Backend: ffmpeg con fuente PipeWire para vídeo + audio PipeWire.
    Usa el módulo pipewire de ffmpeg (AVFoundation de Linux).
    Requiere: ffmpeg compilado con --enable-libpipewire o usando kmsgrab/v4l2.
    Fallback: usa x11grab si no hay pipewire disponible.
    """

    def name(self):
        return "ffmpeg+pipewire"

    def _has_pipewire_input(self):
        """Verifica si ffmpeg tiene soporte de input pipewire."""
        try:
            r = subprocess.run(["ffmpeg", "-hide_banner", "-devices"],
                               capture_output=True, text=True, timeout=3)
            return "pipewire" in r.stdout.lower()
        except:
            return False

    def _has_kmsgrab(self):
        try:
            r = subprocess.run(["ffmpeg", "-hide_banner", "-devices"],
                               capture_output=True, text=True, timeout=3)
            return "kmsgrab" in r.stdout.lower()
        except:
            return False

    def build_cmd(self, seg_path, cfg, output_name, geometry, audio_active, audio_dev):
        codec = cfg.get("rec_codec", "libx264")
        real_codec = _CODEC_REAL.get(codec, codec)
        fps = int(cfg.get("rec_fps", 30))
        q_key = cfg.get("rec_quality", "1080p")
        preset = resolution_preset(q_key)
        crf = quality_crf(q_key)
        fmt = cfg.get("rec_fmt", "mp4")
        acodec = AUDIO_CODEC_FOR_FMT.get(fmt, "aac")

        if self._has_pipewire_input():
            # ffmpeg -f pipewire -i auto ...
            cmd = [
                "ffmpeg", "-y",
                "-f", "pipewire",
                "-framerate", str(fps),
                "-i", "auto",
            ]
        else:
            # Fallback: wf-recorder hace el trabajo de captura Wayland
            return WfRecorderBackend().build_cmd(
                seg_path, cfg, output_name, geometry, audio_active, audio_dev)

        if audio_active:
            dev = audio_dev if audio_dev else "default"
            cmd += ["-f", "pulse", "-i", dev]

        cmd += ["-vcodec", real_codec]
        if real_codec in ("libx264", "libx265"):
            cmd += ["-preset", preset["preset"], "-tune", "zerolatency"]
        if real_codec not in ("libtheora", "copy", "libaom-av1"):
            cmd += ["-crf", crf]
        elif real_codec == "libaom-av1":
            cmd += ["-crf", crf, "-b:v", "0"]

        cmd += ["-r", str(fps)]

        vf = scale_filter_for(preset)
        if geometry:
            coords = _parse_geometry(geometry)
            if coords:
                x, y, w, h = coords
                vf = f"crop={w}:{h}:{x}:{y}," + vf
        cmd += ["-vf", vf]

        if audio_active:
            bitrate = AUDIO_BITRATES.get(cfg.get("audio_quality", "high"), "192k")
            cmd += ["-acodec", acodec, "-b:a", bitrate]

        cmd += ["-f", MUXER_FOR_FMT.get(fmt, "mp4"), seg_path]
        return cmd


class FfmpegWaylandBackend(RecorderBackend):
    """
    Backend: ffmpeg con wf-recorder como capturador de pantalla Wayland,
    luego ffmpeg re-encoda. Máxima compatibilidad en wlroots/sway/hyprland.
    Captura vídeo RAW con wf-recorder y audio separado con ffmpeg+pulse,
    luego los mezcla.
    """

    def name(self):
        return "ffmpeg+wayland"

    def build_cmd(self, seg_path, cfg, output_name, geometry, audio_active, audio_dev):
        # Este backend usa un flujo especial (pipe), no un comando simple.
        # Se maneja directamente en Recorder._start_segment_wayland()
        return None


def detect_best_backend(cfg):
    """
    Determina el mejor backend disponible.
    Orden de preferencia: wf-recorder (nativo, rápido en cualquier WM)
    → ffmpeg+pipewire → error
    """
    backend_pref = cfg.get("rec_backend", "auto")
    if backend_pref == "wf-recorder" and which("wf-recorder"):
        return WfRecorderBackend()
    if backend_pref == "ffmpeg-pw":
        return FfmpegPipeWireBackend()
    # Auto
    if which("wf-recorder"):
        return WfRecorderBackend()
    if which("ffmpeg"):
        return FfmpegPipeWireBackend()
    return WfRecorderBackend()  # fallará con mensaje claro



# Grabador principal con segmentos y pausa/reanuda
class Recorder:
    def __init__(self):
        self._proc_video = None   # proceso de captura de vídeo
        self._proc_audio = None   # proceso de audio separado (ffmpeg+pulse, si aplica)
        self._final_path = None
        self._seg_dir = None
        self._segments = []
        self._seg_idx = 0
        self._cfg_snap = {}
        self._out_snap = ""
        self._geom_snap = None
        self._paused = False
        self._stopping = False
        self._audio_active = False
        self._audio_dev = ""
        self._muted = False
        self._current_seg = ""
        self._backend = None
        self._stderr_lines = []   # buffer de errores para diagnóstico
        self._stderr_lock = threading.Lock()

    # Propiedades
    @property
    def is_recording(self):
        if self._proc_video is None:
            return False
        return self._proc_video.poll() is None

    @property
    def is_paused(self):
        return self._paused

    @property
    def last_path(self):
        return self._final_path

    @property
    def backend_name(self):
        return self._backend.name() if self._backend else "?"

    # Audio mute
    def _set_mute(self, mute: bool):
        if not self._audio_active or not self._audio_dev:
            return
        try:
            subprocess.run(
                ["pactl", "set-source-mute", self._audio_dev, "1" if mute else "0"],
                capture_output=True, timeout=2)
        except:
            pass

    # Segmentos
    def _new_seg_path(self):
        fmt = self._cfg_snap.get("rec_fmt", "mp4")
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
        except:
            pass

    def _start_segment(self):
        seg_path = self._new_seg_path()
        cmd = self._backend.build_cmd(
            seg_path,
            self._cfg_snap,
            self._out_snap,
            self._geom_snap,
            self._audio_active,
            self._audio_dev,
        )

        self._proc_video = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        self._current_seg = seg_path
        t = threading.Thread(target=self._stderr_reader, args=(self._proc_video,), daemon=True)
        t.start()

    def _stop_segment(self, timeout=20, on_done=None):
        if not self._proc_video or self._proc_video.poll() is not None:
            if on_done: on_done()
            return

        self._set_mute(True)

        try:
            self._proc_video.send_signal(signal.SIGINT)
        except ProcessLookupError:
            pass

        def _wait():
            try:
                self._proc_video.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self._proc_video.kill()
                try: self._proc_video.wait(timeout=3)
                except: pass
            self._set_mute(self._muted)
            try:
                if os.path.exists(self._current_seg) and os.path.getsize(self._current_seg) > 0:
                    self._segments.append(self._current_seg)
            except:
                pass
            if on_done:
                on_done()

        threading.Thread(target=_wait, daemon=True).start()

    # API pública
    def start(self, cfg, mode, output_name, geometry=None):
        if mode == "area":
            geometry = slurp()

        fmt = cfg.get("rec_fmt", "mp4")
        codec = cfg.get("rec_codec", "libx264")
        err = validate_codec_fmt(codec, fmt)
        if err:
            raise ValueError(err)

        name = auto_filename("rec", fmt)
        save_dir = (cfg.get("rec_save_dir") or "").strip()
        if save_dir and os.path.isdir(save_dir):
            dest_dir = save_dir
        else:
            dest_dir = VIDEOS_DIR
        final_path = os.path.join(dest_dir, name)

        self._final_path = final_path
        self._seg_dir = tempfile.mkdtemp(prefix="snapway_segs_")
        self._segments = []
        self._seg_idx = 0
        self._paused = False
        self._stopping = False
        self._cfg_snap = dict(cfg)
        self._out_snap = output_name or ""
        self._geom_snap = geometry
        self._audio_active = cfg.get("audio", False)
        self._audio_dev = cfg.get("audio_dev", "").strip() if self._audio_active else ""
        self._muted = False
        self._current_seg = ""
        self._stderr_lines = []

        with self._stderr_lock:
            self._stderr_lines = []

        self._backend = detect_best_backend(cfg)
        self._start_segment()

        mode_str = f"output {output_name}" if output_name else "área seleccionada"
        return final_path, name, mode_str

    def pause(self, on_paused=None):
        if self._paused or self._stopping:
            return
        self._paused = True
        self._stop_segment(on_done=on_paused)

    def resume(self):
        if not self._paused or self._stopping:
            return
        self._paused = False
        self._start_segment()

    def set_mute(self, mute: bool):
        self._muted = mute
        if self._audio_active:
            self._set_mute(mute)

    def stop(self, on_done=None):
        if self._stopping:
            return
        self._stopping = True

        def _after_last_segment():
            self._concat_and_cleanup(on_done)

        if self._paused:
            _after_last_segment()
        else:
            self._stop_segment(on_done=_after_last_segment)

    def _concat_and_cleanup(self, on_done=None):
        segments = self._segments
        final = self._final_path
        seg_dir = self._seg_dir

        def _run():
            stderr_out = ""
            try:
                if not segments:
                    pass
                elif len(segments) == 1:
                    shutil.move(segments[0], final)
                else:
                    list_path = os.path.join(seg_dir, "concat.txt")
                    with open(list_path, "w") as f:
                        for s in segments:
                            f.write(f"file '{s}'\n")
                    r = subprocess.run(
                        ["ffmpeg", "-y", "-f", "concat", "-safe", "0",
                         "-i", list_path, "-c", "copy", final],
                        capture_output=True, text=True, timeout=120)
                    if r.returncode != 0:
                        stderr_out = r.stderr
            except Exception as e:
                stderr_out = str(e)
            finally:
                try:
                    shutil.rmtree(seg_dir, ignore_errors=True)
                except:
                    pass
            if on_done:
                on_done(final, stderr_out)

        threading.Thread(target=_run, daemon=True).start()

    def check_alive(self):
        if self._paused or self._stopping:
            return True
        if self._proc_video is None:
            return False
        return self._proc_video.poll() is None

    def read_stderr(self):
        with self._stderr_lock:
            return "\n".join(self._stderr_lines[-50:])

    def get_backend_name(self):
        return self._backend.name() if self._backend else "?"



# Conversión (GdkPixbuf)
def convert_pixbuf(pixbuf, dest_path, fmt):
    ext = os.path.splitext(dest_path)[1].lower()
    if ext in (".jpg", ".jpeg") or fmt == "jpg":
        pixbuf.savev(dest_path, "jpeg", ["quality"], ["90"])
    elif ext == ".webp" or fmt == "webp":
        pixbuf.savev(dest_path, "webp", [], [])
    else:
        if not dest_path.lower().endswith(".png"):
            dest_path += ".png"
        pixbuf.savev(dest_path, "png", [], [])
    return dest_path
