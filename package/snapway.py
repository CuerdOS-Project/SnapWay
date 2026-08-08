#!/usr/bin/env python3
"""
SnapWay — GUI nativa Qt 6
Backend: ffmpeg + PipeWire / wf-recorder
"""

import sys
import os
import shutil
import threading
import time
import tempfile
import re
from pathlib import Path

from PySide6.QtCore import (
    Qt, QTimer, QRect, QMetaObject, Q_ARG, QSize,
    Signal, Slot, QCoreApplication, QUrl
)
from PySide6.QtGui import (
    QAction, QIcon, QPixmap, QImage, QClipboard, QFont,
    QDesktopServices, QKeySequence, QColor, QPainter, QPen, QPalette
)
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGridLayout, QTabWidget, QPushButton, QLabel, QComboBox,
    QSpinBox, QRadioButton, QButtonGroup, QGroupBox, QFrame,
    QStatusBar, QMenuBar, QMenu, QFileDialog, QDialog, QDialogButtonBox,
    QMessageBox, QScrollArea, QCheckBox, QLineEdit, QListWidget,
    QListWidgetItem, QToolBar, QSizePolicy, QStyle, QProgressBar
)

from engine import (
    cfg_load, cfg_save, check_deps, get_outputs,
    get_audio_sources, get_audio_monitors, do_screenshot,
    Recorder, CancelledError, PICTURES_DIR, VIDEOS_DIR,
    SS_FMTS, REC_FMTS, CODECS, VERSION, WEBSITE, COPYRIGHT, LICENSE,
    CODEC_CONTAINERS, AUDIO_BITRATES, is_pipewire,
    QUALITIES, RESOLUTION_LABELS, _convert_screenshot,
    get_available_encoders
)
from translations import T
from ui import AboutDialog, HotkeysDialog, SettingsDialog, is_wayland

# Ruta al SVG del ícono (mismo directorio que este script)
_HERE        = os.path.dirname(os.path.abspath(__file__))
_SNAPWAY_SVG = os.path.join(_HERE, "snapway.svg")

TIMER_OPTIONS = [
    ("0 s",  0),
    ("3 s",  3),
    ("5 s",  5),
    ("10 s", 10),
    ("15 s", 15),
    ("30 s", 30),
]

BACKENDS = [
    ("auto",        "Automático"),
    ("wf-recorder", "wf-recorder (wlroots nativo)"),
    ("ffmpeg-pw",   "ffmpeg + PipeWire"),
]

# Calidades de audio disponibles (código, clave de traducción) — alta calidad
_AUDIO_QUALITIES = [
    ("medium",    "aq_medium"),    # 128 kbps
    ("high",      "aq_high"),      # 192 kbps
    ("very_high", "aq_very_high"), # 320 kbps
]

# Claves de calidad = presets de resolución (720p ... 8K)
_QUALITY_KEYS   = QUALITIES
_QUALITY_LABELS = [RESOLUTION_LABELS[k] for k in QUALITIES]


def themed_icon(name, fallback_text=""):
    icon = QIcon.fromTheme(name)
    if icon.isNull():
        if fallback_text:
            return fallback_text
        std_icons = {
            "camera-photo":             QStyle.SP_DialogApplyButton,
            "media-record":             QStyle.SP_MediaPlay,
            "audio-input-microphone":   QStyle.SP_MediaVolume,
            "audio-card":               QStyle.SP_ComputerIcon,
            "document-save":            QStyle.SP_DialogSaveButton,
            "document-save-as":         QStyle.SP_DialogSaveButton,
            "edit-copy":                QStyle.SP_FileDialogContentsView,
            "document-open":            QStyle.SP_DirOpenIcon,
            "help-about":               QStyle.SP_MessageBoxInformation,
            "preferences-system":       QStyle.SP_FileDialogDetailedView,
            "view-refresh":             QStyle.SP_BrowserReload,
            "video-display":            QStyle.SP_DesktopIcon,
            "select-rectangular":       QStyle.SP_FileDialogContentsView,
            "media-playback-pause":     QStyle.SP_MediaPause,
            "media-playback-start":     QStyle.SP_MediaPlay,
            "media-playback-stop":      QStyle.SP_MediaStop,
            "dialog-warning":           QStyle.SP_MessageBoxWarning,
        }
        if name in std_icons:
            return QApplication.style().standardIcon(std_icons[name])
    return icon


def _set_fg(widget, color):
    """Asigna color de texto a un widget sin CSS, usando QPalette."""
    pal = widget.palette()
    pal.setColor(QPalette.WindowText, QColor(color))
    widget.setPalette(pal)


# Widget: indicador REC parpadeante inline en la ventana
class RecordingMonitorWidget(QFrame):
    """
    Panel de monitorización de grabación integrado en la ventana principal.
    Muestra: indicador REC parpadeante, tiempo transcurrido, backend activo,
    botones de pausa y detener.
    """
    stop_requested   = Signal()
    pause_requested  = Signal(object)
    resume_requested = Signal()
    mute_toggled     = Signal(bool)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._paused = False
        self._muted  = False
        self._blink  = False
        self._blink_timer = QTimer(self)
        self._blink_timer.timeout.connect(self._do_blink)
        self._setup_ui()
        self.set_idle()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(4)

        #Fila superior: indicador + tiempo ──────────────
        top = QHBoxLayout()
        top.setSpacing(6)

        self._dot = QLabel("●")
        self._dot.setFixedSize(18, 18)
        self._dot.setAlignment(Qt.AlignCenter)
        dot_font = QFont()
        dot_font.setPointSize(12)
        self._dot.setFont(dot_font)
        top.addWidget(self._dot)

        self._state_lbl = QLabel("LISTO")
        state_font = QFont("monospace", 10, QFont.Bold)
        self._state_lbl.setFont(state_font)
        top.addWidget(self._state_lbl)

        self._info_lbl = QLabel("")
        info_font = QFont()
        info_font.setPointSize(8)
        self._info_lbl.setFont(info_font)
        self._info_lbl.setWordWrap(False)
        self._info_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        top.addWidget(self._info_lbl, 1)

        self._time_lbl = QLabel("00:00")
        time_font = QFont("monospace", 16, QFont.Bold)
        self._time_lbl.setFont(time_font)
        self._time_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        top.addWidget(self._time_lbl)

        layout.addLayout(top)

        #Barra de actividad (simulada) ──────────────────
        self._activity_bar = QProgressBar()
        self._activity_bar.setRange(0, 0)
        self._activity_bar.setFixedHeight(3)
        self._activity_bar.setTextVisible(False)
        layout.addWidget(self._activity_bar)

        #Botones de control ─────────────────────────────
        btn_row = QHBoxLayout()
        btn_row.setSpacing(4)

        self._pause_btn = QPushButton(themed_icon("media-playback-pause"), f" {T.t('mon_pause_btn')}")
        self._pause_btn.clicked.connect(self._on_pause)
        btn_row.addWidget(self._pause_btn)

        self._resume_btn = QPushButton(themed_icon("media-playback-start"), f" {T.t('mon_resume_btn')}")
        self._resume_btn.clicked.connect(self._on_resume)
        self._resume_btn.setVisible(False)
        btn_row.addWidget(self._resume_btn)

        self._stop_btn = QPushButton(themed_icon("media-playback-stop"), f" {T.t('mon_stop_btn')}")
        self._stop_btn.clicked.connect(self._on_stop)
        btn_row.addWidget(self._stop_btn)

        self._mute_btn = QPushButton(themed_icon("audio-input-microphone"), f" {T.t('mon_mute_btn')}")
        self._mute_btn.setCheckable(True)
        self._mute_btn.clicked.connect(self._on_mute)
        btn_row.addWidget(self._mute_btn)

        btn_row.addStretch()
        layout.addLayout(btn_row)

        self.setFrameStyle(QFrame.StyledPanel | QFrame.Sunken)

    #Control de estado ──────────────────────────────────
    def set_idle(self):
        self._blink_timer.stop()
        _set_fg(self._dot, QApplication.palette().color(QPalette.Disabled, QPalette.WindowText))
        self._state_lbl.setText("LISTO")
        self._state_lbl.setPalette(QPalette())
        self._time_lbl.setText("00:00")
        self._info_lbl.setText("")
        self._activity_bar.setRange(0, 1)
        self._activity_bar.setValue(0)
        self._pause_btn.setEnabled(False)
        self._pause_btn.setVisible(True)
        self._resume_btn.setVisible(False)
        self._stop_btn.setEnabled(False)
        self._mute_btn.setEnabled(False)
        self._mute_btn.setChecked(False)
        self._paused = False
        self._muted = False

    def set_recording(self, backend_name="", audio=False, filename=""):
        self._activity_bar.setRange(0, 0)
        self._blink = True
        self._blink_timer.start(600)
        _set_fg(self._dot, QColor("#e53935"))
        self._state_lbl.setText("REC")
        _set_fg(self._state_lbl, QColor("#e53935"))
        info_parts = []
        if backend_name:
            info_parts.append(backend_name)
        if filename:
            info_parts.append(f"→ {filename}")
        self._info_lbl.setText("  ".join(info_parts))
        self._pause_btn.setEnabled(True)
        self._pause_btn.setVisible(True)
        self._resume_btn.setVisible(False)
        self._stop_btn.setEnabled(True)
        self._mute_btn.setEnabled(audio)
        self._paused = False

    def set_paused(self):
        self._blink_timer.stop()
        _set_fg(self._dot, QColor("#f9a825"))
        self._state_lbl.setText("PAUSADO")
        _set_fg(self._state_lbl, QColor("#f9a825"))
        self._activity_bar.setRange(0, 1)
        self._activity_bar.setValue(0)
        self._pause_btn.setVisible(False)
        self._resume_btn.setVisible(True)
        self._paused = True

    def update_time(self, elapsed_sec):
        m, s = divmod(elapsed_sec, 60)
        self._time_lbl.setText(f"{m:02d}:{s:02d}")

    def _do_blink(self):
        self._blink = not self._blink
        if self._blink:
            _set_fg(self._dot, QColor("#e53935"))
        else:
            _set_fg(self._dot, Qt.transparent)

    #Slots de botones ───────────────────────────────────
    def _on_pause(self):
        self._pause_btn.setEnabled(False)
        self._stop_btn.setEnabled(False)
        self.pause_requested.emit(self._on_pause_done)

    def _on_pause_done(self):
        self.set_paused()
        self._stop_btn.setEnabled(True)

    def _on_resume(self):
        self._paused = False
        self._activity_bar.setRange(0, 0)
        self._blink = True
        self._blink_timer.start(600)
        _set_fg(self._dot, QColor("#e53935"))
        self._state_lbl.setText("REC")
        _set_fg(self._state_lbl, QColor("#e53935"))
        self._resume_btn.setVisible(False)
        self._pause_btn.setVisible(True)
        self._pause_btn.setEnabled(True)
        self._stop_btn.setEnabled(True)
        self.resume_requested.emit()

    def _on_stop(self):
        self._pause_btn.setEnabled(False)
        self._stop_btn.setEnabled(False)
        self.stop_requested.emit()

    def _on_mute(self, checked):
        self._muted = checked
        if checked:
            self._mute_btn.setIcon(themed_icon("microphone-sensitivity-muted"))
            self._mute_btn.setText(" Sin audio")
        else:
            self._mute_btn.setIcon(themed_icon("audio-input-microphone"))
            self._mute_btn.setText(f" {T.t('mon_mute_btn')}")
        self.mute_toggled.emit(checked)



# Diálogo de previsualización de captura
class PreviewDialog(QDialog):
    def __init__(self, parent, tmp_path, save_dir, auto_name):
        super().__init__(parent)
        self.setWindowTitle(T.t("prev_title"))
        self.setModal(True)
        self.setMinimumSize(600, 500)
        self._tmp_path   = tmp_path
        self._save_dir   = save_dir
        self._auto_name  = auto_name
        self._saved_path = None

        self._pixmap = QPixmap(tmp_path)
        if self._pixmap.isNull():
            QMessageBox.critical(self, "Error", "No se pudo cargar la captura.")
            self.reject()
            return
        self._setup_ui()
        self._update_info()

    def _setup_ui(self):
        layout = QVBoxLayout(self)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setAlignment(Qt.AlignCenter)
        self._img_label = QLabel()
        self._img_label.setAlignment(Qt.AlignCenter)
        scroll.setWidget(self._img_label)
        layout.addWidget(scroll, 1)

        self._info_label = QLabel()
        layout.addWidget(self._info_label)

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        layout.addWidget(sep)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        btn_discard = QPushButton(themed_icon("edit-delete"), T.t("prev_discard"))
        btn_discard.clicked.connect(self.reject)
        btn_layout.addWidget(btn_discard)
        btn_layout.addStretch()

        btn_open = QPushButton(themed_icon("document-open"), T.t("prev_open_with"))
        btn_open.clicked.connect(self._on_open_with)
        btn_layout.addWidget(btn_open)

        btn_copy = QPushButton(themed_icon("edit-copy"), T.t("prev_copy"))
        btn_copy.clicked.connect(self._on_copy)
        btn_layout.addWidget(btn_copy)

        btn_save_as = QPushButton(themed_icon("document-save-as"), T.t("prev_save_as"))
        btn_save_as.clicked.connect(self._on_save_as)
        btn_layout.addWidget(btn_save_as)

        btn_save = QPushButton(themed_icon("document-save"), T.t("prev_save"))
        btn_save.setDefault(True)
        btn_save.clicked.connect(self._on_save)
        btn_layout.addWidget(btn_save)

        layout.addLayout(btn_layout)
        self.resize(640, 560)
        self._fit_image()

    def _fit_image(self):
        if self._pixmap.isNull():
            return
        label_size = self._img_label.size()
        if label_size.width() <= 0 or label_size.height() <= 0:
            return
        scaled = self._pixmap.scaled(label_size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self._img_label.setPixmap(scaled)

    def resizeEvent(self, event):
        self._fit_image()
        super().resizeEvent(event)

    def _update_info(self):
        w, h = self._pixmap.width(), self._pixmap.height()
        self._info_label.setText(f"{w} × {h} px  ·  {os.path.basename(self._auto_name)}")

    def _on_save(self):
        dest = os.path.join(self._save_dir, self._auto_name)
        try:
            shutil.copy2(self._tmp_path, dest)
            self._saved_path = dest
            self.accept()
        except Exception as e:
            QMessageBox.critical(self, T.t("prev_err_save"), str(e))

    def _on_save_as(self):
        filters = (
            "PNG (*.png);;JPEG (*.jpg *.jpeg);;WebP (*.webp);;"
            "AVIF (*.avif);;BMP (*.bmp);;Todos (*)"
        )
        dialog = QFileDialog(self, T.t("prev_save_title"), self._save_dir)
        dialog.setAcceptMode(QFileDialog.AcceptSave)
        dialog.setNameFilter(filters)
        dialog.selectFile(self._auto_name)
        if dialog.exec():
            dest = dialog.selectedFiles()[0]
            ext = os.path.splitext(dest)[1].lower().lstrip(".")
            try:
                if ext == "avif":
                    # Qt no trae plugin AVIF por defecto: convertir vía ffmpeg
                    # a partir del archivo ya capturado.
                    converted = _convert_screenshot(self._tmp_path, "avif")
                    shutil.copy2(converted, dest)
                    os.remove(converted)
                elif ext == "bmp":
                    img = QImage(self._tmp_path)
                    if img.isNull() or not img.save(dest, "BMP"):
                        raise RuntimeError("No se pudo guardar el BMP")
                else:
                    img = QImage(self._tmp_path)
                    if img.isNull():
                        raise RuntimeError("No se pudo cargar la imagen")
                    if ext in ("jpg", "jpeg"):
                        fmt = "JPEG"
                    elif ext == "webp":
                        fmt = "WEBP"
                    else:
                        fmt = "PNG"
                        if not dest.lower().endswith(".png"):
                            dest += ".png"
                    if not img.save(dest, fmt):
                        raise RuntimeError("Error al guardar")
                self._saved_path = dest
                self.accept()
            except Exception as e:
                QMessageBox.critical(self, T.t("prev_err_save"), str(e))

    def _on_copy(self):
        QApplication.clipboard().setPixmap(self._pixmap)
        self._saved_path = None
        self.accept()

    def _on_open_with(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(self._tmp_path))

    def get_saved_path(self):
        return self._saved_path


# Ventana principal
class SnapWayQt(QMainWindow):
    def __init__(self):
        super().__init__()
        self._cfg = cfg_load()
        self._recorder = Recorder()
        self._rec_elapsed = 0
        self._rec_timer = None
        self._mic_muted = False
        self._rec_start_mono = 0.0
        self._rec_paused_at = None
        self._rec_paused_total = 0.0
        self._ss_outputs = []
        self._rec_outputs = []

        self._rec_monitor = None

        # Etiquetas de compatibilidad (se crean antes de _setup_ui)
        self._compat_label = QLabel()
        self._compat_label.setVisible(False)

        lang = self._cfg.get("lang", "auto")
        T.setup(None if lang == "auto" else lang)

        self.setWindowTitle("SnapWay")
        self.setMinimumSize(580, 500)
        # Ícono desde SVG empaquetado; fallback al tema del sistema
        if os.path.isfile(_SNAPWAY_SVG):
            self.setWindowIcon(QIcon(_SNAPWAY_SVG))
        else:
            self.setWindowIcon(themed_icon("camera-photo"))

        self._setup_ui()
        missing = check_deps()
        if missing:
            QTimer.singleShot(100, lambda: self._warn_missing(missing))

        if not is_pipewire():
            QTimer.singleShot(200, self._warn_no_pipewire)

    def _warn_no_pipewire(self):
        QMessageBox.information(
            self, "PipeWire no detectado",
            "No se detectó PipeWire en ejecución.\n"
            "La grabación de pantalla puede no funcionar correctamente.\n"
            "Asegúrate de tener PipeWire instalado y activo."
        )

    #Setup de la UI ────────────────────────────────────────
    def _setup_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._create_toolbar()
        self.addToolBar(self._toolbar)

        self._tab_widget = QTabWidget()
        self._tab_widget.setTabPosition(QTabWidget.North)
        self._tab_screenshot = self._create_tab_screenshot()
        self._tab_recording  = self._create_tab_recording()
        self._tab_widget.addTab(self._tab_screenshot, themed_icon("camera-photo"),  T.t("tab_screenshot"))
        self._tab_widget.addTab(self._tab_recording,  themed_icon("media-record"),  T.t("tab_record"))
        layout.addWidget(self._tab_widget, 1)

        self._status_bar   = QStatusBar()
        self.setStatusBar(self._status_bar)
        self._status_label = QLabel(T.t("ready"))
        self._status_bar.addWidget(self._status_label, 1)

        self._pw_icon_lbl = QLabel()
        self._pw_icon_lbl.setFixedSize(16, 16)
        self._status_bar.addPermanentWidget(self._pw_icon_lbl)
        self._pw_label = QLabel()
        self._status_bar.addPermanentWidget(self._pw_label)
        self._update_pw_status()

    def _update_pw_status(self):
        if is_pipewire():
            self._pw_icon_lbl.setPixmap(
                themed_icon("audio-card").pixmap(14, 14))
            self._pw_label.setText("PipeWire")
            self._pw_label.setStyleSheet("color: green; padding-right: 6px;")
        else:
            self._pw_icon_lbl.setPixmap(
                themed_icon("dialog-warning").pixmap(14, 14))
            self._pw_label.setText("Sin PipeWire")
            self._pw_label.setStyleSheet("color: orange; padding-right: 6px;")

    def _create_toolbar(self):
        self._toolbar = QToolBar("Principal")
        self._toolbar.setMovable(False)
        self._toolbar.setIconSize(QSize(24, 24))

        # --- Capture button (hidden during recording) ---
        self._cap_action = QAction(themed_icon("camera-photo"), T.t("btn_capture"), self)
        self._cap_action.setToolTip(T.t("cap_shortcut_tip"))
        self._cap_action.setShortcut(QKeySequence("F9"))
        self._cap_action.triggered.connect(self._on_cap_clicked)
        self._toolbar.addAction(self._cap_action)

        # --- Record button → Stop during recording ---
        self._rec_action = QAction(themed_icon("media-record"), T.t("btn_record"), self)
        self._rec_action.setToolTip(T.t("rec_shortcut_tip"))
        self._rec_action.setShortcut(QKeySequence("F10"))
        self._rec_action.triggered.connect(self._on_rec_toggle)
        self._toolbar.addAction(self._rec_action)

        # --- Pause/Resume (visible only during recording) ---
        self._pause_action = QAction(themed_icon("media-playback-pause"), T.t("mon_pause_btn"), self)
        self._pause_action.setToolTip(T.t("mon_pause_btn"))
        self._pause_action.triggered.connect(self._toolbar_pause_resume)
        self._pause_action.setVisible(False)
        self._toolbar.addAction(self._pause_action)

        self._toolbar.addSeparator()

        # --- Mic button: list devices (idle) / mute toggle (recording) ---
        self._mic_action = QAction(themed_icon("audio-input-microphone"), T.t("audio_list"), self)
        self._mic_action.setToolTip(T.t("audio_list_tip"))
        self._mic_action.triggered.connect(self._toolbar_mic_clicked)
        self._toolbar.addAction(self._mic_action)

        self._toolbar.addSeparator()

        # --- Delay label+combo (hidden during recording) ---
        self._delay_lbl_widget = QLabel(T.t("lbl_retardo"))
        self._delay_lbl_widget.setStyleSheet("color: palette(windowText); font-size: 11px;")
        self._delay_lbl_action = self._toolbar.addWidget(self._delay_lbl_widget)

        self._toolbar_delay_combo = QComboBox()
        self._toolbar_delay_combo.setFixedWidth(72)
        self._toolbar_delay_combo.setToolTip(T.t("delay_tip"))
        for lbl, secs in TIMER_OPTIONS:
            self._toolbar_delay_combo.addItem(lbl, secs)
        self._toolbar_delay_combo.setCurrentIndex(0)
        self._delay_combo_action = self._toolbar.addWidget(self._toolbar_delay_combo)

        # --- Timer display (visible only during recording) ---
        self._toolbar_timer_lbl = QLabel("  00:00  ")
        self._toolbar_timer_lbl.setStyleSheet(
            "color: #cc2222; font-size: 15px; font-weight: bold; font-family: monospace;"
        )
        self._toolbar_timer_lbl.setAlignment(Qt.AlignVCenter | Qt.AlignHCenter)
        self._toolbar_timer_action = self._toolbar.addWidget(self._toolbar_timer_lbl)
        self._toolbar_timer_action.setVisible(False)

        self._toolbar.addSeparator()

        config_action = QAction(themed_icon("preferences-system"), "Preferencias", self)
        config_action.setToolTip(T.t("prefs_tip"))
        config_action.triggered.connect(self._open_config)
        self._toolbar.addAction(config_action)

        about_action = QAction(themed_icon("help-about"), "Acerca de", self)
        about_action.triggered.connect(self._show_about)
        self._toolbar.addAction(about_action)

    #Configuración general ─────────────────────────────────
    def _open_config(self):
        dlg = SettingsDialog(self, self._cfg)
        if dlg.exec():
            lang_old = self._cfg.get("lang", "auto")
            self._cfg = dlg.result_cfg
            cfg_save(self._cfg)
            if self._cfg.get("lang", "auto") != lang_old:
                T.setup(None if self._cfg["lang"] == "auto" else self._cfg["lang"])
                QMessageBox.information(
                    self, "Configuración",
                    "Los cambios de idioma requieren reiniciar la aplicación."
                )

    #Tab: Captura de pantalla ──────────────────────────────
    def _create_tab_screenshot(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)

        mode_group = QGroupBox("Modo de captura")
        mode_layout = QHBoxLayout(mode_group)
        self._ss_mode_group = QButtonGroup(self)
        self._ss_screen_radio = QRadioButton(T.t("mode_screen"))
        self._ss_area_radio   = QRadioButton("Seleccionar área")
        self._ss_screen_radio.setChecked(True)
        self._ss_mode_group.addButton(self._ss_screen_radio, 0)
        self._ss_mode_group.addButton(self._ss_area_radio,   1)
        self._ss_mode_group.buttonToggled.connect(self._on_ss_mode_changed)
        mode_layout.addStretch()
        mode_layout.addWidget(self._ss_screen_radio)
        mode_layout.addWidget(self._ss_area_radio)
        mode_layout.addStretch()
        layout.addWidget(mode_group)

        self._ss_monitor_frame = QFrame()
        mon_layout = QHBoxLayout(self._ss_monitor_frame)
        mon_layout.addWidget(QLabel("Monitor:"))
        self._ss_mon_combo = QComboBox()
        self._ss_mon_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        mon_layout.addWidget(self._ss_mon_combo)
        refresh_btn = QPushButton(themed_icon("view-refresh"), "")
        refresh_btn.setFixedSize(28, 28)
        refresh_btn.setToolTip("Actualizar lista de monitores")
        refresh_btn.clicked.connect(self._refresh_ss_outputs)
        mon_layout.addWidget(refresh_btn)
        layout.addWidget(self._ss_monitor_frame)

        #Formato de imagen — selector desplegable ───────────────────
        fmt_group = QGroupBox("Formato de imagen")
        fmt_layout = QHBoxLayout(fmt_group)
        fmt_layout.addWidget(QLabel(T.t("fmt_label")))
        self._ss_fmt_combo = QComboBox()
        saved_fmt = self._cfg.get("ss_fmt", "png")
        for fmt in SS_FMTS:
            self._ss_fmt_combo.addItem(fmt.upper(), fmt)
        idx = self._ss_fmt_combo.findData(saved_fmt)
        if idx >= 0:
            self._ss_fmt_combo.setCurrentIndex(idx)
        self._ss_fmt_combo.currentIndexChanged.connect(self._on_ss_fmt_changed)
        fmt_layout.addWidget(self._ss_fmt_combo, 1)
        layout.addWidget(fmt_group)

        layout.addStretch()

        self._refresh_ss_outputs()
        return widget

    def _on_ss_fmt_changed(self, _index):
        """Guarda el formato de captura cuando el usuario cambia la selección."""
        fmt = self._ss_fmt_combo.currentData()
        if fmt:
            self._save_cfg("ss_fmt", fmt)

    def _refresh_ss_outputs(self):
        self._ss_outputs = get_outputs()
        self._ss_mon_combo.clear()
        if self._ss_outputs:
            for name, info in self._ss_outputs:
                self._ss_mon_combo.addItem(f"{name}   {info}", name)
            idx = self._current_mon_idx(self._ss_outputs)
            if idx < self._ss_mon_combo.count():
                self._ss_mon_combo.setCurrentIndex(idx)
        else:
            self._ss_mon_combo.addItem(T.t("mon_none"))

    def _current_mon_idx(self, outputs):
        try:
            center = self.geometry().center()
            for i, (_, info) in enumerate(outputs):
                match = re.search(r'@\s*(\d+),(\d+)', info)
                if match:
                    x, y = int(match.group(1)), int(match.group(2))
                    res_m = re.search(r'(\d+)x(\d+)', info)
                    if res_m:
                        w, h = int(res_m.group(1)), int(res_m.group(2))
                        if QRect(x, y, w, h).contains(center):
                            return i
            return 0
        except:
            return 0

    def _on_ss_mode_changed(self, btn, checked):
        if not checked:
            return
        self._ss_monitor_frame.setEnabled(self._ss_mode_group.id(btn) == 0)

    # Tab: Grabación
    def _create_tab_recording(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        # Monitor de grabación inline (siempre visible)
        self._rec_monitor = None  # controls now live in the toolbar

        # Opciones de captura — integradas directamente en la pestaña
        # (antes vivían en una sub-pestaña "Captura" redundante con la
        # sección de Captura de pantalla; ahora van arriba, visibles siempre)
        layout.addWidget(self._create_rec_capture_options())

        sep = QFrame()
        sep.setFrameShape(QFrame.HLine)
        layout.addWidget(sep)

        # Sub-pestañas: Vídeo / Audio
        self._rec_subtabs = QTabWidget()
        self._rec_subtabs.setTabPosition(QTabWidget.North)
        self._rec_subtabs.addTab(self._create_rec_subtab_video(), T.t("tab_video_sub"))
        self._rec_subtabs.addTab(self._create_rec_subtab_audio(), T.t("tab_audio_sub"))
        layout.addWidget(self._rec_subtabs, 1)

        self._refresh_rec_outputs()
        self._check_codec_fmt_compat()
        return widget

    # Opciones de captura de la grabación (modo, monitor, destino, límites…)
    def _create_rec_capture_options(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(2, 2, 2, 8)
        layout.setSpacing(8)

        # Modo (opciones centradas)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        mode_row.addStretch()
        mode_row.addWidget(QLabel(T.t("lbl_mode")))
        self._rec_mode_group = QButtonGroup(self)
        self._rec_screen_radio = QRadioButton(T.t("mode_screen"))
        self._rec_area_radio   = QRadioButton(T.t("mode_area"))
        self._rec_screen_radio.setChecked(True)
        self._rec_mode_group.addButton(self._rec_screen_radio, 0)
        self._rec_mode_group.addButton(self._rec_area_radio,   1)
        self._rec_mode_group.buttonToggled.connect(self._on_rec_mode_changed)
        mode_row.addWidget(self._rec_screen_radio)
        mode_row.addWidget(self._rec_area_radio)
        mode_row.addStretch()
        layout.addLayout(mode_row)

        # Monitor
        mon_row = QHBoxLayout()
        mon_row.setSpacing(6)
        self._rec_mon_lbl = QLabel(T.t("lbl_monitor"))
        mon_row.addWidget(self._rec_mon_lbl)
        self._rec_mon_combo = QComboBox()
        self._rec_mon_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        mon_row.addWidget(self._rec_mon_combo, 1)
        refresh_btn = QPushButton(themed_icon("view-refresh"), "")
        refresh_btn.setFixedSize(28, 28)
        refresh_btn.setToolTip(T.t("refresh_rec_mon_tip"))
        refresh_btn.clicked.connect(self._refresh_rec_outputs)
        mon_row.addWidget(refresh_btn)
        self._rec_monitor_frame = QWidget()
        self._rec_monitor_frame.setLayout(mon_row)
        layout.addWidget(self._rec_monitor_frame)

        # Carpeta de destino personalizada
        dest_row = QHBoxLayout()
        dest_row.setSpacing(6)
        dest_row.addWidget(QLabel("Carpeta de destino:"))
        self._rec_dest_edit = QLineEdit()
        self._rec_dest_edit.setPlaceholderText(VIDEOS_DIR)
        self._rec_dest_edit.setText(self._cfg.get("rec_save_dir", ""))
        self._rec_dest_edit.setToolTip(
            "Carpeta donde se guardarán las grabaciones. Vacío = carpeta de Vídeos por defecto."
        )
        self._rec_dest_edit.textChanged.connect(lambda t: self._save_cfg("rec_save_dir", t.strip()))
        dest_row.addWidget(self._rec_dest_edit, 1)
        dest_browse_btn = QPushButton(themed_icon("document-open"), "")
        dest_browse_btn.setFixedSize(28, 28)
        dest_browse_btn.setToolTip("Elegir carpeta de destino")
        dest_browse_btn.clicked.connect(self._on_pick_rec_dest)
        dest_row.addWidget(dest_browse_btn)
        layout.addLayout(dest_row)

        # Límite de duración (auto-stop) + fotograma constante
        extra_row = QHBoxLayout()
        extra_row.setSpacing(10)

        extra_row.addWidget(QLabel("Duración máxima:"))
        self._rec_max_dur_spin = QSpinBox()
        self._rec_max_dur_spin.setRange(0, 600)
        self._rec_max_dur_spin.setSuffix(" min")
        self._rec_max_dur_spin.setSpecialValueText("Sin límite")
        self._rec_max_dur_spin.setValue(int(self._cfg.get("rec_max_duration", 0)))
        self._rec_max_dur_spin.setToolTip(
            "Detiene la grabación automáticamente al alcanzar esta duración. 0 = sin límite."
        )
        self._rec_max_dur_spin.valueChanged.connect(lambda v: self._save_cfg("rec_max_duration", v))
        extra_row.addWidget(self._rec_max_dur_spin)

        extra_row.addSpacing(12)

        self._rec_no_damage_cb = QCheckBox("Fotograma constante (sin optimización)")
        self._rec_no_damage_cb.setToolTip(
            "Graba fotogramas continuamente incluso sin cambios en pantalla,\n"
            "en vez de solo cuando hay actividad. Produce una tasa de fotogramas\n"
            "constante, a costa de un archivo más pesado. Solo aplica al backend wf-recorder."
        )
        self._rec_no_damage_cb.setChecked(bool(self._cfg.get("rec_no_damage", False)))
        self._rec_no_damage_cb.toggled.connect(lambda v: self._save_cfg("rec_no_damage", v))
        extra_row.addWidget(self._rec_no_damage_cb)

        extra_row.addStretch()
        layout.addLayout(extra_row)

        return widget

    def _on_pick_rec_dest(self):
        start_dir = self._rec_dest_edit.text().strip() or VIDEOS_DIR
        chosen = QFileDialog.getExistingDirectory(self, "Elegir carpeta de destino", start_dir)
        if chosen:
            self._rec_dest_edit.setText(chosen)

    # Sub-pestaña: Vídeo
    def _create_rec_subtab_video(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        vg = QGridLayout()
        vg.setSpacing(8)
        vg.setColumnStretch(1, 1)
        layout.addLayout(vg)

        # Formato — selector desplegable (se resuelve primero: filtra los codecs)
        vg.addWidget(QLabel(T.t("fmt_label")), 0, 0, Qt.AlignVCenter)
        self._rec_fmt_combo = QComboBox()
        saved_fmt = self._cfg.get("rec_fmt", "mp4")
        for fmt in REC_FMTS:
            self._rec_fmt_combo.addItem(fmt.upper(), fmt)
        idx = self._rec_fmt_combo.findData(saved_fmt)
        if idx >= 0:
            self._rec_fmt_combo.setCurrentIndex(idx)
        self._rec_fmt_combo.currentIndexChanged.connect(self._on_rec_fmt_changed)
        vg.addWidget(self._rec_fmt_combo, 0, 1)

        # Codec — selector desplegable, filtrado por formato y por disponibilidad real en ffmpeg
        vg.addWidget(QLabel(T.t("codec_label")), 1, 0, Qt.AlignVCenter)
        self._codec_combo = QComboBox()
        self._codec_combo.currentIndexChanged.connect(self._on_codec_changed)
        vg.addWidget(self._codec_combo, 1, 1)

        # Calidad — selector desplegable
        vg.addWidget(QLabel(T.t("q_label")), 2, 0, Qt.AlignVCenter)
        self._quality_combo = QComboBox()
        saved_q = self._cfg.get("rec_quality", "1080p")
        for key, label in zip(_QUALITY_KEYS, _QUALITY_LABELS):
            self._quality_combo.addItem(label, key)
        idx = self._quality_combo.findData(saved_q)
        if idx >= 0:
            self._quality_combo.setCurrentIndex(idx)
        self._quality_combo.currentIndexChanged.connect(self._on_quality_changed)
        vg.addWidget(self._quality_combo, 2, 1)

        # FPS — selector con valores predefinidos (24/30/60) + ajuste fino
        vg.addWidget(QLabel(T.t("fps_label")), 3, 0, Qt.AlignVCenter)
        fps_hbox = QHBoxLayout()
        fps_hbox.setSpacing(8)
        self._fps_preset_combo = QComboBox()
        self._fps_preset_values = (24, 30, 60)
        for v in self._fps_preset_values:
            self._fps_preset_combo.addItem(f"{v} fps", v)
        self._fps_preset_combo.currentIndexChanged.connect(self._on_fps_preset_changed)
        fps_hbox.addWidget(self._fps_preset_combo)

        fps_sep = QFrame()
        fps_sep.setFrameShape(QFrame.VLine)
        fps_hbox.addWidget(fps_sep)

        fps_hbox.addWidget(QLabel("Personalizado:"))
        self._fps_spin = QSpinBox()
        self._fps_spin.setRange(1, 120)
        self._fps_spin.setValue(self._cfg.get("rec_fps", 30))
        self._fps_spin.setFixedWidth(60)
        self._fps_spin.valueChanged.connect(self._on_fps_spin_changed)
        fps_hbox.addWidget(self._fps_spin)
        fps_hbox.addStretch()
        vg.addLayout(fps_hbox, 3, 1)

        # Sincroniza el selector de FPS predefinidos con el valor guardado
        saved_fps = self._cfg.get("rec_fps", 30)
        p_idx = self._fps_preset_combo.findData(saved_fps)
        if p_idx >= 0:
            self._fps_preset_combo.blockSignals(True)
            self._fps_preset_combo.setCurrentIndex(p_idx)
            self._fps_preset_combo.blockSignals(False)

        # Aviso de compatibilidad codec/formato
        self._compat_label.setStyleSheet("color: orange;")
        vg.addWidget(self._compat_label, 4, 0, 1, 2)
        self._compat_label.setVisible(False)

        layout.addStretch()

        # Codecs realmente disponibles en este sistema (según `ffmpeg -encoders`)
        self._available_codecs = get_available_encoders()
        self._populate_codec_combo(preferred=self._cfg.get("rec_codec", "libx264"))

        return widget

    #Codec: filtrado por formato + disponibilidad real ──────────────
    def _populate_codec_combo(self, preferred=None):
        """
        Rellena el combo de codecs con los que son:
        1) compatibles con el formato de contenedor actualmente seleccionado, y
        2) detectados como realmente disponibles en el ffmpeg del sistema.
        Si un codec no se detecta, simplemente no aparece en la lista.
        """
        fmt = self._rec_fmt_combo.currentData() or self._cfg.get("rec_fmt", "mp4")
        available = getattr(self, "_available_codecs", None) or set(CODECS)

        self._codec_combo.blockSignals(True)
        self._codec_combo.clear()
        for c in CODECS:
            if c not in available:
                continue
            allowed = CODEC_CONTAINERS.get(c)
            if allowed and fmt not in allowed:
                continue
            self._codec_combo.addItem(c, c)

        target = preferred or self._cfg.get("rec_codec", "libx264")
        idx = self._codec_combo.findData(target)
        if idx < 0:
            idx = 0 if self._codec_combo.count() > 0 else -1
        if idx >= 0:
            self._codec_combo.setCurrentIndex(idx)
        self._codec_combo.blockSignals(False)

        if self._codec_combo.count() > 0:
            self._save_cfg("rec_codec", self._codec_combo.currentData())
        self._check_codec_fmt_compat()

    def _on_rec_fmt_changed(self, _index):
        """Guarda el formato y refiltra los codecs disponibles para él."""
        fmt = self._rec_fmt_combo.currentData()
        if fmt:
            self._save_cfg("rec_fmt", fmt)
            self._populate_codec_combo()

    def _on_quality_changed(self, _index):
        key = self._quality_combo.currentData()
        if key:
            self._save_cfg("rec_quality", key)

    def _on_fps_preset_changed(self, _index):
        val = self._fps_preset_combo.currentData()
        if val is None:
            return
        self._fps_spin.blockSignals(True)
        self._fps_spin.setValue(val)
        self._fps_spin.blockSignals(False)
        self._save_cfg("rec_fps", val)

    def _on_fps_spin_changed(self, v):
        self._save_cfg("rec_fps", v)
        # Si el valor coincide con un preset, refleja la selección en el combo
        p_idx = self._fps_preset_combo.findData(v)
        self._fps_preset_combo.blockSignals(True)
        self._fps_preset_combo.setCurrentIndex(p_idx if p_idx >= 0 else -1)
        self._fps_preset_combo.blockSignals(False)

    # Sub-pestaña: Audio
    def _create_rec_subtab_audio(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        ag = QGridLayout()
        ag.setSpacing(10)
        ag.setColumnStretch(1, 1)
        layout.addLayout(ag)

        # Habilitar audio
        self._audio_enable_cb = QCheckBox(T.t("audio_enable"))
        self._audio_enable_cb.setChecked(self._cfg.get("audio", False))
        self._audio_enable_cb.toggled.connect(self._on_audio_toggle)
        ag.addWidget(self._audio_enable_cb, 0, 0, 1, 2)

        # Tipo de fuente
        ag.addWidget(QLabel(T.t("lbl_source")), 1, 0, Qt.AlignVCenter)
        audio_type_hbox = QHBoxLayout()
        audio_type_hbox.setSpacing(14)
        self._audio_type_source  = QRadioButton(T.t("audio_src_mic"))
        self._audio_type_monitor = QRadioButton(T.t("audio_src_loop"))
        self._audio_type_source.setAutoExclusive(False)
        self._audio_type_monitor.setAutoExclusive(False)
        self._audio_type_grp = QButtonGroup(self)
        self._audio_type_grp.setExclusive(True)
        self._audio_type_grp.addButton(self._audio_type_source,  0)
        self._audio_type_grp.addButton(self._audio_type_monitor, 1)
        saved_type = self._cfg.get("audio_type", "source")
        self._audio_type_source.setChecked(saved_type == "source")
        self._audio_type_monitor.setChecked(saved_type == "monitor")
        self._audio_type_grp.buttonClicked.connect(self._on_audio_type_btn_clicked)
        audio_type_hbox.addWidget(self._audio_type_source)
        audio_type_hbox.addWidget(self._audio_type_monitor)
        audio_type_hbox.addStretch()
        ag.addLayout(audio_type_hbox, 1, 1)

        # Dispositivo
        ag.addWidget(QLabel(T.t("audio_device")), 2, 0, Qt.AlignVCenter)
        dev_hbox = QHBoxLayout()
        dev_hbox.setSpacing(6)
        self._audio_dev_edit = QLineEdit()
        self._audio_dev_edit.setPlaceholderText(T.t("lbl_placeholder_audio"))
        self._audio_dev_edit.setText(self._cfg.get("audio_dev", ""))
        self._audio_dev_edit.textChanged.connect(lambda t: self._save_cfg("audio_dev", t))
        dev_hbox.addWidget(self._audio_dev_edit)
        self._audio_list_btn = QPushButton(themed_icon("audio-input-microphone"), T.t("audio_list_btn"))
        self._audio_list_btn.clicked.connect(self._list_audio_devices)
        dev_hbox.addWidget(self._audio_list_btn)
        ag.addLayout(dev_hbox, 2, 1)

        # Calidad de audio (bitrate) — visible aquí, ya no escondida en Configuración
        ag.addWidget(QLabel(T.t("lbl_audio_bitrate")), 3, 0, Qt.AlignVCenter)
        aq_hbox = QHBoxLayout()
        aq_hbox.setSpacing(8)
        self._audio_quality_combo = QComboBox()
        for code, key in _AUDIO_QUALITIES:
            self._audio_quality_combo.addItem(T.t(key), code)
        saved_aq = self._cfg.get("audio_quality", "medium")
        idx = self._audio_quality_combo.findData(saved_aq)
        if idx >= 0:
            self._audio_quality_combo.setCurrentIndex(idx)
        self._audio_quality_combo.currentIndexChanged.connect(self._on_audio_quality_changed)
        aq_hbox.addWidget(self._audio_quality_combo)
        self._audio_quality_note = QLabel(self._audio_bitrate_note())
        self._audio_quality_note.setStyleSheet("color: gray; font-style: italic;")
        aq_hbox.addWidget(self._audio_quality_note)
        aq_hbox.addStretch()
        ag.addLayout(aq_hbox, 3, 1)

        # Estado inicial de controles
        audio_enabled = self._cfg.get("audio", False)
        self._audio_dev_edit.setEnabled(audio_enabled)
        self._audio_list_btn.setEnabled(audio_enabled)
        self._audio_type_source.setEnabled(audio_enabled)
        self._audio_type_monitor.setEnabled(audio_enabled)
        self._audio_quality_combo.setEnabled(audio_enabled)

        layout.addStretch()
        return widget

    def _audio_bitrate_note(self):
        code = self._audio_quality_combo.currentData() or "medium"
        bitrate = AUDIO_BITRATES.get(code, "128k")
        return f"→ {bitrate}  ·  AAC / Opus / Vorbis"

    def _on_audio_quality_changed(self, _index):
        code = self._audio_quality_combo.currentData()
        if code:
            self._save_cfg("audio_quality", code)
        self._audio_quality_note.setText(self._audio_bitrate_note())

    #Handlers de radio buttons (grabación) ─────────────────

    def _on_audio_type_btn_clicked(self, btn):
        """Guarda el tipo de audio cuando el usuario hace clic."""
        if btn is self._audio_type_source:
            self._on_audio_type_changed("source")
        elif btn is self._audio_type_monitor:
            self._on_audio_type_changed("monitor")

    #Monitores de grabación ─────────────────────────────────
    def _refresh_rec_outputs(self):
        self._rec_outputs = get_outputs()
        self._rec_mon_combo.clear()
        if self._rec_outputs:
            for name, info in self._rec_outputs:
                self._rec_mon_combo.addItem(f"{name}   {info}", name)
            idx = self._current_mon_idx(self._rec_outputs)
            if idx < self._rec_mon_combo.count():
                self._rec_mon_combo.setCurrentIndex(idx)
        else:
            self._rec_mon_combo.addItem(T.t("mon_none"))

    def _on_rec_mode_changed(self, btn, checked):
        if not checked:
            return
        is_screen = (self._rec_mode_group.id(btn) == 0)
        self._rec_monitor_frame.setEnabled(is_screen)
        self._rec_mon_lbl.setEnabled(is_screen)

    def _on_audio_toggle(self, checked):
        self._save_cfg("audio", checked)
        self._audio_dev_edit.setEnabled(checked)
        self._audio_list_btn.setEnabled(checked)
        self._audio_type_source.setEnabled(checked)
        self._audio_type_monitor.setEnabled(checked)
        self._audio_quality_combo.setEnabled(checked)

    def _on_audio_type_changed(self, typ):
        self._save_cfg("audio_type", typ)
        if self._audio_enable_cb.isChecked():
            self._audio_dev_edit.clear()
            self._save_cfg("audio_dev", "")

    def _list_audio_devices(self):
        typ = self._cfg.get("audio_type", "source")
        if typ == "source":
            devs  = get_audio_sources()
            title = "Dispositivos de entrada (micrófonos)"
        else:
            devs  = get_audio_monitors()
            title = "Monitores de audio del sistema (loopback)"
        if not devs:
            QMessageBox.information(self, title, "No se encontraron dispositivos de audio.\n"
                                    "Asegúrate de tener PipeWire o PulseAudio activo.")
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dlg_layout = QVBoxLayout(dialog)
        dlg_layout.addWidget(QLabel("Selecciona un dispositivo:"))
        list_widget = QListWidget()
        for desc, dev_id in devs:
            item = QListWidgetItem(desc)          # solo nombre legible
            item.setData(Qt.UserRole, dev_id)     # dev_id oculto en UserRole
            list_widget.addItem(item)
        dlg_layout.addWidget(list_widget)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        dlg_layout.addWidget(buttons)
        if dialog.exec() == QDialog.Accepted:
            selected = list_widget.currentItem()
            if selected:
                dev_id = selected.data(Qt.UserRole)
                self._audio_dev_edit.setText(dev_id)
                self._save_cfg("audio_dev", dev_id)

    def _on_codec_changed(self, _index=None):
        codec = self._codec_combo.currentData()
        if codec:
            self._save_cfg("rec_codec", codec)
        self._check_codec_fmt_compat()

    def _check_codec_fmt_compat(self):
        """
        Ya no debería mostrarse nunca, porque el combo de codecs solo lista
        codecs compatibles con el formato actual (ver _populate_codec_combo).
        Se mantiene como red de seguridad por si el combo queda vacío.
        """
        if self._codec_combo.count() == 0:
            fmt = self._rec_fmt_combo.currentData() or self._cfg.get("rec_fmt", "mp4")
            self._compat_label.setText(
                f"Ningún codec detectado en este sistema es compatible con '{fmt}'.")
            self._compat_label.setVisible(True)
        else:
            self._compat_label.setVisible(False)

    def _save_cfg(self, key, value):
        self._cfg[key] = value
        cfg_save(self._cfg)

    #Captura de pantalla ───────────────────────────────────
    def _on_cap_clicked(self):
        delay = self._toolbar_delay_combo.currentData()
        if delay > 0:
            self._start_countdown(delay, self._do_capture)
        else:
            self._do_capture()

    def _start_countdown(self, seconds, callback):
        self._cd_dialog = QDialog(self)
        self._cd_dialog.setWindowTitle("SnapWay")
        self._cd_dialog.setModal(True)
        self._cd_dialog.setFixedSize(250, 200)
        layout = QVBoxLayout(self._cd_dialog)
        layout.addWidget(QLabel("Capturando en..."))
        self._cd_label = QLabel(str(seconds))
        self._cd_label.setAlignment(Qt.AlignCenter)
        font = QFont()
        font.setPointSize(48)
        font.setBold(True)
        self._cd_label.setFont(font)
        layout.addWidget(self._cd_label)
        cancel_btn = QPushButton("Cancelar")
        cancel_btn.clicked.connect(self._cd_dialog.reject)
        layout.addWidget(cancel_btn)
        self._cd_seconds  = seconds
        self._cd_callback = callback
        self._cd_timer    = QTimer()
        self._cd_timer.timeout.connect(self._cd_tick)
        self._cd_timer.start(1000)
        self._cd_dialog.rejected.connect(self._cd_cancel)
        self._cd_dialog.show()

    def _cd_tick(self):
        self._cd_seconds -= 1
        if self._cd_seconds <= 0:
            self._cd_timer.stop()
            self._cd_dialog.accept()
            self._cd_callback()
        else:
            self._cd_label.setText(str(self._cd_seconds))

    def _cd_cancel(self):
        if self._cd_timer:
            self._cd_timer.stop()
        self._status(T.t("st_cancelled"))

    def _do_capture(self):
        self._status(T.t("preparing_capture"))
        self.hide()
        QTimer.singleShot(400, self._begin_capture_thread)

    def _begin_capture_thread(self):
        threading.Thread(target=self._capture_thread, daemon=True).start()

    def _capture_thread(self):
        mode   = "area" if self._ss_mode_group.checkedId() == 1 else "screen"
        output = self._ss_mon_combo.currentData() if mode == "screen" else None
        cursor = self._cfg.get("cursor", False)
        ss_fmt = self._cfg.get("ss_fmt", "png")
        try:
            tmp, name = do_screenshot(mode, output, cursor, PICTURES_DIR, ss_fmt)
            QMetaObject.invokeMethod(self, "_show_preview", Qt.QueuedConnection,
                                     Q_ARG(str, tmp), Q_ARG(str, name))
        except CancelledError:
            QMetaObject.invokeMethod(self, "_capture_cancelled", Qt.QueuedConnection)
        except Exception as e:
            QMetaObject.invokeMethod(self, "_capture_error", Qt.QueuedConnection,
                                     Q_ARG(str, str(e)))

    @Slot(str, str)
    def _show_preview(self, tmp_path, auto_name):
        self.show()
        self.raise_()
        self._status(T.t("st_ready"))
        dialog = PreviewDialog(self, tmp_path, PICTURES_DIR, auto_name)
        result = dialog.exec()
        saved  = dialog.get_saved_path()
        try:
            os.unlink(tmp_path)
        except:
            pass
        if result == QDialog.Accepted and saved:
            self._status(T.t("st_saved", f=os.path.basename(saved)))
            self._notify(T.t("st_saved", f=os.path.basename(saved)))
        elif result == QDialog.Accepted and saved is None:
            self._status(T.t("st_copied"))
            self._notify(T.t("st_copied"))
        else:
            self._status(T.t("st_discarded"))

    @Slot()
    def _capture_cancelled(self):
        self.show()
        self._status(T.t("st_cancelled"))

    @Slot(str)
    def _capture_error(self, msg):
        self.show()
        self._status(T.t("st_error", e=msg))
        QMessageBox.critical(self, T.t("err_capture"), msg)

    #Grabación ─────────────────────────────────────────────
    def _on_rec_toggle(self):
        if self._recorder.is_recording:
            self._toolbar_do_stop()
        else:
            delay = self._toolbar_delay_combo.currentData()
            if delay > 0:
                self._start_countdown(delay, self._start_recording)
            else:
                self._start_recording()

    def _toolbar_pause_resume(self):
        if self._rec_paused_at is not None:
            # Currently paused → resume
            self._rec_paused_total += time.monotonic() - self._rec_paused_at
            self._rec_paused_at = None
            self._recorder.resume()
            self._pause_action.setIcon(themed_icon("media-playback-pause"))
            self._pause_action.setText(T.t("mon_pause_btn"))
            self._pause_action.setToolTip(T.t("mon_pause_btn"))
            self._toolbar_timer_lbl.setStyleSheet(
                "color: #cc2222; font-size: 15px; font-weight: bold; font-family: monospace;"
            )
        else:
            # Currently recording → pause
            self._rec_paused_at = time.monotonic()
            self._recorder.pause(on_paused=None)
            self._pause_action.setIcon(themed_icon("media-playback-start"))
            self._pause_action.setText(T.t("mon_resume_btn"))
            self._pause_action.setToolTip(T.t("mon_resume_btn"))
            self._toolbar_timer_lbl.setStyleSheet(
                "color: #888; font-size: 15px; font-weight: bold; font-family: monospace;"
            )

    def _toolbar_set_recording(self, recording: bool):
        # Swap record ↔ stop
        if recording:
            self._rec_action.setIcon(themed_icon("media-playback-stop"))
            self._rec_action.setText(T.t("btn_stop"))
            self._rec_action.setToolTip(T.t("btn_stop"))
        else:
            self._rec_action.setIcon(themed_icon("media-record"))
            self._rec_action.setText(T.t("btn_record"))
            self._rec_action.setToolTip(T.t("rec_shortcut_tip"))
            # Reset pause state
            self._rec_paused_at = None
            self._pause_action.setIcon(themed_icon("media-playback-pause"))
            self._pause_action.setText(T.t("mon_pause_btn"))
            self._pause_action.setToolTip(T.t("mon_pause_btn"))
        # Show/hide pause and timer
        self._pause_action.setVisible(recording)
        self._toolbar_timer_action.setVisible(recording)
        # Show/hide delay controls
        self._delay_lbl_action.setVisible(not recording)
        self._delay_combo_action.setVisible(not recording)
        # Show/hide capture button
        self._cap_action.setVisible(not recording)
        # Mic: mute mode during recording
        if recording:
            self._mic_action.setIcon(themed_icon("audio-input-microphone"))
            self._mic_action.setText(T.t("mon_mute_btn"))
            self._mic_action.setToolTip(T.t("mon_mute_btn"))
            self._mic_muted = False
        else:
            self._mic_action.setIcon(themed_icon("audio-input-microphone"))
            self._mic_action.setText(T.t("audio_list"))
            self._mic_action.setToolTip(T.t("audio_list_tip"))
            self._mic_muted = False
        # Shrink/restore window to toolbar only during recording
        self._tab_widget.setVisible(not recording)
        self._status_bar.setVisible(not recording)
        if recording:
            self.setFixedHeight(self._toolbar.sizeHint().height() + 2)
        else:
            self.setMinimumSize(540, 480)
            self.setMaximumSize(16777215, 16777215)
            self.resize(540, 480)
        # Re-enable toolbar actions and reset timer
        if not recording:
            self._rec_action.setEnabled(True)
            self._pause_action.setEnabled(True)
            self._mic_action.setEnabled(True)
            self._toolbar_timer_lbl.setText("  00:00  ")
            self._toolbar_timer_lbl.setStyleSheet(
                "color: #cc2222; font-size: 15px; font-weight: bold; font-family: monospace;"
            )

    def _toolbar_mic_clicked(self):
        if self._recorder.is_recording:
            self._mic_muted = not getattr(self, "_mic_muted", False)
            self._recorder.set_mute(self._mic_muted)
            if self._mic_muted:
                self._mic_action.setIcon(themed_icon("microphone-sensitivity-muted"))
                self._mic_action.setText(T.t("mon_unmute_btn"))
                self._mic_action.setToolTip(T.t("mon_unmute_btn"))
            else:
                self._mic_action.setIcon(themed_icon("audio-input-microphone"))
                self._mic_action.setText(T.t("mon_mute_btn"))
                self._mic_action.setToolTip(T.t("mon_mute_btn"))
        else:
            self._list_audio_devices()

    def _toolbar_do_stop(self):
        self._status(T.t("st_rendering"))
        self._toolbar_timer_lbl.setText(T.t("st_rendering"))
        self._rec_action.setEnabled(False)
        self._pause_action.setEnabled(False)
        self._mic_action.setEnabled(False)
        self._recorder.stop(on_done=self._rec_done_cb)

    def _on_rec_start(self):
        self._on_rec_toggle()

    def _start_recording(self):
        mode   = "area" if self._rec_mode_group.checkedId() == 1 else "screen"
        output = self._rec_mon_combo.currentData() if mode == "screen" else None
        if mode == "screen" and (not output or str(output).startswith("(")):
            QMessageBox.warning(self, T.t("err_no_mon"), T.t("err_no_mon_sec"))
            return
        try:
            path, name, mode_info = self._recorder.start(self._cfg, mode, output)
        except CancelledError:
            self._status(T.t("st_sel_cancel"))
            return
        except FileNotFoundError:
            self._status(T.t("err_wfr"))
            return
        except ValueError as e:
            QMessageBox.critical(self, T.t("err_codec_fmt"), str(e))
            return

        self._rec_elapsed      = 0
        self._rec_start_mono   = time.monotonic()
        self._rec_paused_at    = None
        self._rec_paused_total = 0.0
        self._rec_auto_stopping = False

        self._rec_timer = QTimer()
        self._rec_timer.timeout.connect(self._rec_tick)
        self._rec_timer.start(500)

        q = RESOLUTION_LABELS.get(self._cfg.get("rec_quality", "1080p"), "1080p")
        self._status(T.t("st_recording", q=q, m=mode_info, f=name))

        self._toolbar_set_recording(True)

    def _monitor_stop(self):
        self._toolbar_do_stop()

    def _monitor_pause(self, done_cb):
        self._rec_paused_at = time.monotonic()
        self._recorder.pause(on_paused=lambda: QTimer.singleShot(0, done_cb))

    def _monitor_resume(self):
        if self._rec_paused_at is not None:
            self._rec_paused_total += time.monotonic() - self._rec_paused_at
            self._rec_paused_at = None
        self._recorder.resume()

    def _monitor_mute(self, muted):
        self._recorder.set_mute(muted)

    def _rec_tick(self):
        if not self._recorder.check_alive():
            self._rec_crashed()
            return
        now          = time.monotonic()
        paused_accum = self._rec_paused_total
        if self._rec_paused_at is not None:
            paused_accum += now - self._rec_paused_at
        self._rec_elapsed = max(0, int(now - self._rec_start_mono - paused_accum))

        m, s = divmod(self._rec_elapsed, 60)
        self._toolbar_timer_lbl.setText(f"  {m:02d}:{s:02d}  ")

        # Límite de duración máxima (auto-stop)
        max_min = int(self._cfg.get("rec_max_duration", 0) or 0)
        if max_min > 0 and self._rec_elapsed >= max_min * 60 and not getattr(self, "_rec_auto_stopping", False):
            self._rec_auto_stopping = True
            self._status("Límite de duración alcanzado, deteniendo grabación…")
            self._toolbar_do_stop()

    def _rec_done_cb(self, path, stderr):
        QMetaObject.invokeMethod(self, "_recording_finished", Qt.QueuedConnection,
                                 Q_ARG(str, path), Q_ARG(str, stderr))

    @Slot(str, str)
    def _recording_finished(self, path, stderr):
        if self._rec_timer:
            self._rec_timer.stop()
            self._rec_timer = None
        self._toolbar_set_recording(False)
        self.show()
        self.raise_()
        if path and os.path.exists(path):
            name = os.path.basename(path)
            self._status(T.t("st_rec_saved", f=name))
            self._notify(T.t("st_rec_saved", f=name))
        else:
            self._status(T.t("st_rec_stopped"))
            if stderr and stderr.strip():
                QMessageBox.warning(self, T.t("err_wfr_crash"), stderr[-800:])

    def _rec_crashed(self):
        if self._rec_timer:
            self._rec_timer.stop()
            self._rec_timer = None
        self._toolbar_set_recording(False)
        self.show()
        stderr = self._recorder.read_stderr()
        self._status(T.t("st_rec_stopped"))
        if stderr.strip():
            QMessageBox.warning(self, T.t("err_wfr_crash"), stderr[-800:])

    #Utilidades ────────────────────────────────────────────
    def _status(self, text):
        self._status_label.setText(text)

    def _notify(self, msg):
        if self._cfg.get("notify", True):
            try:
                import subprocess
                subprocess.run(["notify-send", "-i", "camera-photo", "SnapWay", msg], check=False)
            except:
                pass

    def _warn_missing(self, tools):
        QMessageBox.warning(self, T.t("err_deps"), T.t("err_deps_sec", tools=" ".join(tools)))

    def _show_about(self):
        AboutDialog(self).exec()

    def closeEvent(self, event):
        if self._recorder.is_recording:
            reply = QMessageBox.question(
                self, T.t("recording_active_title"),
                T.t("recording_active_msg"),
                QMessageBox.Yes | QMessageBox.No,
            )
            if reply == QMessageBox.Yes:
                self._recorder.stop(on_done=lambda *args: QCoreApplication.quit())
                event.ignore()
            else:
                event.ignore()
        else:
            event.accept()


def _acquire_lock() -> "int | None":
    """
    Adquiere un lock exclusivo no bloqueante sobre /tmp/snapway.lock
    usando fcntl (Linux nativo).  Retorna el fd si tiene éxito, None
    si otra instancia ya tiene el bloqueo.
    El fd debe mantenerse abierto durante toda la ejecución.
    """
    import fcntl
    lock_path = "/tmp/snapway.lock"
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_WRONLY, 0o600)
        fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.write(fd, str(os.getpid()).encode())
        return fd
    except (IOError, OSError):
        return None


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("SnapWay")
    app.setApplicationVersion(VERSION)
    app.setOrganizationName("CuerdOS")
    # XDG app-ID: asocia la ventana con snapway.desktop en el compositor
    app.setDesktopFileName("snapway")

    #Guard Wayland — SnapWay no funciona en X11 ────────────────
    if not is_wayland():
        err = QMessageBox()
        err.setWindowTitle(T.t("wayland_error_title"))
        err.setIcon(QMessageBox.Critical)
        err.setText(
            "<b>SnapWay requiere una sesión Wayland nativa.</b><br><br>"
            "Se detectó una sesión X11 o XWayland.<br>"
            "Inicia sesión en Wayland (GNOME, KDE Plasma, Sway, Hyprland…) "
            "y vuelve a ejecutar SnapWay."
        )
        err.setStandardButtons(QMessageBox.Ok)
        if os.path.isfile(_SNAPWAY_SVG):
            err.setWindowIcon(QIcon(_SNAPWAY_SVG))
        err.exec()
        sys.exit(1)
    ##Una sola instancia (activable en Configuración) ───────────
    _lock_fd = None
    if cfg_load().get("single_instance", False):
        _lock_fd = _acquire_lock()
        if _lock_fd is None:
            info = QMessageBox()
            info.setWindowTitle("SnapWay")
            info.setIcon(QMessageBox.Information)
            info.setText("SnapWay ya está en ejecución.")
            info.setStandardButtons(QMessageBox.Ok)
            if os.path.isfile(_SNAPWAY_SVG):
                info.setWindowIcon(QIcon(_SNAPWAY_SVG))
            info.exec()
            sys.exit(0)
    ## Ícono global (Alt+Tab, notificaciones del sistema…)
    if os.path.isfile(_SNAPWAY_SVG):
        app.setWindowIcon(QIcon(_SNAPWAY_SVG))

    window = SnapWayQt()
    window.show()
    ret = app.exec()

    # Liberar lock al salir (buenas prácticas)
    if _lock_fd is not None:
        try:
            import fcntl
            fcntl.lockf(_lock_fd, fcntl.LOCK_UN)
            os.close(_lock_fd)
        except Exception:
            pass

    sys.exit(ret)


if __name__ == "__main__":
    main()
