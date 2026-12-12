"""Diálogo «Acerca de» de SnapWay.

Usa el About Kit de CuerdOS (`about_dialog.py`, un solo archivo con los iconos
incrustados). Aquí solo se le pasan los datos de SnapWay y las cadenas traducidas.
"""
from __future__ import annotations

from PySide6.QtWidgets import QApplication

from core.i18n import T
from core.meta import __version__, APP_NAME, WEBSITE, LICENSE
from core.paths import ICON_PATH
from .about_dialog import AboutDialog as _KitAboutDialog

APP_COPYRIGHT = "© 2026 CuerdOS Project"
APP_AUTHORS = "CuerdOS Dev. Team"

_KIT_WIDTH = 460          # ancho del kit; en pantallas muy estrechas se recorta


class AboutDialog(_KitAboutDialog):
    def __init__(self, parent=None):
        super().__init__(
            parent,
            name=APP_NAME, version=__version__, logo=ICON_PATH,
            description=T.t("about_comments"), website=WEBSITE,
            license=LICENSE, authors=APP_AUTHORS, copyright=APP_COPYRIGHT,
            texts={
                # el kit rellena {name}; T.t() solo toca {n}
                "title": T.t("about_title", n="{name}"),
                "version": T.t("about_version"), "license": T.t("about_license"),
                "authors": T.t("about_authors"), "web": T.t("about_visit"),
                "close": T.t("btn_close"),
            })
        screen = QApplication.primaryScreen()
        if screen is not None:
            self.setFixedWidth(min(_KIT_WIDTH, max(280, screen.availableGeometry().width() - 24)))
