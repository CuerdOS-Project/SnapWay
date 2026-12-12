"""Portapapeles de imagen que sigue disponible después de cerrar SnapWay."""
import shutil
import subprocess

from . import compat


def copy_image(png_bytes):
    """Entrega un PNG a wl-copy (Wayland) o xclip (X11), que mantienen la selección en
    segundo plano. Devuelve False si no hay herramienta o falla; entonces hay que usar el
    portapapeles de Qt, que solo dura mientras viva el proceso."""
    if compat.session_type() == "wayland":
        cmd = ["wl-copy", "--type", "image/png"]
    else:
        cmd = ["xclip", "-selection", "clipboard", "-t", "image/png"]
    if not shutil.which(cmd[0]):
        return False
    try:
        result = subprocess.run(cmd, input=png_bytes, timeout=5,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0
