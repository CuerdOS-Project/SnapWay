"""Estado de la última captura hecha desde la línea de órdenes.

`snapway --capture-*` con la app cerrada solo enseña la vista previa, en un
proceso aparte. Ese proceso anota aquí qué pasa con la captura (pendiente,
guardada, copiada o descartada) para que la ventana principal, que se abre en
otro proceso, pueda decirlo al entrar: «Guardado: …», «Captura pendiente…», etc.

Archivo pequeño en $XDG_RUNTIME_DIR (solo tu usuario), escritura atómica.
"""
import json
import os
import tempfile
import time

PENDING, SAVED, COPIED, DISCARDED = "pending", "saved", "copied", "discarded"

MAX_AGE = 600          # segundos: pasado ese tiempo el estado deja de ser relevante

_DIR = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
STATE_PATH = os.path.join(_DIR, f"snapway-last-{os.getuid()}.json")


def write(status, path=None, name=None):
    """Anota el estado de la captura. Nunca lanza: es solo informativo."""
    data = {"status": status, "path": path, "name": name,
            "pid": os.getpid(), "ts": time.time()}
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=_DIR, prefix=".snapway-last-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, STATE_PATH)
    except OSError:
        if tmp and os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True            # existe pero no es nuestro: se da por vivo
    return True


def read():
    """Devuelve el estado reciente o None. Un «pendiente» cuyo proceso ya no
    existe (cierre brusco) se considera descartado."""
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("status") not in (PENDING, SAVED, COPIED, DISCARDED):
        return None
    if time.time() - float(data.get("ts", 0)) > MAX_AGE:
        return None
    if data["status"] == PENDING and not _alive(int(data.get("pid", 0))):
        data["status"] = DISCARDED
    return data
