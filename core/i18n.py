"""
SnapWay — Traducciones
Carga cadenas desde snapway/locales/<lang>.json.
Para añadir un idioma: crea locales/<code>.json con todas las claves y
regístralo en AVAILABLE_LANGS.
"""

import json
import locale
import os

from core.paths import LOCALES_DIR as _LOCALES

# Idiomas disponibles (código → nombre visible)
AVAILABLE_LANGS = {
    "es": "Español",
    "en": "English",
    "ca": "Català",
    "pt": "Português",
    "de": "Deutsch",
    "ja": "日本語",
    "ko": "한국어",
    "tr": "Türkçe",
    "pl": "Polski",
}

_cache: dict[str, dict] = {}


def _load(lang: str) -> dict:
    """Carga y cachea el JSON de un idioma. Devuelve dict vacío si no existe."""
    if lang not in _cache:
        path = os.path.join(_LOCALES, f"{lang}.json")
        try:
            with open(path, encoding="utf-8") as f:
                _cache[lang] = json.load(f)
        except (OSError, ValueError):
            _cache[lang] = {}
    return _cache[lang]


def get_lang() -> str:
    """Detecta el idioma del sistema. Devuelve código de dos letras o 'en'."""
    try:
        sys_loc = locale.getlocale()[0]
    except (ValueError, TypeError):
        sys_loc = None
    # LANGUAGE puede ser una lista "es:en"; LANG puede ser "C"/"POSIX" (sin idioma)
    for loc in (os.environ.get("LANGUAGE", "").split(":")[0],
                os.environ.get("LC_ALL"), os.environ.get("LC_MESSAGES"),
                os.environ.get("LANG"), sys_loc):
        code = (loc or "")[:2].lower()
        if code in AVAILABLE_LANGS:
            return code
    return "en"


class T:
    """Traductor singleton. Uso: T.t('key') o T.t('key', n=3, f='foo')"""

    _lang: str | None = None

    @classmethod
    def setup(cls, lang: str | None = None) -> None:
        cls._lang = lang or get_lang()
        # Precarga el idioma activo y el fallback inglés
        _load(cls._lang)
        _load("en")

    @classmethod
    def t(cls, key: str, **kwargs) -> str:
        if cls._lang is None:
            cls.setup()
        strings = _load(cls._lang)
        text = strings.get(key) or _load("en").get(key) or key
        if kwargs:
            try:
                text = text.format(**kwargs)
            except Exception:
                pass
        return text

    @classmethod
    def lang(cls) -> str:
        if cls._lang is None:
            cls.setup()
        return cls._lang
