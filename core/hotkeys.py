"""
Atajos de teclado programables.

Cada acción tiene un id estable (se guarda en config.json) y una secuencia en
formato portable de Qt ("F9", "Ctrl+Shift+S"…). Cadena vacía = sin atajo.

Estos atajos funcionan con la ventana de SnapWay activa. Para atajos *globales*
(con la app en segundo plano; también en Wayland, donde ninguna aplicación puede
capturar teclas por su cuenta) se usan los comandos de `core/ipc.py`, que se
asignan desde el propio escritorio:  snapway --capture, snapway --record, …
"""
from PySide6.QtGui import QKeySequence

PORTABLE = QKeySequence.SequenceFormat.PortableText

# id de acción → (atajo por defecto, clave de traducción, comando de línea de órdenes)
ACTIONS = {
    "capture":        ("F9",     "hk_capture",        "capture"),
    "capture_screen": ("",       "hk_capture_screen", "capture-screen"),
    "capture_area":   ("",       "hk_capture_area",   "capture-area"),
    "capture_window": ("",       "hk_capture_window", "capture-window"),
    "record":         ("F10",    "hk_record",         "record"),
    "record_audio":   ("",       "hk_record_audio",   "record-audio"),
    "pause":          ("",       "hk_pause",          "pause"),
    "mute":           ("",       "hk_mute",           "mute"),
    "quit":           ("Ctrl+Q", "hk_quit",           None),
}

DEFAULT_HOTKEYS = {a: v[0] for a, v in ACTIONS.items()}

# comando de línea de órdenes → id de acción (solo las acciones con comando)
CLI_COMMANDS = {cmd: a for a, (_, _, cmd) in ACTIONS.items() if cmd}


def normalize(text):
    """Texto de usuario → secuencia portable normalizada ('' si no es válida)."""
    if not isinstance(text, str) or not text.strip():
        return ""
    seq = QKeySequence.fromString(text.strip(), PORTABLE)
    if seq.isEmpty() or seq.count() != 1:        # un solo acorde, sin combinaciones tipo Emacs
        return ""
    return seq.toString(PORTABLE)


def merge_with_defaults(saved):
    """Config guardada (posiblemente incompleta o corrupta) → mapa completo y válido."""
    out = dict(DEFAULT_HOTKEYS)
    if isinstance(saved, dict):
        for action in ACTIONS:
            if action in saved:
                value = saved[action]
                if value == "":                  # el usuario quitó el atajo a propósito
                    out[action] = ""
                else:
                    norm = normalize(value)
                    if norm:
                        out[action] = norm
    return out


def find_conflicts(mapping):
    """Lista de (acción_a, acción_b, secuencia) con la misma tecla asignada dos veces."""
    seen, conflicts = {}, []
    for action in ACTIONS:
        seq = normalize(mapping.get(action, ""))
        if not seq:
            continue
        if seq in seen:
            conflicts.append((seen[seq], action, seq))
        else:
            seen[seq] = action
    return conflicts


def display(seq):
    """Texto legible para tooltips / etiquetas (con el idioma del sistema)."""
    return QKeySequence.fromString(seq, PORTABLE).toString(QKeySequence.SequenceFormat.NativeText) if seq else ""
