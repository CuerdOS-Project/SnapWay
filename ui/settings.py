"""
ui/settings.py
Diálogo de configuración de SnapWay.
"""


from PySide6.QtCore    import Qt
from PySide6.QtGui     import QFont, QFontDatabase, QIcon, QKeySequence, QPalette
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout,
    QFrame, QGroupBox, QHBoxLayout, QKeySequenceEdit, QLabel,
    QMessageBox, QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from core import codecs, compat, hotkeys
from core.config import cfg_load
from core.i18n import T, AVAILABLE_LANGS
from core.paths import ICON_PATH as _ICON
from . import screenfit

# Opciones de backend (código, clave de traducción)
_BACKENDS = [
    ("auto",        "backend_auto"),
    ("wf-recorder", "backend_wfr"),
    ("portal",      "backend_portal"),
    ("x11grab",     "backend_x11"),
]


# ── Helpers de UI (solo widgets y layouts estándar de Qt 6) ───────────

def _section(title: str):
    """Sección = QGroupBox con un QFormLayout. Devuelve (grupo, formulario)."""
    box = QGroupBox(title)
    form = QFormLayout(box)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
    form.setHorizontalSpacing(16)
    form.setVerticalSpacing(8)
    return box, form


def _note(text: str) -> QLabel:
    """Texto secundario: atenuado con el rol de paleta, sin colores propios."""
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    f = QFont(lbl.font())
    f.setPointSizeF(f.pointSizeF() * 0.9)
    lbl.setFont(f)
    return lbl


def _with_button(field: QWidget, button: QPushButton) -> QWidget:
    cell = QWidget()
    cl = QHBoxLayout(cell)
    cl.setContentsMargins(0, 0, 0, 0)
    cl.setSpacing(6)
    cl.addWidget(field, 1)
    cl.addWidget(button)
    return cell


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
        self.codecs_refreshed = False      # se volvió a detectar: la ventana debe releer los codecs

        self.setWindowTitle(T.t("settings_title"))
        self.setWindowIcon(QIcon(_ICON))
        self.setMinimumSize(*screenfit.fit(420, 300))      # recortado si la pantalla es pequeña
        self.resize(*screenfit.fit(540, 600))
        self.setModal(True)

        outer = QVBoxLayout(self)
        outer.addWidget(self._build_scroll(), 1)
        outer.addWidget(self._build_buttons())

    # ── Body (scroll) ──────────────────────────────────────────

    def _build_scroll(self) -> QScrollArea:
        body = QWidget()
        bl = QVBoxLayout(body)
        bl.setSpacing(8 if screenfit.compact() else 12)

        # ── General ───────────────────────────────────────────
        general, form = _section(T.t("sec_general"))

        self._lang_combo = QComboBox()
        self._lang_combo.addItem(T.t("lang_auto"), "auto")
        for code, name in AVAILABLE_LANGS.items():
            self._lang_combo.addItem(name, code)
        self._lang_combo.setCurrentIndex(
            max(self._lang_combo.findData(self._cfg.get("lang", "auto")), 0)
        )
        form.addRow(T.t("lbl_language"), self._lang_combo)

        self._notify_cb = QCheckBox()
        self._notify_cb.setChecked(self._cfg.get("notify", True))
        form.addRow(T.t("lbl_notifications"), self._notify_cb)

        self._cursor_cb = QCheckBox()
        self._cursor_cb.setChecked(self._cfg.get("cursor", False))
        form.addRow(T.t("lbl_cursor_cap"), self._cursor_cb)

        self._single_cb = QCheckBox()
        self._single_cb.setChecked(self._cfg.get("single_instance", False))
        form.addRow(T.t("lbl_single_inst"), self._single_cb)
        form.addRow(None, _note(T.t("lbl_single_note")))
        bl.addWidget(general)

        # ── Grabación ──────────────────────────────────────────
        recording, form = _section(T.t("sec_recording"))
        self._backend_combo = QComboBox()
        method = compat.capture_method()
        _valid_for = {"wf-recorder": "wlroots", "portal": "portal", "x11grab": "x11"}
        for code, key in _BACKENDS:
            # Solo se ofrecen los backends que funcionan en la sesión actual
            if code == "auto" or _valid_for.get(code) == method:
                self._backend_combo.addItem(T.t(key), code)
        self._backend_combo.setCurrentIndex(
            max(self._backend_combo.findData(self._cfg.get("rec_backend", "auto")), 0)
        )
        form.addRow(T.t("lbl_rec_backend"), self._backend_combo)
        bl.addWidget(recording)

        # ── Codecs y sistema ───────────────────────────────────
        self._build_codecs_section(bl)

        # ── Atajos de teclado ──────────────────────────────────
        self._build_hotkeys_section(bl)
        bl.addStretch()

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(body)
        return scroll

    def _build_codecs_section(self, bl: QVBoxLayout):
        """Qué codecs y formatos puede usar este ffmpeg, y la sesión/escritorio detectados."""
        box, form = _section(T.t("sec_codecs"))
        self._codecs_lbl = QLabel()
        self._codecs_lbl.setWordWrap(True)
        self._codecs_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._codecs_lbl.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        form.addRow(self._codecs_lbl)
        btn = QPushButton(T.t("codecs_refresh"))
        btn.clicked.connect(lambda: self._refresh_codecs(True))
        form.addRow(None, btn)
        self._refresh_codecs(False)
        bl.addWidget(box)

    def _refresh_codecs(self, force: bool):
        if force:
            codecs.report(force=True)
            self.codecs_refreshed = True
        self._codecs_lbl.setText(
            codecs.format_report(codecs.summary(), T.t, compat.system_line(T.t)))

    def _build_hotkeys_section(self, bl: QVBoxLayout):
        box, form = _section(T.t("sec_hotkeys"))
        form.addRow(_note(T.t("hk_info")))

        current = hotkeys.merge_with_defaults(self._cfg.get("hotkeys"))
        self._hk_edits: dict[str, QKeySequenceEdit] = {}
        for action in hotkeys.ACTIONS:
            edit = QKeySequenceEdit(QKeySequence.fromString(current[action], hotkeys.PORTABLE))
            if hasattr(edit, "setMaximumSequenceLength"):      # Qt ≥ 6.5: un solo acorde
                edit.setMaximumSequenceLength(1)
            edit.setToolTip(T.t("hk_none"))
            self._hk_edits[action] = edit

            clear = QPushButton(T.t("hk_clear"))
            clear.clicked.connect(edit.clear)
            form.addRow(T.t(hotkeys.ACTIONS[action][1]), _with_button(edit, clear))

        reset = QPushButton(T.t("hk_reset"))
        reset.clicked.connect(self._reset_hotkeys)
        form.addRow(None, reset)
        bl.addWidget(box)

    def _reset_hotkeys(self):
        for action, edit in self._hk_edits.items():
            edit.setKeySequence(QKeySequence.fromString(
                hotkeys.DEFAULT_HOTKEYS[action], hotkeys.PORTABLE))

    def _read_hotkeys(self) -> dict:
        return {a: e.keySequence().toString(hotkeys.PORTABLE) for a, e in self._hk_edits.items()}

    # ── Botones estándar ───────────────────────────────────────

    def _build_buttons(self) -> QDialogButtonBox:
        box = QDialogButtonBox()
        btn_save = box.addButton(T.t("btn_save"), QDialogButtonBox.ButtonRole.AcceptRole)
        btn_save.setDefault(True)
        box.addButton(T.t("btn_cancel"), QDialogButtonBox.ButtonRole.RejectRole)
        box.accepted.connect(self._on_save)
        box.rejected.connect(self.reject)
        return box

    # ── Slots ──────────────────────────────────────────────────

    def _on_save(self):
        new_hk = self._read_hotkeys()
        conflicts = hotkeys.find_conflicts(new_hk)
        if conflicts:
            a, b, seq = conflicts[0]
            QMessageBox.warning(
                self, T.t("hk_conflict_title"),
                T.t("hk_conflict", k=hotkeys.display(seq),
                    a=T.t(hotkeys.ACTIONS[a][1]), b=T.t(hotkeys.ACTIONS[b][1])))
            return

        self.result_cfg["lang"]            = self._lang_combo.currentData()
        self.result_cfg["notify"]          = self._notify_cb.isChecked()
        self.result_cfg["cursor"]          = self._cursor_cb.isChecked()
        self.result_cfg["single_instance"] = self._single_cb.isChecked()
        self.result_cfg["rec_backend"]     = self._backend_combo.currentData()
        self.result_cfg["hotkeys"]         = new_hk
        self.accept()
