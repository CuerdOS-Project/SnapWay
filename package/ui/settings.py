"""
ui/settings.py
Diálogo de configuración de SnapWay.
"""

import os
import json
import subprocess
from typing import List, Tuple

from PySide6.QtCore    import Qt, QThread, Signal
from PySide6.QtGui     import QIcon
from PySide6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QFrame, QWidget, QScrollArea,
    QComboBox, QCheckBox, QListWidget, QListWidgetItem,
)

from engine import cfg_load, AUDIO_BITRATES
from translations import T, AVAILABLE_LANGS

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ICON = os.path.join(_HERE, "snapway.svg")

# Opciones de backend (código, clave de traducción)
_BACKENDS = [
    ("auto",        "backend_auto"),
    ("wf-recorder", "backend_wfr"),
    ("ffmpeg-pw",   "backend_ffpw"),
]

# Calidades de audio disponibles (código, clave de traducción) — alta calidad
_AUDIO_QUALITIES = [
    ("medium",    "aq_medium"),    # 128 kbps
    ("high",      "aq_high"),      # 192 kbps
    ("very_high", "aq_very_high"), # 320 kbps
]

# Paleta CuerdOS
_C = {
    "header_bg":    "#192511",
    "body_bg":      "#242424",
    "row_alt":      "#2a2a2a",
    "footer_bg":    "#1e1e1e",
    "accent":       "#8aab4a",
    "text":         "#d0d0d0",
    "text_dim":     "#888888",
    "text_warn":    "#e0a030",
    "btn_cls_bg":   "#2e2e2e",
    "btn_cls_fg":   "#d0d0d0",
    "btn_cls_br":   "#4a4a4a",
    "btn_cls_hov":  "#3a3a3a",
    "btn_save_bg":  "#2b3020",
    "btn_save_fg":  "#a8c96a",
    "btn_save_br":  "#5a7a30",
    "btn_save_hov": "#384028",
    "sep":          "#3a3a3a",
    "scroll_bg":    "#242424",
    "section_bg":   "#1e2418",
    "combo_bg":     "#1e1e1e",
    "combo_br":     "#3a3a3a",
    "list_bg":      "#1e1e1e",
    "list_sel":     "#2b3a1a",
    "list_sel_fg":  "#a8c96a",
    "cb_border":    "#5a7a30",
}


def is_wayland() -> bool:
    """True solo si la sesión activa es Wayland nativo."""
    if os.environ.get("XDG_SESSION_TYPE", "").lower() == "x11":
        return False
    return bool(os.environ.get("WAYLAND_DISPLAY", ""))


def get_pw_sinks() -> List[Tuple[str, str]]:
    """Lista nodos PipeWire con media.class = Audio/Sink. Retorna [(display, node_name)]."""
    try:
        r = subprocess.run(["pw-dump"], capture_output=True, text=True, timeout=5)
        if r.returncode != 0 or not r.stdout.strip():
            return []
        objects = json.loads(r.stdout)
    except Exception:
        return []

    sinks: List[Tuple[str, str]] = []
    for obj in objects:
        if obj.get("type") != "PipeWire:Interface:Node":
            continue
        props = obj.get("info", {}).get("props", {})
        if props.get("media.class") != "Audio/Sink":
            continue
        node_name = props.get("node.name", "")
        display = (
            props.get("node.description")
            or props.get("device.description")
            or props.get("node.nick")
            or node_name
        )
        if node_name:
            sinks.append((display.strip() or node_name, node_name))
    return sinks


class _SinkLoader(QThread):
    done = Signal(list)

    def run(self):
        self.done.emit(get_pw_sinks())


# ── Helpers de UI ─────────────────────────────────────────────────────

def _hsep() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.Shape.HLine)
    f.setFixedHeight(1)
    f.setStyleSheet(f"background:{_C['sep']}; border:none;")
    return f


def _btn(label: str, bg: str, fg: str, br: str, hov: str) -> QPushButton:
    b = QPushButton(label)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setStyleSheet(
        f"QPushButton {{ background:{bg}; color:{fg}; border:1px solid {br};"
        f" border-radius:5px; padding:5px 14px; font-size:11px; }}"
        f"QPushButton:hover {{ background:{hov}; }}"
    )
    return b


def _section_label(title: str) -> QWidget:
    w = QWidget()
    w.setStyleSheet(f"background:{_C['section_bg']}; border-radius:5px;")
    lay = QHBoxLayout(w)
    lay.setContentsMargins(12, 7, 12, 7)
    lbl = QLabel(title.upper())
    lbl.setStyleSheet(
        f"color:{_C['accent']}; font-size:10px; font-weight:bold;"
        " letter-spacing:1px; background:transparent;"
    )
    lay.addWidget(lbl)
    lay.addStretch()
    return w


def _row(label: str, widget: QWidget, alt: bool = False,
         note: str = "") -> QWidget:
    w = QWidget()
    w.setStyleSheet(
        f"background:{_C['row_alt']}; border-radius:5px;"
        if alt else f"background:{_C['body_bg']};"
    )
    lay = QHBoxLayout(w)
    lay.setContentsMargins(14, 9, 14, 9)
    lay.setSpacing(12)
    lbl = QLabel(label)
    lbl.setStyleSheet(
        f"color:{_C['text']}; font-size:11px; min-width:180px; background:transparent;"
    )
    lay.addWidget(lbl)
    lay.addWidget(widget, 1)
    if note:
        n = QLabel(note)
        n.setStyleSheet(
            f"color:{_C['text_dim']}; font-size:10px; font-style:italic; background:transparent;"
        )
        lay.addWidget(n)
    return w


def _combo_ss() -> str:
    return (
        f"QComboBox {{ background:{_C['combo_bg']}; color:{_C['text']};"
        f" border:1px solid {_C['combo_br']}; border-radius:4px;"
        f" padding:4px 10px; font-size:11px; }}"
        f"QComboBox::drop-down {{ border:none; }}"
        f"QComboBox QAbstractItemView {{ background:{_C['combo_bg']};"
        f" color:{_C['text']}; selection-background-color:{_C['list_sel']}; }}"
    )


def _check_ss() -> str:
    return (
        f"QCheckBox {{ color:{_C['text']}; font-size:11px; background:transparent; }}"
        f"QCheckBox::indicator {{ width:14px; height:14px;"
        f" border:1px solid {_C['cb_border']}; border-radius:3px;"
        f" background:{_C['combo_bg']}; }}"
        f"QCheckBox::indicator:checked {{ background:{_C['accent']}; }}"
    )


# ── SettingsDialog ────────────────────────────────────────────────────

class SettingsDialog(QDialog):
    """
    Diálogo de configuración.
    Si exec() retorna Accepted → self.result_cfg contiene el dict actualizado.
    """

    def __init__(self, parent=None, cfg: dict | None = None):
        super().__init__(parent)
        self._cfg = cfg or cfg_load()
        self.result_cfg: dict = dict(self._cfg)

        self.setWindowTitle(T.t("settings_title"))
        if os.path.isfile(_ICON):
            self.setWindowIcon(QIcon(_ICON))
        self.setMinimumWidth(480)
        self.setMinimumHeight(420)
        self.resize(500, 480)
        self.setModal(True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        outer.addWidget(self._build_header())
        outer.addWidget(_hsep())
        outer.addWidget(self._build_scroll(), 1)
        outer.addWidget(_hsep())
        outer.addWidget(self._build_footer())

        # Carga de sinks PipeWire en background
        self._loader = _SinkLoader()
        self._loader.done.connect(self._on_sinks_loaded)
        self._loader.start()

    # ── Header ────────────────────────────────────────────────

    def _build_header(self) -> QWidget:
        header = QWidget()
        header.setStyleSheet(f"background:{_C['header_bg']};")
        lay = QVBoxLayout(header)
        lay.setContentsMargins(0, 22, 0, 18)
        lay.setAlignment(Qt.AlignmentFlag.AlignHCenter)

        lbl = QLabel(T.t("settings_title"))
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet(
            "font-size:16px; font-weight:bold; color:#ffffff; background:transparent;"
        )
        lay.addWidget(lbl)
        return header

    # ── Body (scroll) ──────────────────────────────────────────

    def _build_scroll(self) -> QScrollArea:
        body = QWidget()
        body.setStyleSheet(f"background:{_C['body_bg']};")
        bl = QVBoxLayout(body)
        bl.setContentsMargins(24, 18, 24, 22)
        bl.setSpacing(4)

        # ── General ───────────────────────────────────────────
        bl.addWidget(_section_label(T.t("sec_general")))
        bl.addSpacing(3)

        self._lang_combo = QComboBox()
        self._lang_combo.setStyleSheet(_combo_ss())
        self._lang_combo.addItem(T.t("lang_auto"), "auto")
        for code, name in AVAILABLE_LANGS.items():
            self._lang_combo.addItem(name, code)
        self._lang_combo.setCurrentIndex(
            max(self._lang_combo.findData(self._cfg.get("lang", "auto")), 0)
        )
        bl.addWidget(_row(T.t("lbl_language"), self._lang_combo, alt=True))

        self._notify_cb = QCheckBox()
        self._notify_cb.setStyleSheet(_check_ss())
        self._notify_cb.setChecked(self._cfg.get("notify", True))
        bl.addWidget(_row(T.t("lbl_notifications"), self._notify_cb, alt=False))

        self._cursor_cb = QCheckBox()
        self._cursor_cb.setStyleSheet(_check_ss())
        self._cursor_cb.setChecked(self._cfg.get("cursor", False))
        bl.addWidget(_row(T.t("lbl_cursor_cap"), self._cursor_cb, alt=True))

        self._single_cb = QCheckBox()
        self._single_cb.setStyleSheet(_check_ss())
        self._single_cb.setChecked(self._cfg.get("single_instance", False))
        bl.addWidget(_row(
            T.t("lbl_single_inst"), self._single_cb, alt=False,
            note=T.t("lbl_single_note")
        ))

        bl.addSpacing(14)

        # ── Grabación ──────────────────────────────────────────
        bl.addWidget(_section_label(T.t("sec_recording")))
        bl.addSpacing(3)

        self._backend_combo = QComboBox()
        self._backend_combo.setStyleSheet(_combo_ss())
        for code, key in _BACKENDS:
            self._backend_combo.addItem(T.t(key), code)
        self._backend_combo.setCurrentIndex(
            max(self._backend_combo.findData(self._cfg.get("rec_backend", "auto")), 0)
        )
        bl.addWidget(_row(T.t("lbl_rec_backend"), self._backend_combo, alt=True))

        bl.addSpacing(14)

        # ── Dispositivos de audio — PipeWire ───────────────────
        bl.addWidget(_section_label(T.t("sec_audio_devices")))
        bl.addSpacing(3)

        if not is_wayland():
            self._build_x11_warning(bl)
        else:
            self._build_sink_section(bl)

        bl.addStretch()

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet(f"background:{_C['scroll_bg']};")
        scroll.setWidget(body)
        return scroll

    def _build_x11_warning(self, parent_layout: QVBoxLayout):
        w = QWidget()
        w.setStyleSheet(
            "background:#2a1a0a; border:1px solid #7a4010; border-radius:6px;"
        )
        lay = QVBoxLayout(w)
        lay.setContentsMargins(16, 12, 16, 12)
        lbl = QLabel(f"{T.t('x11_title')}\n\n{T.t('x11_body')}")
        lbl.setWordWrap(True)
        lbl.setStyleSheet(
            f"color:{_C['text_warn']}; font-size:11px; background:transparent;"
        )
        lay.addWidget(lbl)
        parent_layout.addWidget(w)

    def _build_sink_section(self, parent_layout: QVBoxLayout):
        info = QLabel(T.t("pw_sink_info"))
        info.setWordWrap(True)
        info.setStyleSheet(
            f"color:{_C['text_dim']}; font-size:10px; background:transparent;"
        )
        parent_layout.addWidget(info)
        parent_layout.addSpacing(6)

        self._sink_list = QListWidget()
        self._sink_list.setMinimumHeight(110)
        self._sink_list.setMaximumHeight(160)
        self._sink_list.setStyleSheet(
            f"QListWidget {{ background:{_C['list_bg']}; color:{_C['text']};"
            f" border:1px solid {_C['combo_br']}; border-radius:5px;"
            f" font-size:11px; outline:none; }}"
            f"QListWidget::item {{ padding:6px 10px; }}"
            f"QListWidget::item:selected {{"
            f" background:{_C['list_sel']}; color:{_C['list_sel_fg']}; }}"
            f"QListWidget::item:hover {{ background:#252f17; }}"
        )
        parent_layout.addWidget(self._sink_list)

        self._saved_sink = self._cfg.get("pw_sink", "")

        ctrl = QWidget()
        ctrl.setStyleSheet("background:transparent;")
        cl = QHBoxLayout(ctrl)
        cl.setContentsMargins(0, 6, 0, 0)
        cl.setSpacing(8)

        self._sink_status = QLabel(T.t("loading_devices"))
        self._sink_status.setStyleSheet(
            f"color:{_C['text_dim']}; font-size:10px; background:transparent;"
        )
        cl.addWidget(self._sink_status, 1)

        btn_ref = _btn(
            T.t("btn_refresh"),
            _C["btn_cls_bg"], _C["btn_cls_fg"],
            _C["btn_cls_br"], _C["btn_cls_hov"],
        )
        btn_ref.setFixedHeight(28)
        btn_ref.clicked.connect(self._refresh_sinks)
        cl.addWidget(btn_ref)
        parent_layout.addWidget(ctrl)

    # ── Footer ─────────────────────────────────────────────────

    def _build_footer(self) -> QWidget:
        footer = QWidget()
        footer.setFixedHeight(56)
        footer.setStyleSheet(f"background:{_C['footer_bg']};")
        lay = QHBoxLayout(footer)
        lay.setContentsMargins(24, 0, 24, 0)
        lay.setSpacing(10)
        lay.addStretch()

        btn_cancel = _btn(
            T.t("btn_cancel"),
            _C["btn_cls_bg"], _C["btn_cls_fg"],
            _C["btn_cls_br"], _C["btn_cls_hov"],
        )
        btn_cancel.clicked.connect(self.reject)
        lay.addWidget(btn_cancel)

        btn_save = _btn(
            T.t("btn_save"),
            _C["btn_save_bg"], _C["btn_save_fg"],
            _C["btn_save_br"], _C["btn_save_hov"],
        )
        btn_save.setDefault(True)
        btn_save.clicked.connect(self._on_save)
        lay.addWidget(btn_save)

        return footer

    # ── Slots ──────────────────────────────────────────────────

    def _on_sinks_loaded(self, sinks: list):
        if not is_wayland() or not hasattr(self, "_sink_list"):
            return
        self._populate_sinks(sinks)

    def _populate_sinks(self, sinks: list):
        self._sink_list.clear()
        if not sinks:
            self._sink_status.setText(T.t("no_pw_sinks"))
            item = QListWidgetItem(T.t("no_device_item"))
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            item.setForeground(Qt.GlobalColor.darkGray)
            self._sink_list.addItem(item)
            return

        for display, node_name in sinks:
            item = QListWidgetItem(display)
            item.setData(Qt.ItemDataRole.UserRole, node_name)
            self._sink_list.addItem(item)
            if node_name == self._saved_sink:
                self._sink_list.setCurrentItem(item)

        self._sink_status.setText(T.t("n_devices_found", n=len(sinks)))

    def _refresh_sinks(self):
        if hasattr(self, "_sink_status"):
            self._sink_status.setText(T.t("updating"))
        self._loader = _SinkLoader()
        self._loader.done.connect(self._on_sinks_loaded)
        self._loader.start()

    def _on_save(self):
        self.result_cfg["lang"]            = self._lang_combo.currentData()
        self.result_cfg["notify"]          = self._notify_cb.isChecked()
        self.result_cfg["cursor"]          = self._cursor_cb.isChecked()
        self.result_cfg["single_instance"] = self._single_cb.isChecked()
        self.result_cfg["rec_backend"]     = self._backend_combo.currentData()

        if is_wayland() and hasattr(self, "_sink_list"):
            sel = self._sink_list.currentItem()
            if sel and (sel.flags() & Qt.ItemFlag.ItemIsSelectable):
                self.result_cfg["pw_sink"] = sel.data(Qt.ItemDataRole.UserRole)

        self.accept()
