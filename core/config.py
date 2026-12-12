"""Configuración persistente de SnapWay (~/.config/snapway/config.json)."""
import json
import os
import tempfile

from . import hotkeys


CFG_DIR  = os.path.expanduser("~/.config/snapway")
CFG_FILE = os.path.join(CFG_DIR, "config.json")

DEFAULTS = {
    "lang":             "auto",
    "ss_fmt":           "png",
    "rec_kind":         "video",    # 'video' (con audio opcional) o 'audio' (solo audio)
    "rec_fmt":          "mp4",
    "rec_codec":        "libx264",
    "rec_fps":          30,
    "rec_quality":      "1080p",
    "cursor":           False,
    "notify":           True,
    "audio":            False,
    "audio_type":       "source",   # 'source' (micrófono) o 'monitor' (loopback)
    "audio_dev":        "",
    "audio_quality":    "medium",   # 'medium' (128k), 'high' (192k), 'very_high' (320k)
    "audio_fmt":        "mp3",      # formato de la grabación de solo audio
    "audio_save_dir":   "",         # destino de las grabaciones de solo audio ('' = Música)
    "rec_backend":      "auto",     # 'auto', 'wf-recorder', 'portal', 'x11grab'
    "single_instance":  False,
    "rec_save_dir":     "",         # carpeta de destino personalizada ('' = Vídeos)
    "rec_max_duration": 0,          # límite en minutos (0 = sin límite)
    "rec_no_damage":    False,      # tasa de fotogramas constante (wf-recorder -D)
    "hotkeys":          dict(hotkeys.DEFAULT_HOTKEYS),
}


def cfg_load():
    cfg = dict(DEFAULTS)
    try:
        with open(CFG_FILE, encoding="utf-8") as f:
            saved = json.load(f)
    except (OSError, ValueError):
        saved = {}
    if isinstance(saved, dict):
        for k in DEFAULTS:
            if k in saved:
                cfg[k] = saved[k]
    cfg["hotkeys"] = hotkeys.merge_with_defaults(cfg.get("hotkeys"))
    if cfg.get("rec_backend") == "ffmpeg-pw":      # valor antiguo → automático
        cfg["rec_backend"] = "auto"
    return cfg


def cfg_save(cfg):
    """Guarda solo las claves conocidas; escritura atómica para no corromper el archivo."""
    data = {k: cfg[k] for k in DEFAULTS if k in cfg}
    tmp = None
    try:
        os.makedirs(CFG_DIR, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=CFG_DIR, prefix=".config-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, CFG_FILE)
    except OSError:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
