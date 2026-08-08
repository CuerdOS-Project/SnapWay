"""
ui — Diálogos de SnapWay
"""
from .about    import AboutDialog, HotkeysDialog
from .settings import SettingsDialog, is_wayland

__all__ = ["AboutDialog", "HotkeysDialog", "SettingsDialog", "is_wayland"]
