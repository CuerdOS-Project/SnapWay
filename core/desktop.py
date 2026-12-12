"""
SnapWay — Integración con el escritorio.

LXQt usa Qt, así que SnapWay encaja de forma natural, con una pega: el tema
de plataforma de LXQt (`lxqt-qtplugin`) es un plugin del Qt del sistema, y el
PySide6 instalado con pip lleva su propio Qt, que muchas veces no lo encuentra.
Entonces la aplicación se vería con el estilo básico y sin el tema de iconos
del escritorio. Aquí se lee `~/.config/lxqt/lxqt.conf` y se aplican a mano el
tema de iconos y el estilo de widgets que el usuario tiene en LXQt.
Si el tema de plataforma sí se cargó, no se toca nada.
"""
import configparser
import os

from . import compat

_FALLBACK_ICON_THEMES = ("hicolor", "")


def lxqt_conf_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "lxqt", "lxqt.conf")


def read_lxqt_conf(path=None):
    """Sección [General] de lxqt.conf como dict (vacío si no existe o está mal formado)."""
    cp = configparser.ConfigParser(strict=False, interpolation=None)
    cp.optionxform = str                     # respeta mayúsculas de las claves
    try:
        cp.read(path or lxqt_conf_path(), encoding="utf-8")
        return dict(cp["General"]) if cp.has_section("General") else {}
    except (configparser.Error, OSError, UnicodeDecodeError):
        return {}


def apply_lxqt_integration(app, conf=None):
    """Aplica el tema de iconos y el estilo de LXQt si Qt no los trae. Devuelve lo aplicado
    (dict con 'icons' y/o 'style'), vacío si no es LXQt o no hacía falta."""
    applied = {}
    if not compat.is_lxqt():
        return applied
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QStyleFactory

    conf = read_lxqt_conf() if conf is None else conf

    icons = (conf.get("icon_theme") or "").strip()
    if icons and QIcon.themeName() in _FALLBACK_ICON_THEMES:
        QIcon.setThemeName(icons)
        applied["icons"] = icons

    style = (conf.get("style") or "").strip()
    if style and not os.environ.get("QT_STYLE_OVERRIDE"):
        current = app.style().objectName().lower()
        match = next((k for k in QStyleFactory.keys() if k.lower() == style.lower()), None)
        # Si Qt ya aplicó el estilo de LXQt, o el pedido no existe en este Qt, no se cambia
        if match and current != match.lower() and current in ("fusion", "windows"):
            app.setStyle(match)
            applied["style"] = match
    return applied
