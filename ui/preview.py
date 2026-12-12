"""Vista previa de la captura: barra superior con guardar, copiar, abrir con y descartar."""
import os
import shutil

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt, QUrl
from PySide6.QtGui import QShortcut, QAction, QDesktopServices, QIcon, QImage, QKeySequence, QPalette, QPixmap
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QHBoxLayout, QLabel, QMessageBox, QScrollArea,
    QSizePolicy, QToolBar, QVBoxLayout, QWidget,
)

from core.clipboard import copy_image

from core.engine import _convert_screenshot
from core.i18n import T
from core.paths import ICON_PATH
from . import screenfit
from .icons import DANGER_COLOR, themed_icon


class PreviewDialog(QDialog):
    def __init__(self, parent, tmp_path, save_dir, auto_name, on_open_app=None):
        """on_open_app: si se da, la barra incluye una acción que abre la ventana principal sin
        guardar nada (solo cuando la vista previa sale de una orden sin la app abierta)."""
        super().__init__(parent)
        self._on_open_app = on_open_app
        self.open_app_requested = False
        self.holds_clipboard = False
        self.setWindowTitle(T.t("prev_title"))
        self.setModal(True)
        self.setMinimumSize(*screenfit.fit(360, 300))
        self._tmp_path   = tmp_path
        self._save_dir   = save_dir
        self._auto_name  = auto_name
        self._saved_path = None

        self._pixmap = QPixmap(tmp_path)
        if self._pixmap.isNull():
            QMessageBox.critical(self, T.t("err_capture"), T.t("preview_load_error"))
            self.reject()
            return
        self._setup_ui()
        self._update_info()
        # Atajos rápidos: Enter guarda, Ctrl+C copia, Esc descarta (por defecto del diálogo)
        for key in ("Return", "Enter"):
            QShortcut(QKeySequence(key), self, activated=self._on_save)

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        bar = self._build_toolbar()
        layout.setMenuBar(bar)
        self.setMinimumWidth(screenfit.fit(max(360, bar.sizeHint().width() + 16), 0)[0])

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setAlignment(Qt.AlignCenter)
        self._img_label = QLabel()
        self._img_label.setAlignment(Qt.AlignCenter)
        scroll.setWidget(self._img_label)
        layout.addWidget(scroll, 1)

        footer = QHBoxLayout()
        self._info_label = QLabel()
        hint = QLabel(T.t("prev_unsaved"))
        hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        footer.addWidget(self._info_label)
        footer.addStretch()
        footer.addWidget(hint)
        layout.addLayout(footer)

        self.resize(*screenfit.fit(max(640, self.minimumWidth()), 520))
        self._fit_image()

    def _build_toolbar(self):
        bar = QToolBar()
        bar.setMovable(False)
        bar.setToolButtonStyle(Qt.ToolButtonIconOnly)

        def add(icon, text, slot, shortcut=None, tip=None):
            action = QAction(icon, text, self)
            action.triggered.connect(slot)
            if shortcut:
                action.setShortcut(shortcut)
            action.setToolTip(tip or text)      # sin texto en el botón: el nombre va en el tooltip
            bar.addAction(action)

        if self._on_open_app:
            add(QIcon(ICON_PATH), T.t("prev_open_app"), self._open_app, tip=T.t("prev_open_app_tip"))
            bar.addSeparator()
        add(themed_icon("document-save"), T.t("prev_save"), self._on_save, QKeySequence.StandardKey.Save)
        add(themed_icon("document-save-as"), T.t("prev_save_as"), self._on_save_as,
            QKeySequence.StandardKey.SaveAs)
        add(themed_icon("edit-copy"), T.t("prev_copy"), self._on_copy, QKeySequence.StandardKey.Copy)
        add(themed_icon("link-external"), T.t("prev_open_with"), self._on_open_with)
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        bar.addWidget(spacer)
        add(themed_icon("edit-delete", color=DANGER_COLOR), T.t("prev_discard"), self.reject)
        return bar

    def _open_app(self):
        """Cierra la vista previa (la captura se descarta, sin guardar) y pide abrir la
        ventana principal. Quien creó el diálogo la abre cuando ya está cerrado y el
        estado de la captura anotado como «descartada»."""
        self.open_app_requested = True
        self.reject()

    def _fit_image(self):
        if self._pixmap.isNull():
            return
        label_size = self._img_label.size()
        if label_size.width() <= 0 or label_size.height() <= 0:
            return
        if label_size == getattr(self, "_last_fit", None):
            return                       # mismo tamaño: no se reescala una captura enorme otra vez
        self._last_fit = label_size
        scaled = self._pixmap.scaled(label_size, Qt.KeepAspectRatio,
                                       Qt.FastTransformation if self._pixmap.width() * self._pixmap.height() > 4_000_000
                                       else Qt.SmoothTransformation)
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
        except (OSError, RuntimeError) as e:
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
            except (OSError, RuntimeError) as e:
                QMessageBox.critical(self, T.t("prev_err_save"), str(e))

    def _png_bytes(self):
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.WriteOnly)
        self._pixmap.save(buffer, "PNG")
        return bytes(data)

    def _on_copy(self):
        if not copy_image(self._png_bytes()):
            QApplication.clipboard().setPixmap(self._pixmap)
            self.holds_clipboard = True
        self._saved_path = None
        self.accept()

    def _on_open_with(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(self._tmp_path))

    def get_saved_path(self):
        return self._saved_path
