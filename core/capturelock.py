"""Bloqueo de captura entre procesos: solo puede haber una captura de pantalla a la vez.

`snapway --capture*` puede lanzarse desde atajos del escritorio muchas veces, y cada
orden puede acabar en un proceso distinto (la ventana abierta, o un proceso suelto
con solo la vista previa cuando la app está cerrada). Un `flock` sobre un archivo de
$XDG_RUNTIME_DIR lo coordina todo: lo toma quien empieza a capturar y lo suelta al
cerrar la vista previa (o al cancelar/fallar). Si el proceso muere, el sistema lo
libera solo: nunca queda «pegado».
"""
import fcntl
import os
import tempfile

_DIR = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
LOCK_PATH = os.path.join(_DIR, f"snapway-capture-{os.getuid()}.lock")


def _open():
    return os.open(LOCK_PATH, os.O_CREAT | os.O_RDWR, 0o600)


class CaptureLock:
    """Una instancia por «dueño» (ventana o proceso de captura rápida)."""

    def __init__(self):
        self._fd = None

    @property
    def held(self):
        return self._fd is not None

    def acquire(self):
        """True si ahora la captura es nuestra. False si ya hay otra en curso
        (en este proceso o en otro)."""
        if self._fd is not None:
            return False
        try:
            fd = _open()
        except OSError:
            return True                  # sin poder crear el archivo no se bloquea nada
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._fd = fd
        return True

    def release(self):
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass


def is_busy():
    """¿Hay una captura en curso en algún proceso? (consulta sin quedarse con el bloqueo)"""
    probe = CaptureLock()
    if probe.acquire():
        probe.release()
        return False
    return True
