"""Variables de entorno SNAPWAY_*: ajustar capturas, grabación y audio desde la terminal.

Sirven para adaptar SnapWay sin tocar la ventana ni `config.json`; se aplican por
encima de la configuración guardada y **no la modifican** (valen solo para esa orden):

    SNAPWAY_REC_FPS=60 SNAPWAY_AUDIO=1 snapway --record
    SNAPWAY_SS_FORMAT=jpg SNAPWAY_CURSOR=1 snapway --capture-area

Con SnapWay ya abierto, `snapway --record` envía también sus variables a esa
instancia, así que el atajo del escritorio y la terminal se comportan igual.
Los valores no válidos se avisan por stderr y se ignoran.
"""
import os
import sys

PREFIX = "SNAPWAY_"

_TRUE = {"1", "true", "yes", "y", "on", "si", "sí", "s"}
_FALSE = {"0", "false", "no", "n", "off"}


def _bool(v):
    if isinstance(v, bool):
        return v
    t = str(v).strip().lower()
    if t in _TRUE:
        return True
    if t in _FALSE:
        return False
    raise ValueError("usa 1/0, yes/no, true/false u on/off")


def _int(lo, hi):
    def parse(v):
        if isinstance(v, bool):
            raise ValueError(f"número entre {lo} y {hi}")
        try:
            n = int(str(v).strip())
        except ValueError:
            raise ValueError(f"número entero entre {lo} y {hi}") from None
        if not lo <= n <= hi:
            raise ValueError(f"número entre {lo} y {hi}")
        return n
    return parse


def _choice(options, aliases=None):
    """`options` puede ser una función (se evalúa al validar, para no importar el motor antes)."""
    def parse(v):
        opts = list(options() if callable(options) else options)
        t = str(v).strip().lower()
        t = (aliases or {}).get(t, t)
        for o in opts:
            if o.lower() == t:
                return o
        raise ValueError("valores: " + ", ".join(opts))
    return parse


def _text(v):
    t = str(v).strip()
    if not t:
        raise ValueError("valor vacío")
    return t


def _dir(v):
    """Carpeta (se crea si no existe)."""
    path = os.path.abspath(os.path.expanduser(_text(v)))
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        raise ValueError(f"no se pudo crear la carpeta: {e.strerror or e}") from None
    return path


def _audio_dev(v):
    t = _text(v)
    return "" if t.lower() in ("default", "predeterminado") else t


def _engine():
    from . import engine           # import tardío: solo se carga si hay variables que validar
    return engine


def _langs():
    from .i18n import AVAILABLE_LANGS
    return ["auto", *AVAILABLE_LANGS]


# (variable, clave de configuración, validador, descripción para --help y la documentación)
SPEC = [
    # ── General ──
    ("SNAPWAY_LANG",           "lang",             _choice(_langs),
     "idioma: auto, es, en, ca, pt, de, ja, ko, tr, pl"),
    ("SNAPWAY_NOTIFY",         "notify",           _bool,   "notificaciones del sistema (1/0)"),
    ("SNAPWAY_SINGLE_INSTANCE", "single_instance", _bool,  "una sola instancia (1/0)"),
    # ── Capturas ──
    ("SNAPWAY_CURSOR",         "cursor",           _bool,   "incluir el cursor (1/0)"),
    ("SNAPWAY_SS_FORMAT",      "ss_fmt",           _choice(lambda: _engine().SS_FMTS),
     "formato de imagen: png, jpg, webp, avif, bmp"),
    ("SNAPWAY_SS_DIR",         "ss_save_dir",      _dir,    "carpeta donde se guardan las capturas"),
    # ── Grabación ──
    ("SNAPWAY_REC_KIND",       "rec_kind",
     _choice(["video", "audio"], {"vídeo": "video", "solo audio": "audio", "audio-only": "audio"}),
     "tipo de grabación: video o audio (solo audio)"),
    ("SNAPWAY_REC_FORMAT",     "rec_fmt",          _choice(lambda: _engine().REC_FMTS),
     "contenedor: mp4, mkv, webm, ogv"),
    ("SNAPWAY_REC_CODEC",      "rec_codec",        _choice(lambda: _engine().CODECS, {"av1": "av1 (libaom)"}),
     "codec: libx264, libx265, libvpx-vp9, libvpx, libtheora, av1, copy"),
    ("SNAPWAY_REC_QUALITY",    "rec_quality",      _choice(lambda: _engine().QUALITIES),
     "resolución máxima: 720p, 1080p, 1440p, 2k, 4k, 8k"),
    ("SNAPWAY_REC_FPS",        "rec_fps",          _int(1, 120),  "fotogramas por segundo (1-120)"),
    ("SNAPWAY_REC_BACKEND",    "rec_backend",      _choice(["auto", "wf-recorder", "portal", "x11grab"]),
     "backend: auto, wf-recorder, portal, x11grab"),
    ("SNAPWAY_REC_DIR",        "rec_save_dir",     _dir,    "carpeta donde se guardan las grabaciones"),
    ("SNAPWAY_REC_MAX_MINUTES", "rec_max_duration", _int(0, 600),
     "duración máxima en minutos (0 = sin límite)"),
    ("SNAPWAY_REC_CONSTANT_FPS", "rec_no_damage",  _bool,
     "fotograma constante, sin optimización (1/0; solo wf-recorder)"),
    # ── Audio ──
    ("SNAPWAY_AUDIO",          "audio",            _bool,   "grabar audio (1/0)"),
    ("SNAPWAY_AUDIO_TYPE",     "audio_type",
     _choice(["source", "monitor"], {"mic": "source", "microphone": "source",
                                     "loopback": "monitor", "system": "monitor"}),
     "fuente: source (micrófono) o monitor (audio del sistema)"),
    ("SNAPWAY_AUDIO_DEVICE",   "audio_dev",        _audio_dev,
     "dispositivo (nombre del nodo/fuente; «default» = el del sistema)"),
    ("SNAPWAY_AUDIO_FORMAT",   "audio_fmt",        _choice(lambda: _engine().AUDIO_FMTS),
     "formato de solo audio: mp3, opus, ogg, m4a, flac, wav"),
    ("SNAPWAY_AUDIO_DIR",      "audio_save_dir",   _dir,    "carpeta donde se guardan las grabaciones de solo audio"),
    ("SNAPWAY_AUDIO_QUALITY",  "audio_quality",    _choice(["medium", "high", "very_high"]),
     "bitrate: medium (128k), high (192k), very_high (320k)"),
]

_BY_VAR = {var: (key, parse) for var, key, parse, _ in SPEC}
_BY_KEY = {key: parse for _, key, parse, _ in SPEC}


def _warn(msg):
    print(f"snapway: {msg}", file=sys.stderr)


def from_environ(environ=None):
    """Lee SNAPWAY_* → {clave de configuración: valor validado}. Lo inválido se avisa y se omite."""
    env = os.environ if environ is None else environ
    if not any(k.startswith(PREFIX) for k in env):
        return {}                                  # camino rápido: no hay nada que validar
    out = {}
    for var, (key, parse) in _BY_VAR.items():
        raw = env.get(var)
        if raw is None or not str(raw).strip():
            continue
        try:
            out[key] = parse(raw)
        except ValueError as e:
            _warn(f"{var}={raw!r} ignorada ({e})")
    return out


def coerce(data):
    """Valida un dict {clave de configuración: valor} recibido por el socket (solo claves
    conocidas; lo demás se descarta en silencio)."""
    out = {}
    if not isinstance(data, dict):
        return out
    for key, value in data.items():
        parse = _BY_KEY.get(key)
        if parse is None:
            continue
        try:
            out[key] = parse(value)
        except (ValueError, TypeError):
            pass
    return out


def help_text():
    """Tabla de variables para `snapway --help`."""
    width = max(len(v) for v, *_ in SPEC)
    lines = ["variables de entorno (valen solo para esa orden y no tocan la configuración guardada):"]
    lines += [f"  {var:<{width}}  {desc}" for var, _key, _p, desc in SPEC]
    lines += ["", "ejemplos:  SNAPWAY_REC_FPS=60 SNAPWAY_AUDIO=1 SNAPWAY_AUDIO_TYPE=monitor snapway --record",
              "           SNAPWAY_AUDIO_FORMAT=flac snapway --record-audio"]
    return "\n".join(lines)
