"""Widgets pequeños y reutilizables de la ventana principal."""
from PySide6.QtCore import Qt, QSize, Signal
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QSizePolicy, QToolButton, QVBoxLayout, QWidget,
)

from . import screenfit
from .icons import line_pixmap, themed_icon

# Un único tono neutro con transparencia: se ve como «ligeramente distinto del
# fondo» tanto en temas claros como oscuros, sin depender de la paleta concreta.
_CARD_QSS = (
    "QFrame#card { background: rgba(128,128,128,24);"
    " border: 1px solid rgba(128,128,128,38); border-radius: 8px; }"
    "QLabel#cardTitle { font-weight: 600; font-size: 11px; background: transparent; }"
)

_BADGE_QSS = (
    "QFrame#badge { background: rgba(128,128,128,36); border-radius: 9px; }"
    "QFrame#badge[hot=\"true\"] { background: rgba(224,138,0,70); }"
    "QFrame#badge QLabel { background: transparent; }"
)


def make_card(title: str = "", margins=None, spacing: int = 6):
    """Tarjeta plana (fondo ligeramente distinto, sin marco duro) con título opcional.

    Devuelve (frame, layout_vertical) para ir añadiendo filas. En pantallas pequeñas
    los márgenes se reducen (`margins` explícito manda).
    """
    if margins is None:
        margins = (10, 6, 10, 7) if screenfit.compact() else (12, 8, 12, 10)
    frame = QFrame()
    frame.setObjectName("card")
    frame.setStyleSheet(_CARD_QSS)
    lay = QVBoxLayout(frame)
    lay.setContentsMargins(*margins)
    lay.setSpacing(spacing)
    if title:
        lbl = QLabel(title.upper())
        lbl.setObjectName("cardTitle")
        # Texto de la paleta atenuado: legible en tema claro y oscuro
        c = QApplication.palette().color(QPalette.WindowText)
        lbl.setStyleSheet(f"color: rgba({c.red()},{c.green()},{c.blue()},170);")
        lay.addWidget(lbl)
    return frame, lay


def inline_icon_button(icon_name: str, tooltip: str, height: int, slot=None) -> QToolButton:
    """Botón de icono plano, de la misma altura que el selector contiguo."""
    btn = QToolButton()
    btn.setIcon(themed_icon(icon_name))
    btn.setIconSize(QSize(16, 16))
    btn.setAutoRaise(True)
    btn.setFixedSize(height, height)
    btn.setCursor(Qt.PointingHandCursor)
    btn.setToolTip(tooltip)
    if slot:
        btn.clicked.connect(lambda *_: slot())
    return btn


class Badge(QFrame):
    """Pastilla compacta «icono + valor» (CPU, tamaño del archivo, backend de audio…)."""

    def __init__(self, icon_name: str, text: str = "", min_text: str = "", parent=None):
        super().__init__(parent)
        self.setObjectName("badge")
        self.setStyleSheet(_BADGE_QSS)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 2, 9, 2)
        lay.setSpacing(5)
        self._icon = QLabel()
        self._icon.setFixedSize(14, 14)
        self._icon.setAttribute(Qt.WA_TransparentForMouseEvents)
        lay.addWidget(self._icon)
        self._text = QLabel(text)
        self._text.setStyleSheet("font-size: 11px; font-family: monospace;")
        self._text.setAttribute(Qt.WA_TransparentForMouseEvents)
        lay.addWidget(self._text)
        if min_text:   # ancho fijo: la pastilla no «baila» al cambiar los dígitos
            self._text.setMinimumWidth(self._text.fontMetrics().horizontalAdvance(min_text))
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.set_icon(icon_name)

    def set_icon(self, icon_name: str, color=None):
        self._icon.setPixmap(line_pixmap(icon_name, 14, color))

    def setText(self, text: str):
        self._text.setText(text)

    def setHot(self, hot: bool):
        if self.property("hot") == hot:
            return
        self.setProperty("hot", hot)
        self.style().unpolish(self)
        self.style().polish(self)


class StatusMessage(QWidget):
    """Mensaje de la barra de estado. Si tiene un destino (archivo guardado) es pulsable.

    Clic → abre la carpeta contenedora · Ctrl+clic → abre el archivo.
    """
    activated = Signal(bool)          # True si se pulsó con Ctrl (abrir el archivo)

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 0, 0, 0)
        lay.setSpacing(6)
        self._icon = QLabel()
        self._icon.setFixedSize(14, 14)
        self._icon.setPixmap(line_pixmap("link-external", 14))
        self._icon.setVisible(False)
        self._icon.setAttribute(Qt.WA_TransparentForMouseEvents)
        lay.addWidget(self._icon)
        self._label = QLabel(text)
        self._label.setAttribute(Qt.WA_TransparentForMouseEvents)
        # Ignorado: un texto largo se recorta en vez de ensanchar la ventana
        self._label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._label.setMinimumWidth(0)
        lay.addWidget(self._label, 1)
        self._link = False
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def set_message(self, text: str, link_tip: str = ""):
        """`link_tip` no vacío = mensaje pulsable (con pista visual y tooltip)."""
        self._link = bool(link_tip)
        self._label.setText(text)
        self._icon.setVisible(self._link)
        self.setCursor(Qt.PointingHandCursor if self._link else Qt.ArrowCursor)
        self.setToolTip(link_tip if self._link else text)
        self._set_underline(False)

    def _set_underline(self, on: bool):
        f = self._label.font()
        f.setUnderline(on and self._link)
        self._label.setFont(f)

    def enterEvent(self, e):
        self._set_underline(True)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._set_underline(False)
        super().leaveEvent(e)

    def mouseReleaseEvent(self, e):
        if self._link and e.button() == Qt.LeftButton and self.rect().contains(e.position().toPoint()):
            self.activated.emit(bool(e.modifiers() & Qt.ControlModifier))
        super().mouseReleaseEvent(e)
