"""Iconos de SnapWay.

Todos los iconos de la interfaz comparten un mismo estilo lineal (contorno de
1.75 px, extremos redondeados, sin rellenos) para que la barra de herramientas,
las pestañas y los botones se vean coherentes sea cual sea el tema del sistema.
Los SVG van embebidos y se tiñen con los colores de la paleta activa, de modo
que funcionan igual en tema claro y oscuro.

Si se pide un nombre que no está en el conjunto propio, se recurre al tema de
iconos del sistema y, en último caso, a los iconos estándar de Qt.
"""
from PySide6.QtCore import Qt, QByteArray
from PySide6.QtGui import QColor, QIcon, QPainter, QPalette, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QApplication, QStyle

_STROKE = 1.75

# Nombre (estilo freedesktop) → contenido SVG en cuadrícula de 24×24
_SVG = {
    "camera-photo": (
        '<path d="M14.5 4h-5L7 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-3l-2.5-3z"/>'
        '<circle cx="12" cy="13" r="3"/>'),
    "media-record": (
        '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3"/>'),
    "media-playback-stop": '<rect x="5" y="5" width="14" height="14" rx="2.5"/>',
    "media-playback-pause": (
        '<rect x="6" y="4.5" width="4" height="15" rx="1.2"/>'
        '<rect x="14" y="4.5" width="4" height="15" rx="1.2"/>'),
    "media-playback-start": '<path d="M7 4.5v15a.8.8 0 0 0 1.2.7l12-7.5a.8.8 0 0 0 0-1.4l-12-7.5A.8.8 0 0 0 7 4.5z"/>',
    "audio-input-microphone": (
        '<path d="M12 2.5a3 3 0 0 0-3 3V12a3 3 0 0 0 6 0V5.5a3 3 0 0 0-3-3z"/>'
        '<path d="M19 10.5V12a7 7 0 0 1-14 0v-1.5"/><path d="M12 19v3"/>'),
    "microphone-sensitivity-muted": (
        '<path d="M3 3l18 18"/><path d="M15 9.3V5.5a3 3 0 0 0-5.7-1.3"/>'
        '<path d="M9 9v3a3 3 0 0 0 5.1 2.1"/><path d="M19 10.5V12a7 7 0 0 1-.9 3.4"/>'
        '<path d="M5 10.5V12a7 7 0 0 0 11.7 5.2"/><path d="M12 19v3"/>'),
    "edit-delete": (
        '<path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/>'
        '<path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>'
        '<path d="M10 11v6"/><path d="M14 11v6"/>'),
    "folder-open": (
        '<path d="m6 14 1.5-2.9A2 2 0 0 1 9.3 10H20a2 2 0 0 1 1.9 2.6l-1.5 5.9a2 2 0 0 1-1.9 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.7.9l.8 1.2a2 2 0 0 0 1.7.9H18a2 2 0 0 1 2 2v2"/>'),
    "document-open": (
        '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.7-.9l-.8-1.2A2 2 0 0 0 7.9 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2z"/>'),
    "preferences-system": (
        '<path d="M20 7h-9"/><path d="M14 17H5"/>'
        '<circle cx="17" cy="17" r="3"/><circle cx="7" cy="7" r="3"/>'),
    "help-about": (
        '<circle cx="12" cy="12" r="9.5"/><path d="M12 16.5V12"/><path d="M12 8h.01"/>'),
    "view-refresh": (
        '<path d="M21 12a9 9 0 1 1-9-9c2.5 0 4.9 1 6.7 2.7L21 8"/><path d="M21 3v5h-5"/>'),
    "audio-card": (
        '<path d="M2 10v3"/><path d="M6 6v11"/><path d="M10 3v18"/>'
        '<path d="M14 8v7"/><path d="M18 5v13"/><path d="M22 10v3"/>'),
    "dialog-warning": (
        '<path d="m21.7 18-8-14a2 2 0 0 0-3.5 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.7-3z"/>'
        '<path d="M12 9v4"/><path d="M12 17h.01"/>'),
    "cpu": (
        '<rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6" rx=".5"/>'
        '<path d="M9 2v2M15 2v2M9 20v2M15 20v2M2 9h2M2 15h2M20 9h2M20 15h2"/>'),
    "drive": (
        '<path d="M22 12H2"/>'
        '<path d="M5.5 5.1 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.5-6.9A2 2 0 0 0 16.8 4H7.2a2 2 0 0 0-1.7 1.1z"/>'
        '<path d="M6 16h.01"/><path d="M10 16h.01"/>'),
    "link-external": (
        '<path d="M15 3h6v6"/><path d="M10 14 21 3"/>'
        '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>'),
    "document-save": (
        '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/>'
        '<path d="M17 21v-8H7v8"/><path d="M7 3v5h8"/>'),
    "edit-copy": (
        '<rect x="8" y="8" width="14" height="14" rx="2"/>'
        '<path d="M4 16a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2"/>'),
}
_SVG["document-save-as"] = (
    '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7z"/>'
    '<path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M12 18v-6"/><path d="m9 15 3 3 3-3"/>')
DANGER_COLOR = "#d9363e"

_SIZES = (16, 24, 32, 48)
_cache: dict = {}


def _render(name: str, color: QColor, size: int) -> QPixmap:
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
           f'stroke="{color.name()}" stroke-opacity="{color.alphaF():.3f}" '
           f'stroke-width="{_STROKE}" stroke-linecap="round" stroke-linejoin="round">'
           f'{_SVG[name]}</svg>')
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.Antialiasing)
    renderer.render(painter)
    painter.end()
    return pm


def line_icon(name: str, color=None) -> QIcon:
    """Icono lineal propio teñido con `color` (por defecto, el texto de la paleta)."""
    pal = QApplication.palette()
    base = QColor(color) if color else pal.color(QPalette.Active, QPalette.WindowText)
    disabled = QColor(base)
    disabled.setAlphaF(0.35)
    key = (name, base.name(), pal.color(QPalette.Active, QPalette.WindowText).name())
    if key not in _cache:
        icon = QIcon()
        for s in _SIZES:
            icon.addPixmap(_render(name, base, s), QIcon.Normal, QIcon.Off)
            icon.addPixmap(_render(name, disabled, s), QIcon.Disabled, QIcon.Off)
        _cache[key] = icon
    return _cache[key]


def line_pixmap(name: str, size: int = 16, color=None) -> QPixmap:
    """Versión en pixmap (para QLabel), nítida también en pantallas HiDPI."""
    base = QColor(color) if color else QApplication.palette().color(QPalette.Active, QPalette.WindowText)
    dpr = QApplication.primaryScreen().devicePixelRatio() if QApplication.primaryScreen() else 1.0
    pm = _render(name, base, int(size * max(dpr, 1.0)))
    pm.setDevicePixelRatio(max(dpr, 1.0))
    return pm


def themed_icon(name, fallback_text="", color=None):
    # 1) Iconos propios: estilo unificado en toda la aplicación
    if name in _SVG:
        return line_icon(name, color)

    # 2) Tema de iconos del sistema
    icon = QIcon.fromTheme(name)
    if icon.isNull():
        if fallback_text:
            return fallback_text
        # 3) Iconos estándar de Qt
        std_icons = {
            "video-display":            QStyle.SP_DesktopIcon,
            "select-rectangular":       QStyle.SP_FileDialogContentsView,
        }
        if name in std_icons:
            return QApplication.style().standardIcon(std_icons[name])
    return icon
