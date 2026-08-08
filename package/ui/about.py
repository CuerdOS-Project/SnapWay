import os

from PySide6.QtCore    import Qt, QUrl
from PySide6.QtGui     import QPixmap, QIcon, QDesktopServices
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QFrame, QWidget, QScrollArea,
)

from engine import VERSION, WEBSITE, COPYRIGHT, LICENSE

from .about_theme import build_about_colors

# ── Identidad de la aplicación ────────────────────────────────────────
APP_NAME     = "SnapWay"
APP_SUBTITLE = "© 2026 CuerdOS Project"
APP_DESC     = "Herramienta de captura y grabación de pantalla para Wayland."
APP_WEBSITE  = WEBSITE

INFO_ROWS = [
    ("Versión",  VERSION),
    ("Licencia", LICENSE),
    ("Autores",  "CuerdOS Dev. Team"),
]

HOTKEYS_CONTENT = (
    "<b>Captura</b><br>"
    "F9 &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;→&nbsp; Capturar pantalla<br>"
    "<br>"
    "<b>Grabación</b><br>"
    "F10 &nbsp;&nbsp;&nbsp;&nbsp;&nbsp;→&nbsp; Iniciar / Detener grabación<br>"
    "<br>"
    "<b>General</b><br>"
    "Ctrl+Q &nbsp;→&nbsp; Salir de la aplicación"
)

# Ruta al SVG (sube un nivel desde ui/ hasta la raíz del proyecto)
_HERE     = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ICON_PATH = os.path.join(_HERE, "snapway.svg")

# ── Paleta ────────────────────────────────────────────────────────────
# Antes era un dict fijo (verde oliva oscuro, CuerdOS). Ahora se calcula
# en __init__ de cada diálogo mediante build_about_colors(), a partir del
# QPalette activo de la app — así sigue el modo claro/oscuro del sistema.
# Ver ui/about_theme.py. Las claves btn_web_*/btn_cls_* de antes pasan a
# llamarse btn_accent_*/btn_neutral_* en la paleta adaptable; body_bg/
# footer_bg/scroll_bg no existen ahí y usan 'palette(base)' como fallback.


# ── Helpers ───────────────────────────────────────────────────────────

def _hsep(colors: dict) -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.Shape.HLine)
    line.setFixedHeight(1)
    line.setStyleSheet(f"background:{colors['sep']}; border:none;")
    return line


def _btn(label: str, bg: str, fg: str, border: str, hover: str) -> QPushButton:
    b = QPushButton(label)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setStyleSheet(
        f"QPushButton {{ background:{bg}; color:{fg}; border:1px solid {border};"
        f" border-radius:5px; padding:5px 14px; font-size:11px; }}"
        f"QPushButton:hover {{ background:{hover}; }}"
    )
    return b


def _app_icon() -> QIcon:
    if os.path.isfile(ICON_PATH):
        return QIcon(ICON_PATH)
    return QIcon.fromTheme("camera-photo")


# ══════════════════════════════════════════════════════════════════════
# AboutDialog
# ══════════════════════════════════════════════════════════════════════

class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Acerca de {APP_NAME}")
        self.setWindowIcon(_app_icon())
        self.setFixedWidth(460)
        self.setModal(True)

        # Calculada aquí (no cacheada a nivel de módulo) para que se
        # recalcule cada vez que se abre el diálogo y refleje el tema activo.
        _C = build_about_colors()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_header(_C))
        outer.addWidget(_hsep(_C))
        outer.addWidget(self._build_body(_C))
        outer.addWidget(_hsep(_C))
        outer.addWidget(self._build_footer(_C))

    # ── Header ────────────────────────────────────────────────────────

    def _build_header(self, _C: dict) -> QWidget:
        header = QWidget()
        header.setStyleSheet(f"background:{_C['header_bg']};")
        lay = QVBoxLayout(header)
        lay.setContentsMargins(0, 24, 0, 20)
        lay.setSpacing(0)
        lay.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        # Ícono
        if os.path.isfile(ICON_PATH):
            pm = QPixmap(ICON_PATH).scaled(
                80, 80,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            lbl_icon = QLabel()
            lbl_icon.setPixmap(pm)
            lbl_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(lbl_icon)
            lay.addSpacing(8)

        # Nombre
        lbl_name = QLabel(APP_NAME)
        lbl_name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_name.setStyleSheet(
            f"font-size:20px; font-weight:bold; color:{_C['header_fg']};"
            " background:transparent;"
        )
        lay.addWidget(lbl_name)

        # Copyright / subtítulo
        lbl_sub = QLabel(APP_SUBTITLE)
        lbl_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl_sub.setStyleSheet(
            f"font-size:11px; color:{_C['header_sub']};"
            " background:transparent; margin-top:2px;"
        )
        lay.addWidget(lbl_sub)

        return header

    # ── Body ──────────────────────────────────────────────────────────

    def _build_body(self, _C: dict) -> QWidget:
        body_bg = _C.get("body_bg", "palette(base)")
        body = QWidget()
        body.setStyleSheet(f"background:{body_bg};")
        lay = QVBoxLayout(body)
        lay.setContentsMargins(28, 16, 28, 16)
        lay.setSpacing(0)

        for i, (label, value) in enumerate(INFO_ROWS):
            row = QWidget()
            row.setStyleSheet(
                f"background:{_C['row_alt']}; border-radius:6px;"
                if i % 2 == 0 else
                f"background:{body_bg};"
            )
            rl = QHBoxLayout(row)
            rl.setContentsMargins(12, 7, 12, 7)
            rl.setSpacing(8)

            lbl_k = QLabel(label)
            lbl_k.setStyleSheet(
                f"color:{_C['accent']}; font-size:11px; font-weight:bold;"
                " min-width:70px; background:transparent;"
            )
            lbl_v = QLabel(value)
            lbl_v.setStyleSheet(
                f"color:{_C['text']}; font-size:11px; background:transparent;"
            )
            lbl_v.setWordWrap(True)

            rl.addWidget(lbl_k)
            rl.addWidget(lbl_v, 1)
            lay.addWidget(row)

        if APP_DESC:
            lay.addSpacing(12)
            lbl_desc = QLabel(APP_DESC)
            lbl_desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl_desc.setStyleSheet(
                f"color:{_C['text_dim']}; font-size:10px;"
                " font-style:italic; background:transparent;"
            )
            lay.addWidget(lbl_desc)

        return body

    # ── Footer ────────────────────────────────────────────────────────

    def _build_footer(self, _C: dict) -> QWidget:
        footer_bg = _C.get("footer_bg", "palette(base)")
        footer = QWidget()
        footer.setFixedHeight(52)
        footer.setStyleSheet(f"background:{footer_bg};")
        lay = QHBoxLayout(footer)
        lay.setContentsMargins(24, 0, 24, 0)
        lay.setSpacing(8)
        lay.addStretch()

        if APP_WEBSITE:
            btn_web = _btn(
                "Visitar página web",
                _C["btn_accent_bg"], _C["btn_accent_fg"],
                _C["btn_accent_br"], _C["btn_accent_hov"],
            )
            btn_web.clicked.connect(
                lambda: QDesktopServices.openUrl(QUrl(APP_WEBSITE))
            )
            lay.addWidget(btn_web)

        btn_close = _btn(
            "Cerrar",
            _C["btn_neutral_bg"], _C["btn_neutral_fg"],
            _C["btn_neutral_br"], _C["btn_neutral_hov"],
        )
        btn_close.clicked.connect(self.accept)
        lay.addWidget(btn_close)

        return footer


# ══════════════════════════════════════════════════════════════════════
# HotkeysDialog
# ══════════════════════════════════════════════════════════════════════

class HotkeysDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Atajos de teclado — {APP_NAME}")
        self.setWindowIcon(_app_icon())
        self.setFixedWidth(400)
        self.setModal(True)

        _C = build_about_colors()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_header(_C))
        outer.addWidget(_hsep(_C))
        outer.addWidget(self._build_scroll_body(_C), 1)
        outer.addWidget(_hsep(_C))
        outer.addWidget(self._build_footer(_C))

    def _build_header(self, _C: dict) -> QWidget:
        header = QWidget()
        header.setStyleSheet(f"background:{_C['header_bg']};")
        lay = QVBoxLayout(header)
        lay.setContentsMargins(0, 18, 0, 14)
        lay.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        lbl = QLabel("Atajos de teclado")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet(
            f"font-size:15px; font-weight:bold; color:{_C['header_fg']};"
            " background:transparent;"
        )
        lay.addWidget(lbl)
        return header

    def _build_scroll_body(self, _C: dict) -> QScrollArea:
        body_bg = _C.get("body_bg", "palette(base)")
        body = QWidget()
        body.setStyleSheet(f"background:{body_bg};")
        lay = QVBoxLayout(body)
        lay.setContentsMargins(28, 18, 28, 18)

        lbl = QLabel(HOTKEYS_CONTENT)
        lbl.setStyleSheet(
            f"color:{_C['text']}; font-size:11px; background:transparent;"
        )
        lbl.setWordWrap(True)
        lbl.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(lbl)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(f"background:{_C.get('scroll_bg', body_bg)};")
        scroll.setWidget(body)
        return scroll

    def _build_footer(self, _C: dict) -> QWidget:
        footer_bg = _C.get("footer_bg", "palette(base)")
        footer = QWidget()
        footer.setFixedHeight(52)
        footer.setStyleSheet(f"background:{footer_bg};")
        lay = QHBoxLayout(footer)
        lay.setContentsMargins(24, 0, 24, 0)
        lay.addStretch()
        btn = _btn(
            "Cerrar",
            _C["btn_neutral_bg"], _C["btn_neutral_fg"],
            _C["btn_neutral_br"], _C["btn_neutral_hov"],
        )
        btn.clicked.connect(self.accept)
        lay.addWidget(btn)
        return footer
