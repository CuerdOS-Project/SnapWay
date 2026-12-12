"""Avisos sueltos que pueden salir sin ventana principal."""
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QMessageBox

from core.i18n import T
from core.paths import ICON_PATH


def capture_busy(blocking=True):
    """«SnapWay ya está capturando». Con `blocking=False` no detiene el bucle de eventos
    (para no frenar la captura que sí está en marcha). Devuelve el cuadro."""
    box = QMessageBox(QMessageBox.Icon.Warning, T.t("capture_busy_title"),
                      T.t("capture_busy_msg"), QMessageBox.StandardButton.Ok)
    box.setWindowIcon(QIcon(ICON_PATH))
    box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    if blocking:
        box.exec()
    else:
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        box.setWindowModality(Qt.WindowModality.NonModal)
        box.show()
    return box
