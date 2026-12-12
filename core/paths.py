"""Rutas de recursos: los recursos viven en la raíz del proyecto."""
import os

ROOT        = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ICON_PATH   = os.path.join(ROOT, "snapway.svg")     # único icono de la aplicación
LOCALES_DIR = os.path.join(ROOT, "locales")
HELPERS_DIR = os.path.join(ROOT, "helpers")


def helper(name):
    """Ruta absoluta de un script auxiliar (se lanzan como subproceso)."""
    return os.path.join(HELPERS_DIR, name)
