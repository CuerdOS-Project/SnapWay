"""Ajuste de ventanas a la pantalla: tamaños que no desbordan y modo compacto.

Pensado para pantallas pequeñas (netbooks, 1366×768 con escala 125–150 %, VMs de
1024×600…): los tamaños «ideales» se recortan al área disponible y, si el espacio
es poco, los márgenes se reducen. Todo en píxeles lógicos de Qt.
"""
from PySide6.QtCore import QRect
from PySide6.QtGui import QGuiApplication

_MARGIN_W = 16        # holgura a los lados
_MARGIN_H = 48        # barra de título del gestor de ventanas y bordes

COMPACT_H = 640       # por debajo de esta altura útil (o de COMPACT_W de ancho) → compacto
COMPACT_W = 760


def available(widget=None) -> QRect:
    """Área útil (sin paneles) de la pantalla del widget, o de la principal."""
    screen = None
    if widget is not None:
        try:
            screen = widget.screen()
        except (AttributeError, RuntimeError):
            screen = None
    screen = screen or QGuiApplication.primaryScreen()
    return screen.availableGeometry() if screen else QRect(0, 0, 1280, 720)


def fit(width, height, widget=None):
    """(ancho, alto) deseados, recortados para caber en la pantalla."""
    a = available(widget)
    return min(width, max(260, a.width() - _MARGIN_W)), min(height, max(220, a.height() - _MARGIN_H))


def compact(widget=None) -> bool:
    """True en pantallas pequeñas: márgenes y espacios reducidos."""
    a = available(widget)
    return a.height() < COMPACT_H or a.width() < COMPACT_W
