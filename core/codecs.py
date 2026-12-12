"""
SnapWay — Detección de codecs.

Consulta una sola vez `ffmpeg -encoders` y `ffmpeg -muxers` (se cachea) y responde:
  · qué codecs de vídeo puede codificar de verdad este ffmpeg,
  · qué contenedores (muxers) tiene,
  · qué formatos de solo audio puede escribir,
  · qué codificadores por hardware lleva compilados (solo informativo).

Con eso la interfaz solo ofrece lo que funciona y, si lo guardado ya no existe
(otro ffmpeg, otra máquina), el motor sustituye el codec en vez de fallar a mitad
de grabación. Si ffmpeg no se puede consultar se asume que todo está disponible
(comportamiento anterior) para no bloquear la aplicación.
"""
import re
import shutil
import subprocess
import threading

# Nombre en la interfaz → codificador real de ffmpeg
VIDEO_CODEC_REAL = {
    "libx264":      "libx264",
    "libx265":      "libx265",
    "libvpx-vp9":   "libvpx-vp9",
    "libvpx":       "libvpx",
    "libtheora":    "libtheora",
    "av1 (libaom)": "libaom-av1",
    "copy":         "copy",
}

# Contenedor de vídeo → muxer de ffmpeg
VIDEO_MUXER = {"mp4": "mp4", "mkv": "matroska", "webm": "webm", "ogv": "ogg"}

# Formatos de solo audio, por orden de preferencia: ext → (codificador, muxer, con pérdida)
AUDIO_FORMATS = {
    "mp3":  ("libmp3lame", "mp3",  True),
    "opus": ("libopus",    "ogg",  True),
    "ogg":  ("libvorbis",  "ogg",  True),
    "m4a":  ("aac",        "ipod", True),
    "flac": ("flac",       "flac", False),
    "wav":  ("pcm_s16le",  "wav",  False),
}
AUDIO_ORDER = list(AUDIO_FORMATS)

_HW_ENCODERS = (
    "h264_vaapi", "hevc_vaapi", "vp9_vaapi", "av1_vaapi",
    "h264_nvenc", "hevc_nvenc", "av1_nvenc",
    "h264_qsv", "hevc_qsv", "av1_qsv",
    "h264_amf", "hevc_amf", "av1_amf",
)

_ENC_RE = re.compile(r"^\s*[VAS][A-Z.]{5}\s+(\S+)")
_MUX_RE = re.compile(r"^\s*D?E\s+(\S+)")

_lock = threading.Lock()
_report = None


def _run(args):
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=6)
        return r.stdout if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _parse_encoders(text):
    """Nombres de codificador de la salida de `ffmpeg -encoders` (solo la primera
    columna: buscar en toda la línea daría falsos positivos, p. ej. «libvpx» dentro de «libvpx-vp9»)."""
    names = set()
    for line in text.splitlines():
        m = _ENC_RE.match(line)
        if m and m.group(1) != "=":
            names.add(m.group(1))
    return names


def _parse_muxers(text):
    names = set()
    for line in text.splitlines():
        m = _MUX_RE.match(line)
        if m and m.group(1) != "=":
            names.update(m.group(1).split(","))
    return names


def report(force=False):
    """{'known': bool, 'version': str, 'encoders': set, 'muxers': set}. Cacheado."""
    global _report
    with _lock:
        if _report is not None and not force:
            return _report
        rep = {"known": False, "version": "", "encoders": set(), "muxers": set()}
        if shutil.which("ffmpeg"):
            enc = _parse_encoders(_run(["ffmpeg", "-hide_banner", "-encoders"]))
            mux = _parse_muxers(_run(["ffmpeg", "-hide_banner", "-muxers"]))
            if enc:
                m = re.search(r"version\s+(\S+)", _run(["ffmpeg", "-version"]))
                rep = {"known": True, "version": m.group(1) if m else "",
                       "encoders": enc, "muxers": mux}
        _report = rep
        return rep


def video_codecs(names):
    """Subconjunto de `names` (nombres de la interfaz) que ffmpeg puede codificar."""
    rep = report()
    if not rep["known"]:
        return set(names)
    return {n for n in names
            if n == "copy" or VIDEO_CODEC_REAL.get(n, n) in rep["encoders"]}


def container_available(fmt):
    rep = report()
    if not rep["known"] or not rep["muxers"]:
        return True
    return VIDEO_MUXER.get(fmt, fmt) in rep["muxers"]


def containers(fmts):
    return [f for f in fmts if container_available(f)]


def audio_format_available(fmt):
    spec = AUDIO_FORMATS.get(fmt)
    if not spec:
        return False
    rep = report()
    if not rep["known"]:
        return True
    ok_mux = not rep["muxers"] or spec[1] in rep["muxers"]
    return spec[0] in rep["encoders"] and ok_mux


def audio_formats():
    """Formatos de solo audio que este ffmpeg puede escribir (orden de preferencia)."""
    return [f for f in AUDIO_ORDER if audio_format_available(f)]


def resolve_audio_format(fmt):
    """(formato usable, cambiado). Si el pedido no existe, el primero disponible (wav siempre sirve)."""
    if audio_format_available(fmt):
        return fmt, False
    avail = audio_formats()
    return (avail[0] if avail else "wav"), True


def resolve_video_codec(codec, fmt, codec_containers):
    """(codec usable, cambiado). Si `codec` no está en este ffmpeg, el primero disponible y
    compatible con `fmt`. Devuelve (None, True) si no hay ninguno."""
    if codec in video_codecs([codec]):
        return codec, False
    for c in codec_containers:
        if c == "copy":
            continue
        allowed = codec_containers.get(c)
        if (not allowed or fmt in allowed) and c in video_codecs([c]):
            return c, True
    return None, True


def audio_muxer(fmt):
    return AUDIO_FORMATS[fmt][1]


def audio_encode_args(fmt, bitrate):
    """Argumentos de salida de ffmpeg para un formato de solo audio."""
    enc, mux, lossy = AUDIO_FORMATS[fmt]
    args = ["-c:a", enc]
    if lossy:
        args += ["-b:a", bitrate]
    if fmt == "wav":
        args += ["-ar", "48000"]
    if fmt == "m4a":
        args += ["-movflags", "+faststart"]
    return args + ["-f", mux]


def summary(video_names=None, containers_list=None):
    """Datos del informe de codecs (para la ventana y para `snapway --codecs`)."""
    from . import engine           # import tardío: engine importa este módulo
    rep = report()
    vnames = video_names or engine.CODECS
    return {
        "known": rep["known"],
        "version": rep["version"],
        "video": [(n, VIDEO_CODEC_REAL.get(n, n), n in video_codecs([n])) for n in vnames],
        "containers": [(f, container_available(f)) for f in (containers_list or engine.REC_FMTS)],
        "audio": [(f, AUDIO_FORMATS[f][0], audio_format_available(f)) for f in AUDIO_ORDER],
        "hw": sorted(h for h in _HW_ENCODERS if h in rep["encoders"]),
    }


def format_report(info, t, system_line=""):
    """Informe legible; `t` es el traductor (T.t)."""
    if not info["known"]:
        return t("codecs_no_ffmpeg")
    mark = lambda ok: "✓" if ok else "✗"
    lines = []
    if system_line:
        lines.append(system_line)
    lines.append(t("rep_ffmpeg", v=info["version"] or "?"))
    lines += ["", t("rep_video") + ":"]
    lines += [f"  {mark(ok)} {name}" + (f"  ({real})" if real != name and real != "copy" else "")
              for name, real, ok in info["video"]]
    lines += ["", t("rep_containers") + ": "
              + ", ".join(f"{mark(ok)} {f}" for f, ok in info["containers"])]
    lines += ["", t("rep_audio") + ":"]
    lines += [f"  {mark(ok)} {f}  ({enc})" for f, enc, ok in info["audio"]]
    lines += ["", t("rep_hw") + ": " + (", ".join(info["hw"]) or t("rep_none"))]
    return "\n".join(lines)
