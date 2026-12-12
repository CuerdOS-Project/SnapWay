"""Ventana principal de SnapWay."""
import os
import threading
import time
import re
import sys

from PySide6.QtCore import (
    Qt, QTimer, QRect, QMetaObject, Q_ARG, QSize,
    Signal, Slot, QCoreApplication, QUrl
)
from PySide6.QtGui import QAction, QDesktopServices, QFont, QGuiApplication, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QGridLayout, QTabWidget, QPushButton, QLabel, QComboBox,
    QSpinBox, QRadioButton, QButtonGroup, QGroupBox, QFrame,
    QStatusBar, QFileDialog, QDialog, QDialogButtonBox,
    QMessageBox, QCheckBox, QLineEdit, QListWidget,
    QListWidgetItem, QToolBar, QSizePolicy, QToolButton, QScrollArea
)

from core import capturelock, codecs, compat, hotkeys, lastcapture
from core.config import cfg_load, cfg_save
from core.engine import (
    check_deps, get_outputs, notify_send, set_outputs_listener, snapshot_qt_screens, portal_stream_label, audio_server,
    get_audio_sources, get_audio_monitors, do_screenshot,
    Recorder, CancelledError, PICTURES_DIR, VIDEOS_DIR, MUSIC_DIR,
    SS_FMTS, REC_FMTS, AUDIO_FMTS, CODECS, CODEC_CONTAINERS, AUDIO_BITRATES, is_pipewire,
    QUALITIES, RESOLUTION_LABELS, get_available_encoders, deps_install_hint,
)
from core.i18n import T
from core.sysmon import CpuMeter
from core.paths import ICON_PATH
from ui import AboutDialog, SettingsDialog
from ui.alerts import capture_busy
from ui import screenfit
from ui.flow import FlowLayout
from ui.icons import DANGER_COLOR, themed_icon
from ui.preview import PreviewDialog
from ui.widgets import Badge, StatusMessage, inline_icon_button, make_card

# Tamaño de la ventana (mínimo y por defecto al volver de grabar). Son los valores
# «ideales»: ui/screenfit los recorta si la pantalla es más pequeña, y el contenido de
# cada pestaña va en un área con desplazamiento, así que la ventana puede encogerse.
_MIN_SIZE = (380, 300)
_DEFAULT_SIZE = (540, 480)

# Barra superior: botones planos con esquinas suaves y separadores «en blanco»
# (un hueco en lugar de la línea gris vertical, para aligerar la interfaz).
_TOOLBAR_QSS = (
    "QToolBar { spacing: 2px; padding: 3px 8px; border: none;"
    " border-bottom: 1px solid rgba(128,128,128,45); }"
    "QToolBar::separator { background: transparent; width: 1px; margin: 0 7px; }"
    "QToolButton { border: none; border-radius: 6px; padding: 4px; background: transparent; }"
    "QToolButton:hover { background: rgba(128,128,128,45); }"
    "QToolButton:pressed { background: rgba(128,128,128,80); }"
    # Acción destructiva: se distingue por color al pasar el ratón
    "QToolButton#danger:hover { background: rgba(217,54,62,55); }"
    "QToolButton#danger:pressed { background: rgba(217,54,62,95); }"
)
_DANGER_COLOR = DANGER_COLOR

def _label_w():
    """Ancho común de las etiquetas de formulario (alinea los selectores)."""
    return 96 if screenfit.compact() else 110

TIMER_OPTIONS = [("0 s", 0), ("3 s", 3), ("5 s", 5), ("10 s", 10), ("15 s", 15), ("30 s", 30)]

# Calidades de audio disponibles (código, clave de traducción)
_AUDIO_QUALITIES = [
    ("medium",    "aq_medium"),     # 128 kbps
    ("high",      "aq_high"),       # 192 kbps
    ("very_high", "aq_very_high"),  # 320 kbps
]

# Claves de calidad = presets de resolución (720p ... 8K)
_QUALITY_KEYS   = QUALITIES
_QUALITY_LABELS = [RESOLUTION_LABELS[k] for k in QUALITIES]


class SnapWayQt(QMainWindow):
    # Resultados de consultas lentas hechas en hilos (la interfaz no las espera)
    _outputs_ready      = Signal(list)
    _audio_devs_ready   = Signal(list, str, str)
    _encoders_ready     = Signal(object)
    _backend_ready      = Signal(object)
    _portal_sel_ready   = Signal(list)

    def __init__(self, env_overrides=None):
        super().__init__()
        self._cfg = cfg_load()
        # Ajustes de SNAPWAY_* (terminal): se superponen a la config sin guardarse nunca.
        # `_env` = los de quien lanzó SnapWay; `_cmd_env` = los de la orden en curso
        # (snapway --record reenviado desde otra terminal).
        self._env = dict(env_overrides or {})
        self._cmd_env = {}
        self._cap_cfg = {}            # config efectiva de la captura en curso
        self._run_cfg = {}            # config efectiva de la grabación en curso
        self._pending_run_cfg = None
        self._recorder = Recorder()
        self._rec_elapsed = 0
        self._rec_timer = None
        self._mic_muted = False
        self._rec_start_mono = 0.0
        self._rec_portal_wait = False
        self._rec_paused_at = None
        self._rec_paused_total = 0.0
        self._rec_resume_t0 = None
        self._rec_frozen = False      # parando/descartando: el cronómetro queda congelado
        self._ss_outputs = []
        self._rec_outputs = []
        self._capturing = False       # captura en curso (evita lanzar dos a la vez)
        self._capture_mode = None     # 'screen' | 'area' | 'window' | None (= el de la pestaña)
        self._cap_lock = capturelock.CaptureLock()   # una sola captura a la vez (entre procesos)
        self._cd_for_capture = False  # la cuenta atrás en marcha es de una captura (no de grabar)
        self._busy_box = None

        # Etiquetas de compatibilidad (se crean antes de _setup_ui)
        self._compat_label = QLabel()
        self._compat_label.setVisible(False)

        lang = {**self._cfg, **self._env}.get("lang", "auto")     # SNAPWAY_LANG manda
        T.setup(None if lang == "auto" else lang)

        self.setWindowTitle("SnapWay")
        self.setMinimumSize(*screenfit.fit(*_MIN_SIZE))
        self.setWindowIcon(QIcon(ICON_PATH))

        self._outputs_loading = False
        self._outputs_ready.connect(self._apply_outputs)
        set_outputs_listener(self._outputs_ready.emit)
        self._audio_devs_ready.connect(self._apply_audio_devices)
        self._encoders_ready.connect(self._apply_encoders)
        self._backend_ready.connect(self._apply_pw_status)
        self._portal_sel_ready.connect(self._apply_portal_selectable)

        self._setup_ui()
        self.resize(*screenfit.fit(*_DEFAULT_SIZE))     # nunca más grande que la pantalla
        self._setup_hotkeys()
        self._watch_monitors()
        # Estado de una captura hecha por línea de órdenes (guardada, pendiente…)
        self._last_capture_key = None
        self._last_capture_timer = QTimer(self)
        self._last_capture_timer.setInterval(700)
        self._last_capture_timer.timeout.connect(self._check_last_capture)
        QTimer.singleShot(0, self._check_last_capture)
        # Las comprobaciones de dependencias van tras mostrar la ventana, no antes
        QTimer.singleShot(0, self._startup_checks)

    def _startup_checks(self):
        missing = check_deps()
        if missing:
            self._warn_missing(missing)
        # PipeWire solo es imprescindible para grabar vía portal (GNOME/KDE);
        # en wlroots y X11 el vídeo no lo usa y el audio funciona también con PulseAudio.
        if compat.capture_method() == "portal" and not is_pipewire():
            self._warn_no_pipewire()

    def _warn_no_pipewire(self):
        QMessageBox.information(self, T.t("warn_no_pw_title"), T.t("warn_no_pw_body"))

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
        self._tab_widget.setDocumentMode(True)       # sin marco pesado alrededor de la página
        self._tab_screenshot = self._create_tab_screenshot()
        self._tab_recording  = self._create_tab_recording()
        self._tab_widget.addTab(self._scrollable(self._tab_screenshot),
                                themed_icon("camera-photo"), T.t("tab_screenshot"))
        self._tab_widget.addTab(self._scrollable(self._tab_recording),
                                themed_icon("media-record"), T.t("tab_record"))
        layout.addWidget(self._tab_widget, 1)

        # Barra de estado estructurada: mensaje (pulsable si apunta a un archivo) a la
        # izquierda e indicador del backend de audio, en pastilla, a la derecha.
        self._status_bar = QStatusBar()
        self._status_bar.setSizeGripEnabled(False)
        self._status_bar.setStyleSheet(
            "QStatusBar { border-top: 1px solid rgba(128,128,128,45); }"
            "QStatusBar::item { border: none; }")
        self.setStatusBar(self._status_bar)
        self._status_path = None
        self._status_msg = StatusMessage()
        self._status_msg.activated.connect(self._on_status_clicked)
        self._status_bar.addWidget(self._status_msg, 1)
        self._status(T.t("ready"))

        self._backend_badge = Badge("audio-card", "", min_text="PipeWire")
        self._status_bar.addPermanentWidget(self._backend_badge)
        self._update_pw_status()
        self._load_outputs()

    @staticmethod
    def _scrollable(page):
        """Página dentro de un área con desplazamiento: en pantallas o ventanas pequeñas
        el contenido se recorre en vez de quedar cortado (y no fija un mínimo enorme)."""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        area.setWidget(page)
        return area

    @staticmethod
    def _page_layout(widget):
        """Layout vertical de una pestaña; márgenes y espacios más justos en pantallas pequeñas."""
        layout = QVBoxLayout(widget)
        if screenfit.compact():
            layout.setContentsMargins(8, 6, 8, 4)
            layout.setSpacing(5)
        else:
            layout.setContentsMargins(12, 10, 12, 8)
            layout.setSpacing(8)
        return layout

    def _update_pw_status(self):
        """Detecta el servidor de audio en un hilo (lanza pgrep/wpctl/pactl)."""
        self._backend_badge.setText("…")
        threading.Thread(target=lambda: self._backend_ready.emit(audio_server()),
                         daemon=True).start()

    @Slot(object)
    def _apply_pw_status(self, server):
        if server:
            self._backend_badge.set_icon("audio-card", "#3fa66b")
            self._backend_badge.setText(server)
            self._backend_badge.setHot(False)
            self._backend_badge.setToolTip(T.t("audio_server_tip", s=server))
        else:
            self._backend_badge.set_icon("dialog-warning", "#e08a00")
            self._backend_badge.setText(T.t("audio_server_none"))
            self._backend_badge.setHot(True)
            self._backend_badge.setToolTip(T.t("audio_server_none"))

    def _create_toolbar(self):
        tb = self._toolbar = QToolBar("Principal")
        tb.setMovable(False)
        tb.setIconSize(QSize(20, 20))
        tb.setStyleSheet(_TOOLBAR_QSS)

        # Grupo 1 · acciones principales (la captura se oculta mientras se graba)
        self._cap_action = QAction(themed_icon("camera-photo"), T.t("btn_capture"), self)
        self._cap_action.triggered.connect(self._on_cap_clicked)
        tb.addAction(self._cap_action)

        # Grabar ↔ Detener
        self._rec_action = QAction(themed_icon("media-record"), T.t("btn_record"), self)
        self._rec_action.triggered.connect(self._on_rec_toggle)
        tb.addAction(self._rec_action)

        # Pausar/Reanudar (solo durante la grabación)
        self._pause_action = QAction(themed_icon("media-playback-pause"), T.t("mon_pause_btn"), self)
        self._pause_action.setToolTip(T.t("mon_pause_btn"))
        self._pause_action.triggered.connect(self._toolbar_pause_resume)
        self._pause_action.setVisible(False)
        tb.addAction(self._pause_action)

        # Abrir la carpeta de destino (solo durante la grabación)
        self._folder_action = QAction(themed_icon("folder-open"), T.t("mon_open_folder"), self)
        self._folder_action.setToolTip(T.t("mon_open_folder"))
        self._folder_action.triggered.connect(self._toolbar_open_folder)
        self._folder_action.setVisible(False)
        tb.addAction(self._folder_action)

        tb.addSeparator()

        # Grupo 2 · audio: listar dispositivos (reposo) / silenciar (grabando)
        self._mic_action = QAction(themed_icon("audio-input-microphone"), T.t("audio_list"), self)
        self._mic_action.setToolTip(T.t("audio_list_tip"))
        self._mic_action.triggered.connect(self._toolbar_mic_clicked)
        tb.addAction(self._mic_action)

        tb.addSeparator()

        # Grupo 3 · retardo (reposo) / métricas en vivo (grabando)
        self._delay_lbl_widget = QLabel(T.t("lbl_retardo"))
        self._delay_lbl_widget.setStyleSheet("color: palette(windowText); font-size: 11px;")
        self._delay_lbl_action = tb.addWidget(self._delay_lbl_widget)

        self._toolbar_delay_combo = QComboBox()
        self._toolbar_delay_combo.setFixedWidth(72)
        self._toolbar_delay_combo.setToolTip(T.t("delay_tip"))
        for lbl, secs in TIMER_OPTIONS:
            self._toolbar_delay_combo.addItem(lbl, secs)
        self._toolbar_delay_combo.setCurrentIndex(0)
        self._delay_combo_action = tb.addWidget(self._toolbar_delay_combo)

        # Cronómetro: texto grande propio, con aire a ambos lados
        self._toolbar_timer_lbl = QLabel("00:00")
        self._toolbar_timer_lbl.setStyleSheet(self._TIMER_CSS % "#cc2222")
        self._toolbar_timer_lbl.setAlignment(Qt.AlignVCenter | Qt.AlignHCenter)
        self._toolbar_timer_action = tb.addWidget(self._toolbar_timer_lbl)
        self._toolbar_timer_action.setVisible(False)

        # CPU en vivo: pastilla con icono propio, separada del cronómetro
        self._cpu_meter = CpuMeter()
        self._cpu_badge = Badge("cpu", "--%", min_text="100%")
        self._cpu_badge.setToolTip(T.t("mon_cpu_tip"))
        self._toolbar_cpu_action = tb.addWidget(self._cpu_badge)
        self._toolbar_cpu_action.setVisible(False)


        # Empuja lo que sigue al borde derecho
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        tb.addWidget(spacer)

        # Acción destructiva: aislada a la derecha, lejos de pausa/parar, y en rojo
        self._discard_action = QAction(
            themed_icon("edit-delete", color=_DANGER_COLOR), T.t("mon_discard"), self)
        self._discard_action.setToolTip(T.t("mon_discard_tip"))
        self._discard_action.triggered.connect(self._toolbar_discard)
        self._discard_action.setVisible(False)
        tb.addAction(self._discard_action)
        btn = tb.widgetForAction(self._discard_action)
        if btn is not None:
            btn.setObjectName("danger")
        self._discard_sep = tb.addSeparator()
        self._discard_sep.setVisible(False)

        # Grupo final · ajustes e información
        config_action = QAction(themed_icon("preferences-system"), T.t("settings_title"), self)
        config_action.setToolTip(T.t("prefs_tip"))
        config_action.triggered.connect(self._open_config)
        tb.addAction(config_action)

        about_action = QAction(themed_icon("help-about"), T.t("menu_about"), self)
        about_action.triggered.connect(self._show_about)
        tb.addAction(about_action)

    #Configuración general ─────────────────────────────────
    def _open_config(self):
        dlg = SettingsDialog(self, self._cfg)
        accepted = dlg.exec()
        if dlg.codecs_refreshed:                  # se volvió a detectar ffmpeg: refrescar selectores
            self._apply_encoders(get_available_encoders())
        if accepted:
            lang_old = self._cfg.get("lang", "auto")
            self._cfg = dlg.result_cfg
            cfg_save(self._cfg)
            self._apply_hotkeys()
            if self._cfg.get("lang", "auto") != lang_old:
                QMessageBox.information(
                    self, T.t("settings_title"), T.t("lang_restart_msg"))
                # Replace this process so the entire UI is reconstructed in the new language.
                os.execv(sys.executable, [sys.executable] + sys.argv)

    #Tab: Captura de pantalla ──────────────────────────────
    def _create_tab_screenshot(self):
        widget = QWidget()
        layout = self._page_layout(widget)

        # Tarjeta 1 · modo de captura + monitor (agrupados: un solo bloque visual)
        mode_card, mode_lay = make_card(T.t("sec_capture_mode"))
        radios = FlowLayout(h_spacing=20)        # en ventanas estrechas pasa a otra línea
        self._ss_mode_group = QButtonGroup(self)
        self._ss_screen_radio = QRadioButton(T.t("mode_screen"))
        self._ss_area_radio   = QRadioButton(T.t("mode_area"))
        self._ss_window_radio = QRadioButton(T.t("mode_window"))
        self._ss_window_radio.setToolTip(T.t("mode_window_tip"))
        self._ss_window_radio.setVisible(compat.window_capture_backend() is not None)
        self._ss_screen_radio.setChecked(True)
        self._ss_mode_group.addButton(self._ss_screen_radio, 0)
        self._ss_mode_group.addButton(self._ss_area_radio,   1)
        self._ss_mode_group.addButton(self._ss_window_radio, 2)
        self._ss_mode_group.buttonToggled.connect(self._on_ss_mode_changed)
        radios.addWidget(self._ss_screen_radio)
        radios.addWidget(self._ss_area_radio)
        radios.addWidget(self._ss_window_radio)
        mode_lay.addLayout(radios)

        self._ss_monitor_frame = QWidget()
        mon_layout = QHBoxLayout(self._ss_monitor_frame)
        mon_layout.setContentsMargins(0, 0, 0, 0)
        mon_layout.setSpacing(4)
        mon_lbl = QLabel(T.t("lbl_monitor"))
        mon_lbl.setMinimumWidth(_label_w())
        mon_layout.addWidget(mon_lbl)
        self._ss_mon_combo = QComboBox()
        self._ss_mon_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        mon_layout.addWidget(self._ss_mon_combo, 1)
        # El botón de actualizar vive pegado al selector, con su misma altura
        mon_layout.addWidget(inline_icon_button(
            "view-refresh", T.t("refresh_rec_mon_tip"),
            self._ss_mon_combo.sizeHint().height(),
            lambda: self._refresh_ss_outputs(True)))
        mode_lay.addWidget(self._ss_monitor_frame)
        layout.addWidget(mode_card)

        # Tarjeta 2 · formato de imagen
        fmt_card, fmt_lay = make_card(T.t("sec_image_format"))
        fmt_row = QHBoxLayout()
        fmt_row.setSpacing(4)
        fmt_lbl = QLabel(T.t("fmt_label"))
        fmt_lbl.setMinimumWidth(_label_w())
        fmt_row.addWidget(fmt_lbl)
        self._ss_fmt_combo = QComboBox()
        saved_fmt = self._cfg.get("ss_fmt", "png")
        for fmt in SS_FMTS:
            self._ss_fmt_combo.addItem(fmt.upper(), fmt)
        idx = self._ss_fmt_combo.findData(saved_fmt)
        if idx >= 0:
            self._ss_fmt_combo.setCurrentIndex(idx)
        self._ss_fmt_combo.currentIndexChanged.connect(self._on_ss_fmt_changed)
        fmt_row.addWidget(self._ss_fmt_combo, 1)
        # Hueco del ancho del botón de actualizar: los selectores quedan alineados
        fmt_row.addSpacing(self._ss_mon_combo.sizeHint().height() + 4)
        fmt_lay.addLayout(fmt_row)
        layout.addWidget(fmt_card)

        layout.addStretch()
        return widget

    def _on_ss_fmt_changed(self, _index):
        """Guarda el formato de captura cuando el usuario cambia la selección."""
        fmt = self._ss_fmt_combo.currentData()
        if fmt:
            self._save_cfg("ss_fmt", fmt)

    def _watch_monitors(self):
        """Mantiene la lista al día: avisos de Qt al conectar/quitar/cambiar pantallas
        (con un pequeño retardo para agrupar ráfagas) y una consulta periódica de respaldo."""
        self._mon_debounce = QTimer(self)
        self._mon_debounce.setSingleShot(True)
        self._mon_debounce.setInterval(500)
        self._mon_debounce.timeout.connect(self._on_monitors_changed)
        app = QGuiApplication.instance()
        app.screenAdded.connect(self._watch_screen)
        app.screenRemoved.connect(lambda *_: self._mon_debounce.start())
        for scr in app.screens():
            self._watch_screen(scr, refresh=False)
        self._mon_poll = QTimer(self)
        self._mon_poll.setInterval(30000)
        self._mon_poll.timeout.connect(
            lambda: threading.Thread(target=get_outputs, daemon=True).start())
        self._mon_poll.start()

    def _watch_screen(self, scr, refresh=True):
        scr.geometryChanged.connect(lambda *_: self._mon_debounce.start())
        if refresh:
            self._mon_debounce.start()

    def _on_monitors_changed(self):
        snapshot_qt_screens()
        self._load_outputs(True)

    def _refresh_ss_outputs(self, force=False):
        self._load_outputs(force)

    def _load_outputs(self, force=False):
        """Detecta los monitores en un hilo y rellena los dos selectores al terminar."""
        if self._outputs_loading and not force:
            return
        self._outputs_loading = True
        for combo in (self._ss_mon_combo, getattr(self, "_rec_mon_combo", None)):
            if combo is not None and combo.count() == 0:
                combo.addItem(T.t("mon_detecting"))

        def work():
            try:
                outs = get_outputs(force)
            except Exception:
                outs = []
            self._outputs_ready.emit(list(outs))

        threading.Thread(target=work, daemon=True).start()

    @Slot(list)
    def _apply_outputs(self, outs):
        self._outputs_loading = False
        self._ss_outputs = self._rec_outputs = outs
        for combo in (self._ss_mon_combo, self._rec_mon_combo):
            prev = combo.currentData()
            combo.clear()
            if outs:
                for name, info in outs:
                    combo.addItem(f"{name}   {info}", name)
                idx = combo.findData(prev) if prev else -1
                if idx < 0:
                    idx = self._current_mon_idx(outs)
                if idx < combo.count():
                    combo.setCurrentIndex(idx)
            else:
                combo.addItem(T.t("mon_none"))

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
        self._ss_monitor_frame.setEnabled(
            self._ss_mode_group.id(btn) == 0 or compat.capture_method() == "portal")

    # Tab: Grabación
    def _create_tab_recording(self):
        widget = QWidget()
        layout = self._page_layout(widget)

        layout.addWidget(self._create_rec_kind_card())

        # Opciones de captura: una sola tarjeta, sin línea separadora aparte
        layout.addWidget(self._create_rec_capture_options())

        # Sub-pestañas: Vídeo / Audio
        self._rec_subtabs = QTabWidget()
        self._rec_subtabs.setTabPosition(QTabWidget.North)
        self._rec_subtabs.setDocumentMode(True)
        self._rec_subtabs.addTab(self._create_rec_subtab_video(), T.t("tab_video_sub"))
        self._rec_subtabs.addTab(self._create_rec_subtab_audio(), T.t("tab_audio_sub"))
        layout.addWidget(self._rec_subtabs, 1)

        self._check_codec_fmt_compat()
        self._apply_rec_kind()
        return widget

    # Tipo de grabación: vídeo (con audio opcional) o solo audio
    def _create_rec_kind_card(self):
        card, lay = make_card(T.t("sec_rec_kind"), spacing=6)
        row = FlowLayout(h_spacing=20)
        self._rec_kind_group = QButtonGroup(self)
        self._rec_kind_video = QRadioButton(T.t("rec_kind_video"))
        self._rec_kind_audio = QRadioButton(T.t("rec_kind_audio"))
        self._rec_kind_audio.setToolTip(T.t("rec_kind_audio_tip"))
        audio = self._cfg.get("rec_kind", "video") == "audio"
        self._rec_kind_video.setChecked(not audio)
        self._rec_kind_audio.setChecked(audio)
        self._rec_kind_group.addButton(self._rec_kind_video, 0)
        self._rec_kind_group.addButton(self._rec_kind_audio, 1)
        self._rec_kind_group.buttonToggled.connect(self._on_rec_kind_changed)
        row.addWidget(self._rec_kind_video)
        row.addWidget(self._rec_kind_audio)
        lay.addLayout(row)
        return card

    def _on_rec_kind_changed(self, btn, checked):
        if not checked:
            return
        self._save_cfg("rec_kind", "audio" if btn is self._rec_kind_audio else "video")
        self._apply_rec_kind()

    def _apply_rec_kind(self):
        """Muestra solo lo que sirve al tipo elegido: en «solo audio» no hay modo, monitor,
        fotogramas ni pestaña de vídeo, y el audio queda siempre activado."""
        audio = self._cfg.get("rec_kind", "video") == "audio"
        portal = compat.capture_method() == "portal"
        self._rec_mode_lbl.setVisible(not audio)
        self._rec_mode_frame.setVisible(not audio)
        self._rec_monitor_frame.setVisible(not audio and not portal)
        self._rec_mon_lbl.setVisible(not audio and not portal)
        self._rec_no_damage_cb.setVisible(not audio)

        edit = self._rec_dest_edit
        edit.blockSignals(True)
        edit.setText(self._cfg.get(self._rec_dest_key(), ""))
        edit.setPlaceholderText(MUSIC_DIR if audio else VIDEOS_DIR)
        edit.setToolTip(T.t("dest_tip_audio") if audio else T.t("dest_tip_video"))
        edit.blockSignals(False)

        self._rec_subtabs.setTabVisible(0, not audio)
        if audio:
            self._rec_subtabs.setCurrentIndex(1)
        cb = self._audio_enable_cb
        cb.blockSignals(True)
        cb.setChecked(True if audio else bool(self._cfg.get("audio", False)))
        cb.setEnabled(not audio)
        cb.blockSignals(False)
        self._set_audio_controls(True if audio else bool(self._cfg.get("audio", False)))
        self._audio_fmt_lbl.setVisible(audio)
        self._audio_fmt_combo.setVisible(audio)
        self._audio_quality_note.setText(self._audio_bitrate_note())

    def _rec_dest_key(self):
        return "audio_save_dir" if self._cfg.get("rec_kind", "video") == "audio" else "rec_save_dir"

    # Opciones de captura de la grabación (modo, monitor, destino, límites…)
    def _create_rec_capture_options(self):
        card, card_lay = make_card(T.t("sec_rec_source"), spacing=6)
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        grid.setColumnMinimumWidth(0, _label_w())
        grid.setColumnStretch(1, 1)
        card_lay.addLayout(grid)

        # Modo
        self._rec_mode_lbl = QLabel(T.t("lbl_mode"))
        grid.addWidget(self._rec_mode_lbl, 0, 0, Qt.AlignVCenter)
        mode_row = FlowLayout(h_spacing=18)      # en ventanas estrechas pasa a otra línea
        self._rec_mode_group = QButtonGroup(self)
        self._rec_screen_radio = QRadioButton(T.t("mode_screen"))
        self._rec_area_radio   = QRadioButton(T.t("mode_area"))
        self._rec_screen_radio.setChecked(True)
        self._rec_mode_group.addButton(self._rec_screen_radio, 0)
        self._rec_mode_group.addButton(self._rec_area_radio,   1)
        self._rec_window_radio = QRadioButton(T.t("mode_window"))
        self._rec_window_radio.setToolTip(T.t("mode_window_tip"))
        self._rec_window_radio.setVisible(compat.window_capture_backend() is not None)
        self._rec_mode_group.addButton(self._rec_window_radio, 3)
        # 3.er modo: diálogo del sistema tal cual (solo si hay portal en Wayland)
        self._rec_portal_radio = QRadioButton(T.t("mode_portal"))
        self._rec_portal_radio.setToolTip(T.t("mode_portal_tip"))
        self._rec_mode_group.addButton(self._rec_portal_radio, 2)
        # Solo en sesiones portal (GNOME/KDE/COSMIC): los portales de los WM sueltos no
        # tienen diálogo de selección, así que ahí la opción no se ofrece.
        self._rec_portal_radio.setVisible(compat.capture_method() == "portal")
        threading.Thread(target=lambda: self._portal_sel_ready.emit(compat.portal_missing()),
                         daemon=True).start()
        self._rec_mode_group.buttonToggled.connect(self._on_rec_mode_changed)
        mode_row.addWidget(self._rec_screen_radio)
        mode_row.addWidget(self._rec_area_radio)
        mode_row.addWidget(self._rec_window_radio)
        mode_row.addWidget(self._rec_portal_radio)
        self._rec_mode_frame = QWidget()
        self._rec_mode_frame.setLayout(mode_row)
        grid.addWidget(self._rec_mode_frame, 0, 1)

        # Monitor (selector + botón de actualizar pegado)
        self._rec_mon_lbl = QLabel(T.t("lbl_monitor"))
        grid.addWidget(self._rec_mon_lbl, 1, 0, Qt.AlignVCenter)
        self._rec_mon_combo = QComboBox()
        self._rec_mon_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        mon_row = QHBoxLayout()
        mon_row.setContentsMargins(0, 0, 0, 0)
        mon_row.setSpacing(4)
        mon_row.addWidget(self._rec_mon_combo, 1)
        mon_row.addWidget(inline_icon_button(
            "view-refresh", T.t("refresh_rec_mon_tip"),
            self._rec_mon_combo.sizeHint().height(),
            lambda: self._refresh_rec_outputs(True)))
        self._rec_monitor_frame = QWidget()
        self._rec_monitor_frame.setLayout(mon_row)
        grid.addWidget(self._rec_monitor_frame, 1, 1)

        # Sesión solo-portal (KDE/GNOME Wayland): grabar un monitor o un área sin el
        # diálogo del sistema no es posible desde una app normal, así que la grabación
        # ofrece únicamente «Usar el portal». (Las capturas sí usan monitor/área propios.)
        if compat.capture_method() == "portal":
            self._rec_screen_radio.setVisible(False)
            self._rec_area_radio.setVisible(False)
            self._rec_window_radio.setVisible(False)
            self._rec_portal_radio.setVisible(True)
            self._rec_portal_radio.setChecked(True)
            self._rec_monitor_frame.setVisible(False)
            self._rec_mon_lbl.setVisible(False)

        # Carpeta de destino personalizada
        grid.addWidget(QLabel(T.t("rec_dest_folder")), 2, 0, Qt.AlignVCenter)
        dest_row = QHBoxLayout()
        dest_row.setSpacing(4)
        self._rec_dest_edit = QLineEdit()
        self._rec_dest_edit.setPlaceholderText(VIDEOS_DIR)
        self._rec_dest_edit.setText(self._cfg.get(self._rec_dest_key(), ""))
        self._rec_dest_edit.setToolTip(T.t("dest_tip_video"))
        self._rec_dest_edit.textChanged.connect(lambda t: self._save_cfg(self._rec_dest_key(), t.strip()))
        dest_row.addWidget(self._rec_dest_edit, 1)
        dest_row.addWidget(inline_icon_button(
            "document-open", T.t("pick_dest_folder"),
            self._rec_dest_edit.sizeHint().height(), self._on_pick_rec_dest))
        grid.addLayout(dest_row, 2, 1)

        # Límite de duración (auto-stop)
        grid.addWidget(QLabel(T.t("rec_max_duration")), 3, 0, Qt.AlignVCenter)
        dur_row = QHBoxLayout()
        self._rec_max_dur_spin = QSpinBox()
        self._rec_max_dur_spin.setRange(0, 600)
        self._rec_max_dur_spin.setSuffix(" min")
        self._rec_max_dur_spin.setSpecialValueText(T.t("rec_no_limit"))
        self._rec_max_dur_spin.setValue(int(self._cfg.get("rec_max_duration", 0)))
        self._rec_max_dur_spin.setToolTip(T.t("rec_max_duration_tip"))
        self._rec_max_dur_spin.valueChanged.connect(lambda v: self._save_cfg("rec_max_duration", v))
        dur_row.addWidget(self._rec_max_dur_spin)
        dur_row.addStretch()
        grid.addLayout(dur_row, 3, 1)

        # Fotograma constante (en su propia fila: no ensancha la ventana)
        self._rec_no_damage_cb = QCheckBox(T.t("rec_constant_fps"))
        self._rec_no_damage_cb.setToolTip(T.t("rec_constant_fps_tip"))
        self._rec_no_damage_cb.setEnabled(compat.capture_method() == "wlroots")
        self._rec_no_damage_cb.setChecked(bool(self._cfg.get("rec_no_damage", False)))
        self._rec_no_damage_cb.toggled.connect(lambda v: self._save_cfg("rec_no_damage", v))
        if screenfit.compact():       # pantalla pequeña: usa también la columna de etiquetas
            grid.addWidget(self._rec_no_damage_cb, 4, 0, 1, 2)
        else:
            grid.addWidget(self._rec_no_damage_cb, 4, 1)

        return card

    @Slot(list)
    def _apply_portal_selectable(self, missing):
        if compat.capture_method() == "portal":      # en sesión portal ya va forzado
            return
        self._rec_portal_radio.setEnabled(not missing)
        if missing:
            self._rec_portal_radio.setToolTip(
                T.t("portal_missing_tip", m=", ".join(missing), h=compat.missing_dependencies()[1]))

    def _on_pick_rec_dest(self):
        audio = self._cfg.get("rec_kind", "video") == "audio"
        start_dir = self._rec_dest_edit.text().strip() or (MUSIC_DIR if audio else VIDEOS_DIR)
        chosen = QFileDialog.getExistingDirectory(self, T.t("pick_dest_folder"), start_dir)
        if chosen:
            self._rec_dest_edit.setText(chosen)

    # Sub-pestaña: Vídeo
    def _create_rec_subtab_video(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(4, 12, 4, 4)
        layout.setSpacing(8)

        vg = QGridLayout()
        vg.setHorizontalSpacing(8)
        vg.setVerticalSpacing(8)
        vg.setColumnMinimumWidth(0, _label_w())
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

        # FPS — un único selector; «Personalizado…» muestra el campo numérico
        vg.addWidget(QLabel(T.t("fps_label")), 3, 0, Qt.AlignVCenter)
        fps_hbox = QHBoxLayout()
        fps_hbox.setSpacing(8)
        self._fps_preset_combo = QComboBox()
        self._fps_preset_values = (24, 30, 60)
        for v in self._fps_preset_values:
            self._fps_preset_combo.addItem(f"{v} fps", v)
        self._fps_preset_combo.addItem(T.t("fps_custom"), -1)
        self._fps_preset_combo.setToolTip(T.t("fps_tip"))
        fps_hbox.addWidget(self._fps_preset_combo)

        self._fps_spin = QSpinBox()
        self._fps_spin.setRange(1, 120)
        self._fps_spin.setSuffix(" fps")
        self._fps_spin.setFixedWidth(90)
        saved_fps = int(self._cfg.get("rec_fps", 30))
        self._fps_spin.setValue(saved_fps)
        fps_hbox.addWidget(self._fps_spin)
        fps_hbox.addStretch()
        vg.addLayout(fps_hbox, 3, 1)

        p_idx = self._fps_preset_combo.findData(saved_fps)
        self._fps_preset_combo.setCurrentIndex(
            p_idx if p_idx >= 0 else self._fps_preset_combo.count() - 1)
        self._fps_spin.setVisible(p_idx < 0)
        self._fps_preset_combo.currentIndexChanged.connect(self._on_fps_preset_changed)
        self._fps_spin.valueChanged.connect(self._on_fps_spin_changed)

        # Aviso de compatibilidad codec/formato
        self._compat_label.setStyleSheet("color: orange;")
        vg.addWidget(self._compat_label, 4, 0, 1, 2)
        self._compat_label.setVisible(False)

        # Resultado de la detección de codecs (ffmpeg -encoders)
        self._codec_info_label = QLabel("")
        self._codec_info_label.setWordWrap(True)
        self._codec_info_label.setStyleSheet("color: gray; font-style: italic;")
        vg.addWidget(self._codec_info_label, 5, 0, 1, 2)

        layout.addStretch()

        # Codecs realmente disponibles (`ffmpeg -encoders`): se consulta en un hilo.
        # Hasta entonces se listan todos los compatibles con el formato.
        self._available_codecs = None
        self._avail_audio_fmts = None
        self._populate_codec_combo(preferred=self._cfg.get("rec_codec", "libx264"))
        threading.Thread(target=lambda: self._encoders_ready.emit(get_available_encoders()),
                         daemon=True).start()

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

    @Slot(object)
    def _apply_encoders(self, available):
        """Llegó la detección de ffmpeg: se filtran contenedores, codecs y formatos de audio."""
        self._available_codecs = available
        self._avail_audio_fmts = codecs.audio_formats()
        self._populate_rec_fmt_combo()
        self._populate_codec_combo(preferred=self._cfg.get("rec_codec", "libx264"))
        self._populate_audio_fmt_combo()
        self._update_codec_info()

    def _populate_rec_fmt_combo(self):
        cb = self._rec_fmt_combo
        fmts = codecs.containers(REC_FMTS) or list(REC_FMTS)
        saved = self._cfg.get("rec_fmt", "mp4")
        cb.blockSignals(True)
        cb.clear()
        for fmt in fmts:
            cb.addItem(fmt.upper(), fmt)
        idx = cb.findData(saved)
        cb.setCurrentIndex(max(idx, 0))
        cb.blockSignals(False)
        if cb.currentData() and cb.currentData() != saved:
            self._save_cfg("rec_fmt", cb.currentData())

    def _update_codec_info(self):
        rep = codecs.report()
        if not rep["known"]:
            self._codec_info_label.setText(T.t("codecs_no_ffmpeg"))
            return
        real = [c for c in CODECS if c != "copy"]
        ok = [c for c in real if c in (self._available_codecs or ())]
        self._codec_info_label.setText(
            T.t("codecs_detected", v=rep["version"] or "?", n=len(ok), m=len(real)))
        missing = [c for c in real if c not in ok]
        self._codec_info_label.setToolTip(
            T.t("codecs_missing_tip", c=", ".join(missing)) if missing else "")

    def _populate_audio_fmt_combo(self):
        cb = self._audio_fmt_combo
        fmts = self._avail_audio_fmts or list(AUDIO_FMTS)
        saved = self._cfg.get("audio_fmt", "mp3")
        cb.blockSignals(True)
        cb.clear()
        for fmt in fmts:
            cb.addItem(f"{fmt.upper()}  ·  {codecs.AUDIO_FORMATS[fmt][0]}", fmt)
        idx = cb.findData(saved)
        cb.setCurrentIndex(max(idx, 0))
        cb.blockSignals(False)
        if cb.currentData() and cb.currentData() != saved:
            self._save_cfg("audio_fmt", cb.currentData())
        self._audio_quality_note.setText(self._audio_bitrate_note())

    def _on_audio_fmt_changed(self, _index):
        fmt = self._audio_fmt_combo.currentData()
        if fmt:
            self._save_cfg("audio_fmt", fmt)
        self._audio_quality_note.setText(self._audio_bitrate_note())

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
        custom = (val == -1)
        self._fps_spin.setVisible(custom)
        if custom:
            val = self._fps_spin.value()
        self._save_cfg("rec_fps", int(val))

    def _on_fps_spin_changed(self, v):
        self._save_cfg("rec_fps", int(v))

    # Sub-pestaña: Audio
    def _create_rec_subtab_audio(self):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(4, 12, 4, 4)
        layout.setSpacing(8)

        ag = QGridLayout()
        ag.setHorizontalSpacing(8)
        ag.setVerticalSpacing(8)
        ag.setColumnMinimumWidth(0, _label_w())
        ag.setColumnStretch(1, 1)
        layout.addLayout(ag)

        # Habilitar audio
        self._audio_enable_cb = QCheckBox(T.t("audio_enable"))
        self._audio_enable_cb.setChecked(self._cfg.get("audio", False))
        self._audio_enable_cb.toggled.connect(self._on_audio_toggle)
        ag.addWidget(self._audio_enable_cb, 0, 0, 1, 2)

        # Tipo de fuente
        ag.addWidget(QLabel(T.t("lbl_source")), 1, 0, Qt.AlignVCenter)
        audio_type_hbox = FlowLayout(h_spacing=14)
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
        ag.addLayout(audio_type_hbox, 1, 1)

        # Dispositivo
        ag.addWidget(QLabel(T.t("audio_device")), 2, 0, Qt.AlignVCenter)
        dev_hbox = QHBoxLayout()
        dev_hbox.setSpacing(4)
        self._audio_dev_combo = QComboBox()
        self._audio_dev_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self._audio_dev_combo.setMinimumContentsLength(12)
        self._audio_dev_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._audio_dev_combo.currentIndexChanged.connect(self._on_audio_dev_changed)
        dev_hbox.addWidget(self._audio_dev_combo, 1)
        self._audio_list_btn = inline_icon_button(
            "view-refresh", "Actualizar la lista de dispositivos",
            self._audio_dev_combo.sizeHint().height(), self._populate_audio_devices)
        dev_hbox.addWidget(self._audio_list_btn)
        ag.addLayout(dev_hbox, 2, 1)

        # Calidad de audio (bitrate) — visible aquí, ya no escondida en Configuración
        ag.addWidget(QLabel(T.t("lbl_audio_bitrate")), 3, 0, Qt.AlignVCenter)
        aq_hbox = FlowLayout(h_spacing=8)          # la nota pasa a otra línea si no cabe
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
        ag.addLayout(aq_hbox, 3, 1)

        # Formato del archivo (solo en «solo audio»)
        self._audio_fmt_lbl = QLabel(T.t("lbl_audio_format"))
        ag.addWidget(self._audio_fmt_lbl, 4, 0, Qt.AlignVCenter)
        self._audio_fmt_combo = QComboBox()
        self._audio_fmt_combo.currentIndexChanged.connect(self._on_audio_fmt_changed)
        ag.addWidget(self._audio_fmt_combo, 4, 1)
        self._populate_audio_fmt_combo()

        # Estado inicial de controles
        audio_enabled = self._cfg.get("audio", False)
        self._audio_dev_combo.setEnabled(audio_enabled)
        self._audio_list_btn.setEnabled(audio_enabled)
        self._audio_type_source.setEnabled(audio_enabled)
        self._audio_type_monitor.setEnabled(audio_enabled)
        self._audio_quality_combo.setEnabled(audio_enabled)

        self._populate_audio_devices(keep_saved=True)
        layout.addStretch()
        return widget

    def _populate_audio_devices(self, keep_saved=False):
        """Lista de dispositivos de la fuente elegida. La consulta (pw-dump / pactl) va en un
        hilo; mientras llega se muestra el valor guardado, sin bloquear la ventana."""
        typ = self._cfg.get("audio_type", "source")
        saved = self._cfg.get("audio_dev", "") if keep_saved else ""
        cb = self._audio_dev_combo
        cb.blockSignals(True)
        cb.clear()
        cb.addItem("Predeterminado del sistema", "")
        if saved:
            cb.addItem(saved, saved)
            cb.setCurrentIndex(1)
        cb.blockSignals(False)

        def work():
            try:
                devs = get_audio_monitors() if typ == "monitor" else get_audio_sources()
            except Exception:
                devs = []
            self._audio_devs_ready.emit(list(devs), typ, saved)

        threading.Thread(target=work, daemon=True).start()

    @Slot(list, str, str)
    def _apply_audio_devices(self, devs, typ, saved):
        if typ != self._cfg.get("audio_type", "source"):
            return                                  # llegó tarde: ya se cambió de fuente
        cb = self._audio_dev_combo
        cb.blockSignals(True)
        cb.clear()
        cb.addItem("Predeterminado del sistema", "")
        for desc, dev_id in devs:
            if dev_id:
                cb.addItem(desc, dev_id)
                cb.setItemData(cb.count() - 1, dev_id, Qt.ToolTipRole)
        idx = cb.findData(saved)
        if saved and idx < 0:                       # dispositivo guardado que ya no aparece
            cb.addItem(f"{saved} (no detectado)", saved)
            idx = cb.count() - 1
        cb.setCurrentIndex(max(idx, 0))
        cb.blockSignals(False)
        self._save_cfg("audio_dev", cb.currentData() or "")

    def _on_audio_dev_changed(self, _index):
        self._save_cfg("audio_dev", self._audio_dev_combo.currentData() or "")

    def _set_audio_dev(self, dev_id):
        cb = self._audio_dev_combo
        idx = cb.findData(dev_id)
        if idx < 0:
            cb.addItem(dev_id, dev_id)
            idx = cb.count() - 1
        cb.setCurrentIndex(idx)

    def _audio_bitrate_note(self):
        code = self._audio_quality_combo.currentData() or "medium"
        bitrate = AUDIO_BITRATES.get(code, "128k")
        if self._cfg.get("rec_kind", "video") == "audio":
            combo = getattr(self, "_audio_fmt_combo", None)      # aún no existe al construir la pestaña
            fmt = (combo.currentData() if combo else None) or self._cfg.get("audio_fmt", "mp3")
            if not codecs.AUDIO_FORMATS.get(fmt, (0, 0, True))[2]:
                return T.t("audio_lossless_note")
            return f"→ {bitrate}  ·  {codecs.AUDIO_FORMATS.get(fmt, ('?',))[0]}"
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
    def _refresh_rec_outputs(self, force=False):
        self._load_outputs(force)

    def _on_rec_mode_changed(self, btn, checked):
        if not checked:
            return
        mid = self._rec_mode_group.id(btn)
        # Monitor: en «pantalla» siempre; en «área» solo con portal (el área se marca sobre él)
        is_screen = (mid == 0) or (mid == 1 and compat.capture_method() == "portal")
        self._rec_monitor_frame.setEnabled(is_screen)
        self._rec_mon_lbl.setEnabled(is_screen)

    def _on_audio_toggle(self, checked):
        self._save_cfg("audio", checked)
        self._set_audio_controls(checked)

    def _set_audio_controls(self, checked):
        self._audio_dev_combo.setEnabled(checked)
        self._audio_list_btn.setEnabled(checked)
        self._audio_type_source.setEnabled(checked)
        self._audio_type_monitor.setEnabled(checked)
        self._audio_quality_combo.setEnabled(checked)

    def _on_audio_type_changed(self, typ):
        self._save_cfg("audio_type", typ)
        self._populate_audio_devices()            # la lista cambia con la fuente

    def _list_audio_devices(self):
        typ = self._cfg.get("audio_type", "source")
        if typ == "source":
            devs  = get_audio_sources()
            title = T.t("audio_inputs")
        else:
            devs  = get_audio_monitors()
            title = T.t("audio_monitors")
        if not devs:
            QMessageBox.information(self, title, T.t("audio_devices_missing"))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dlg_layout = QVBoxLayout(dialog)
        dlg_layout.addWidget(QLabel(T.t("audio_select_device")))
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
                self._set_audio_dev(dev_id)

    _CODEC_TIPS = {
        "libx264": "H.264: el más compatible (navegadores, móviles, TV). CPU moderada.",
        "libx265": "H.265/HEVC: ~40 % más pequeño que H.264 pero usa mucha más CPU;\n"
                   "no recomendado para grabar en vivo a 1080p60 sin un procesador potente.",
        "libvpx-vp9": "VP9: libre de patentes, buena calidad en WebM. CPU alta.",
        "libvpx": "VP8: antiguo y ligero; calidad inferior a VP9.",
        "libtheora": "Theora: formato antiguo, solo para compatibilidad.",
        "av1 (libaom)": "AV1: la mejor compresión, pero la codificación es muy lenta\n"
                        "para grabar en vivo.",
        "copy": "Copia el flujo sin recodificar (solo si el origen ya viene codificado).",
    }

    def _on_codec_changed(self, _index=None):
        codec = self._codec_combo.currentData()
        self._codec_combo.setToolTip(self._CODEC_TIPS.get(codec, ""))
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
        self.capture()

    def capture(self, mode=None):
        """Lanza una captura. mode: 'screen' | 'area' | 'window' | None (el elegido en la pestaña)."""
        if self._recorder.active:
            self._status(T.t("st_busy_recording"))
            return
        # Una sola captura a la vez, también frente a otros procesos (p. ej. una captura
        # por comando con su vista previa abierta): en vez de una segunda, un aviso.
        if self._countdown_active() and not self._cd_for_capture:
            return                        # cuenta atrás de una grabación: no es una captura
        if self._capturing or self._countdown_active() or not self._cap_lock.acquire():
            self._alert_capture_busy()
            return
        self._capture_mode = mode
        self._cap_cfg = self._effective_cfg()
        delay = self._toolbar_delay_combo.currentData()
        if delay > 0:
            self._cd_for_capture = True
            self._start_countdown(delay, self._do_capture)
        else:
            self._do_capture()

    def _alert_capture_busy(self):
        """«SnapWay ya está capturando». Sin bloquear: la captura en marcha sigue su curso."""
        box = self._busy_box
        if box is not None:
            try:
                if box.isVisible():
                    box.raise_()
                    return
            except RuntimeError:          # ya se cerró y Qt lo destruyó
                pass
        self._busy_box = capture_busy(blocking=False)

    def _countdown_active(self):
        timer = getattr(self, "_cd_timer", None)
        return bool(timer and timer.isActive())

    def _start_countdown(self, seconds, callback):
        self._cd_dialog = QDialog(self)
        self._cd_dialog.setWindowTitle("SnapWay")
        self._cd_dialog.setModal(True)
        self._cd_dialog.setFixedSize(250, 200)
        layout = QVBoxLayout(self._cd_dialog)
        layout.addWidget(QLabel(T.t("cd_title")))
        self._cd_label = QLabel(str(seconds))
        self._cd_label.setAlignment(Qt.AlignCenter)
        font = QFont()
        font.setPointSize(48)
        font.setBold(True)
        self._cd_label.setFont(font)
        layout.addWidget(self._cd_label)
        cancel_btn = QPushButton(T.t("cd_cancel"))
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
        if self._cd_for_capture:
            self._cd_for_capture = False
            self._cap_lock.release()
        self._status(T.t("st_cancelled"))

    def _do_capture(self):
        self._cd_for_capture = False
        self._capturing = True
        self._status(T.t("preparing_capture"))
        self.hide()
        QTimer.singleShot(90, self._begin_capture_thread)   # lo justo para que la ventana se oculte

    def _begin_capture_thread(self):
        threading.Thread(target=self._capture_thread, daemon=True).start()

    def _capture_thread(self):
        mode   = self._capture_mode or {0: "screen", 1: "area", 2: "window"}.get(
            self._ss_mode_group.checkedId(), "screen")
        # El monitor también cuenta en modo área con portal (el área se marca sobre él)
        output = self._ss_mon_combo.currentData()
        if output and str(output).startswith("("):
            output = None
        cursor = self._cap_cfg.get("cursor", False)
        ss_fmt = self._cap_cfg.get("ss_fmt", "png")
        try:
            tmp, name = do_screenshot(mode, output, cursor, ss_fmt)
            QMetaObject.invokeMethod(self, "_show_preview", Qt.QueuedConnection,
                                     Q_ARG(str, tmp), Q_ARG(str, name))
        except CancelledError:
            QMetaObject.invokeMethod(self, "_capture_cancelled", Qt.QueuedConnection)
        except Exception as e:
            QMetaObject.invokeMethod(self, "_capture_error", Qt.QueuedConnection,
                                     Q_ARG(str, str(e)))

    @Slot(str, str)
    def _show_preview(self, tmp_path, auto_name):
        self._capturing = False
        self.show()
        self.raise_()
        self._status(T.t("st_ready"))
        dialog = PreviewDialog(self, tmp_path, self._cap_cfg.get("ss_save_dir") or PICTURES_DIR,
                               auto_name)
        try:
            result = dialog.exec()
        finally:
            self._cap_lock.release()          # la captura termina al cerrar la vista previa
        saved  = dialog.get_saved_path()
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        if result == QDialog.Accepted and saved:
            self._status(T.t("st_saved", f=os.path.basename(saved)), path=saved)
            self._notify(T.t("st_saved", f=os.path.basename(saved)), self._cap_cfg)
        elif result == QDialog.Accepted and saved is None:
            self._status(T.t("st_copied"))
            self._notify(T.t("st_copied"), self._cap_cfg)
        else:
            self._status(T.t("st_discarded"))

    @Slot()
    def _capture_cancelled(self):
        self._capturing = False
        self._cap_lock.release()
        self.show()
        self._status(T.t("st_cancelled"))

    @Slot(str)
    def _capture_error(self, msg):
        self._capturing = False
        self._cap_lock.release()
        self.show()
        self._status(T.t("st_error", e=msg))
        QMessageBox.critical(self, T.t("err_capture"), msg)

    #Grabación ─────────────────────────────────────────────
    def _on_rec_toggle(self):
        if not self._rec_action.isEnabled() or self._countdown_active():
            return      # ya se está deteniendo, o hay una cuenta atrás en marcha
        if self._recorder.active:
            self._toolbar_do_stop()
        else:
            self._pending_run_cfg = self._effective_cfg()
            delay = self._toolbar_delay_combo.currentData()
            if delay > 0:
                self._start_countdown(delay, self._start_recording)
            else:
                self._start_recording()

    _TIMER_CSS = ("color: %s; font-size: 15px; font-weight: bold; font-family: monospace;"
                  " padding: 0 10px 0 6px; min-width: 48px;")

    def _toolbar_pause_resume(self):
        now = time.monotonic()
        if self._rec_paused_at is not None:
            # En pausa → reanudar
            self._rec_paused_total += now - self._rec_paused_at
            self._rec_paused_at = None
            self._recorder.resume()
            if self._recorder.portal_target is not None:
                # El portal tarda un poco en volver a emitir: ese arranque no cuenta
                self._rec_resume_t0 = now
                self._rec_portal_wait = True
            self._set_pause_ui(False)
            self._status_recording()
        else:
            # Grabando → pausar: el cronómetro se detiene en este mismo instante
            self._rec_paused_at = now
            self._recorder.pause(on_paused=None)
            self._set_pause_ui(True)
            self._status(T.t("st_paused"))
        self._refresh_timer()

    def _set_pause_ui(self, paused):
        icon, key = ("media-playback-start", "mon_resume_btn") if paused else ("media-playback-pause", "mon_pause_btn")
        self._pause_action.setIcon(themed_icon(icon))
        self._pause_action.setText(T.t(key))
        self._pause_action.setToolTip(self._hk_tip(
            "pause", "resume_shortcut_tip" if paused else "pause_shortcut_tip", key))
        self._toolbar_timer_lbl.setStyleSheet(self._TIMER_CSS % ("#888" if paused else "#cc2222"))

    def _elapsed_now(self):
        """Segundos grabados (sin contar pausas), calculados al momento."""
        now = time.monotonic()
        paused = self._rec_paused_total
        if self._rec_paused_at is not None:
            paused += now - self._rec_paused_at
        return max(0, int(now - self._rec_start_mono - paused))

    def _refresh_timer(self):
        self._rec_elapsed = self._elapsed_now()
        m, s = divmod(self._rec_elapsed, 60)
        paused = self._rec_paused_at is not None
        # En pausa el tiempo no avanza y el indicador ⏸ queda fijo (sin parpadeo)
        text = f"⏸ {m:02d}:{s:02d}" if paused else f"{m:02d}:{s:02d}"
        self._toolbar_timer_lbl.setText(text)

    def _freeze_timer(self):
        """Congela el cronómetro en el valor actual (al parar o descartar la grabación)."""
        if self._rec_frozen:
            return
        self._refresh_timer()
        self._rec_frozen = True
        self._toolbar_timer_lbl.setStyleSheet(self._TIMER_CSS % "#888")
        self._toolbar_timer_lbl.setToolTip(T.t("st_rendering"))

    def _toolbar_discard(self):
        box = QMessageBox(QMessageBox.Icon.Warning, T.t("mon_discard"), T.t("mon_discard_confirm"),
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        if not self._recorder.active:
            return
        self._freeze_timer()
        self._rec_action.setEnabled(False)
        self._pause_action.setEnabled(False)
        self._discard_action.setEnabled(False)
        self._mic_action.setEnabled(False)
        self._recorder.cancel_recording(on_done=lambda: QMetaObject.invokeMethod(
            self, "_recording_discarded", Qt.QueuedConnection))

    @Slot()
    def _recording_discarded(self):
        if self._rec_timer:
            self._rec_timer.stop()
            self._rec_timer = None
        self._toolbar_set_recording(False)
        self.show()
        self.raise_()
        self._status(T.t("st_discarded"))

    def _toolbar_open_folder(self):
        folder = self._recorder.final_dir
        if folder and os.path.isdir(folder):
            QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _toolbar_set_recording(self, recording: bool):
        # Swap record ↔ stop
        if recording:
            self._rec_action.setIcon(themed_icon("media-playback-stop"))
            self._rec_action.setText(T.t("btn_stop"))
            self._rec_action.setToolTip(self._hk_tip("record", "stop_shortcut_tip", "btn_stop"))
        else:
            self._rec_action.setIcon(themed_icon("media-record"))
            self._rec_action.setText(T.t("btn_record"))
            self._rec_action.setToolTip(self._hk_tip("record", "rec_shortcut_tip", "btn_record"))
            # Reset pause state
            self._rec_paused_at = None
            self._pause_action.setIcon(themed_icon("media-playback-pause"))
            self._pause_action.setText(T.t("mon_pause_btn"))
            self._pause_action.setToolTip(T.t("mon_pause_btn"))
        # Show/hide pause and timer (el portal GNOME/KDE no admite pausa)
        self._pause_action.setVisible(recording and self._recorder.supports_pause)
        self._toolbar_timer_action.setVisible(recording)
        self._toolbar_cpu_action.setVisible(recording)
        self._discard_action.setVisible(recording)
        self._discard_sep.setVisible(recording)
        self._folder_action.setVisible(recording)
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
            self.setMinimumSize(*screenfit.fit(*_MIN_SIZE, self))
            self.setMaximumSize(16777215, 16777215)
            self.resize(*screenfit.fit(*_DEFAULT_SIZE, self))
        # Re-enable toolbar actions and reset timer
        if not recording:
            self._rec_action.setEnabled(True)
            self._pause_action.setEnabled(True)
            self._discard_action.setEnabled(True)
            self._mic_action.setEnabled(True)
            self._cpu_badge.setText("--%")
            self._cpu_badge.setHot(False)
            self._rec_frozen = False
            self._toolbar_timer_lbl.setToolTip("")
            self._toolbar_timer_lbl.setText("00:00")
            self._toolbar_timer_lbl.setStyleSheet(self._TIMER_CSS % "#cc2222")

    def _toolbar_mic_clicked(self):
        if self._recorder.active:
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
        self._freeze_timer()
        self._rec_action.setEnabled(False)
        self._pause_action.setEnabled(False)
        self._discard_action.setEnabled(False)
        self._mic_action.setEnabled(False)
        self._recorder.stop(on_done=self._rec_done_cb)

    def _start_recording(self):
        cfg, self._pending_run_cfg = self._pending_run_cfg or self._effective_cfg(), None
        portal_session = compat.capture_method() == "portal"
        audio_only = cfg.get("rec_kind", "video") == "audio"
        if audio_only:
            mode, output = "audio", None          # sin pantalla: nada que elegir ni ocultar
        else:
            mode   = ("portal" if portal_session
                      else {0: "screen", 1: "area", 2: "portal", 3: "window"}.get(
                          self._rec_mode_group.checkedId(), "screen"))
            output = (self._rec_mon_combo.currentData()
                      if (mode == "screen" or (mode == "area" and portal_session)) else None)
        if output and str(output).startswith("("):
            output = None
        # Solo wlroots exige elegir monitor; portal lo elige el sistema y en X11 se graba todo el escritorio
        if (mode == "screen" and compat.capture_method() == "wlroots"
                and (not output or str(output).startswith("("))):
            QMessageBox.warning(self, T.t("err_no_mon"), T.t("err_no_mon_sec"))
            return
        hidden = (mode == "area" and portal_session) or mode == "window"
        if hidden:      # que SnapWay no salga en la captura ni se confunda con la ventana activa
            self.hide()
            QApplication.processEvents()
            time.sleep(0.35)
        try:
            try:
                path, name, mode_info = self._recorder.start(cfg, mode, output)
            finally:
                if hidden:
                    self.show()
        except CancelledError:
            self._status(T.t("st_sel_cancel"))
            return
        except FileNotFoundError:
            self._status(T.t("err_wfr"))
            return
        except ValueError as e:
            QMessageBox.critical(self, T.t("err_codec_fmt"), str(e))
            return
        except RuntimeError as e:
            QMessageBox.critical(self, T.t("err_rec_start"), str(e))
            return

        self._run_cfg          = cfg
        self._rec_elapsed      = 0
        self._rec_start_mono   = time.monotonic()
        self._rec_paused_at    = None
        self._rec_paused_total = 0.0
        self._rec_auto_stopping = False
        self._rec_frozen = False

        self._rec_timer = QTimer()
        self._rec_timer.timeout.connect(self._rec_tick)
        self._rec_timer.start(500)

        self._rec_name = name
        self._rec_mode_info = mode_info
        self._rec_portal_wait = not self._recorder.portal_ready
        if self._rec_portal_wait:
            self._status(T.t("portal_waiting"))
        else:
            self._status_recording()

        self._toolbar_set_recording(True)

    def _update_cpu_indicator(self):
        pid = self._recorder.main_pid
        sys_pct, rec_pct = self._cpu_meter.sample(pid)
        hot = sys_pct >= 85 or (rec_pct is not None and rec_pct >= 90)
        self._cpu_badge.setText(f"{sys_pct:.0f}%")
        self._cpu_badge.setHot(hot)
        tip = f"CPU del sistema: {sys_pct:.0f} %"
        if rec_pct is not None:
            tip += f"\nGrabación (captura + codificador): {rec_pct:.0f} % de un núcleo"
        if hot:
            tip += "\n⚠ Carga alta: pueden perderse fotogramas. Baja a 30 fps o a 720p."
        self._cpu_badge.setToolTip(tip)

    def _notice_text(self):
        """Aviso de que se sustituyó un codec o formato que este ffmpeg no tiene ('' si no)."""
        n = self._recorder.notice
        if not n:
            return ""
        kind, old, new = n
        return T.t("codec_fallback_notice" if kind == "codec" else "audio_fmt_fallback_notice",
                   old=old, new=new)

    def _status_recording(self):
        if self._recorder.audio_only:
            self._status(T.t("st_recording_audio", fmt=self._recorder.audio_fmt.upper(),
                             f=self._rec_name))
            return
        q = RESOLUTION_LABELS.get(self._run_cfg.get("rec_quality", "1080p"), "1080p")
        mode_info = self._rec_mode_info
        stream = self._recorder.portal_stream
        if stream:
            kind, label = portal_stream_label(getattr(self, "_rec_outputs", []), stream)
            if kind == "monitor":
                mode_info = T.t("portal_output", o=label)
                tgt = self._recorder.portal_target
                if tgt and label != tgt:
                    mode_info += T.t("portal_mismatch", t=tgt)
            elif kind == "window":
                mode_info = T.t("portal_window")
        self._status(T.t("st_recording", q=q, m=mode_info, f=self._rec_name))

    def _rec_tick(self):
        if not self._recorder.check_alive():
            if self._recorder.recover_to_pause():     # falló al reanudar: se conserva lo grabado
                now = time.monotonic()
                if self._rec_resume_t0 is not None:
                    self._rec_paused_total += now - self._rec_resume_t0
                self._rec_portal_wait = False
                self._rec_resume_t0 = None
                self._rec_paused_at = now
                self._set_pause_ui(True)
                self._status(T.t("st_resume_failed"))
                return
            self._rec_crashed()
            return
        if self._rec_frozen:                          # parando: no se toca el cronómetro
            return
        if self._rec_portal_wait:
            if not self._recorder.portal_ready:
                return
            self._rec_portal_wait = False
            now = time.monotonic()
            if self._rec_resume_t0 is not None:       # reanudación: el arranque no cuenta
                self._rec_paused_total += now - self._rec_resume_t0
                self._rec_resume_t0 = None
            else:
                self._rec_start_mono = now
            self._status_recording()
        self._refresh_timer()
        if self._rec_paused_at is None:
            self._update_cpu_indicator()

        # Límite de duración máxima (auto-stop)
        max_min = int(self._run_cfg.get("rec_max_duration", 0) or 0)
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
            msg = T.t("st_rec_saved", f=name)
            notice = self._notice_text()
            self._status(msg + ("  ·  " + notice if notice else ""), path=path)
            self._notify(msg, self._run_cfg)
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
        if self._recorder.cancelled:
            self._recorder.discard()
            self._status(T.t("st_sel_cancel"))
            return
        stderr = self._recorder.read_stderr()
        self._status(T.t("st_rec_stopped"))
        if stderr.strip():
            QMessageBox.warning(self, T.t("err_wfr_crash"), stderr[-800:])

    #Atajos de teclado y comandos remotos ─────────────────
    def _setup_hotkeys(self):
        self._hk_handlers = {
            "capture":        lambda: self.capture(),
            "capture_screen": lambda: self.capture("screen"),
            "capture_area":   lambda: self.capture("area"),
            "capture_window": lambda: self.capture("window"),
            "record":         self._on_rec_toggle,
            "record_audio":   self._cmd_record_audio,
            "pause":          self._cmd_pause,
            "mute":           self._cmd_mute,
            "quit":           self.close,
        }
        self._shortcuts = {}
        for action, handler in self._hk_handlers.items():
            sc = QShortcut(QKeySequence(), self)       # contexto: ventana de SnapWay
            sc.activated.connect(handler)
            self._shortcuts[action] = sc
        self._apply_hotkeys()

    def _apply_hotkeys(self):
        """Asigna las teclas de la configuración (también tras guardar Preferencias)."""
        keys = hotkeys.merge_with_defaults(self._cfg.get("hotkeys"))
        for action, sc in self._shortcuts.items():
            sc.setKey(QKeySequence.fromString(keys[action], hotkeys.PORTABLE))
        self._cap_action.setToolTip(self._hk_tip("capture", "cap_shortcut_tip", "btn_capture"))
        self._rec_action.setToolTip(
            self._hk_tip("record", "rec_shortcut_tip", "btn_record") if not self._recorder.active
            else self._hk_tip("record", "stop_shortcut_tip", "btn_stop"))

    def _hk_tip(self, action, tip_key, fallback_key):
        """Tooltip con la tecla asignada; sin tecla, solo el nombre de la acción."""
        key = hotkeys.display(hotkeys.merge_with_defaults(self._cfg.get("hotkeys"))[action])
        return T.t(tip_key, k=key) if key else T.t(fallback_key).strip()

    def _cmd_record_audio(self):
        """Iniciar/detener una grabación de solo audio, sea cual sea el tipo elegido en la ventana."""
        prev = self._cmd_env
        self._cmd_env = {**prev, "rec_kind": "audio"}
        try:
            self._on_rec_toggle()                # copia la configuración al momento
        finally:
            self._cmd_env = prev

    def _cmd_pause(self):
        if self._recorder.active and self._recorder.supports_pause and self._pause_action.isEnabled():
            self._toolbar_pause_resume()

    def _cmd_mute(self):
        if self._recorder.active and self._mic_action.isEnabled():
            self._toolbar_mic_clicked()

    def start_recording_on_launch(self, audio=False):
        """snapway --record / --record-audio con la app cerrada: graba sin mostrar antes la
        ventana completa."""
        deadline = time.monotonic() + 2.0

        def attempt():
            if self._outputs_loading and time.monotonic() < deadline:
                QTimer.singleShot(20, attempt)      # esperar a que lleguen los monitores
                return
            if audio:
                self._cmd_record_audio()
            else:
                self._on_rec_toggle()
            self.show()

        QTimer.singleShot(0, attempt)

    def _check_last_capture(self):
        """Muestra qué pasó con la última captura hecha desde la línea de órdenes:
        guardada, solo copiada, descartada o aún pendiente en su vista previa. Mientras
        esté pendiente se vuelve a mirar para reflejar la decisión al tomarla."""
        st = lastcapture.read()
        if not st:
            self._last_capture_timer.stop()
            return
        status = st["status"]
        if status == lastcapture.PENDING:
            if not self._last_capture_timer.isActive():
                self._last_capture_timer.start()
        else:
            self._last_capture_timer.stop()
        key = (st.get("ts"), status, st.get("path"))
        if key == self._last_capture_key or self._recorder.active or self._capturing:
            return
        self._last_capture_key = key
        path = st.get("path")
        if status == lastcapture.SAVED and path:
            self._status(T.t("st_saved", f=os.path.basename(path)), path=path)
        elif status == lastcapture.COPIED:
            self._status(T.t("st_copied"))
        elif status == lastcapture.PENDING:
            self._status(T.t("st_capture_pending"))
        else:
            self._status(T.t("st_capture_discarded"))

    def handle_command(self, cmd, overrides=None):
        """Comando recibido por el socket (snapway --capture, --record…). `overrides` son
        los ajustes SNAPWAY_* de quien lo lanzó: valen solo para esta orden."""
        if cmd == "show":
            self._check_last_capture()
            self.showNormal()
            self.raise_()
            self.activateWindow()
            return
        action = hotkeys.CLI_COMMANDS.get(cmd)
        if action:
            self._cmd_env = dict(overrides or {})
            try:
                self._hk_handlers[action]()      # capture()/_on_rec_toggle() guardan su copia
            finally:
                self._cmd_env = {}

    #Utilidades ────────────────────────────────────────────
    def _status(self, text, path=None):
        """Mensaje de estado. Con `path` (archivo guardado) el texto pasa a ser pulsable."""
        self._status_path = path if path and os.path.exists(path) else None
        self._status_msg.set_message(text, T.t("st_link_tip") if self._status_path else "")

    def _on_status_clicked(self, open_file):
        """Clic → carpeta contenedora · Ctrl+clic → el propio archivo."""
        path = self._status_path
        if not path or not os.path.exists(path):
            return
        target = path if (open_file and os.path.isfile(path)) else os.path.dirname(path)
        QDesktopServices.openUrl(QUrl.fromLocalFile(target))

    def _effective_cfg(self):
        """Configuración guardada + SNAPWAY_* de la terminal (+ las de la orden en curso)."""
        return {**self._cfg, **self._env, **self._cmd_env}

    def _notify(self, msg, cfg=None):
        if (cfg or self._cfg).get("notify", True):
            notify_send(msg)

    def _warn_missing(self, tools):
        QMessageBox.warning(self, T.t("err_deps"),
                            T.t("err_deps_sec", tools=", ".join(tools), hint=deps_install_hint()))

    def _show_about(self):
        AboutDialog(self).exec()

    def closeEvent(self, event):
        if self._recorder.active:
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
