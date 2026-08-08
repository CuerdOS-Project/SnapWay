"""
SnapWay — Translations
Carga cadenas desde locales/<lang>.json.
Para añadir un idioma: crea locales/<code>.json con todas las claves.
"""

import json
import locale
import os

_HERE    = os.path.dirname(os.path.abspath(__file__))
_LOCALES = os.path.join(_HERE, "locales")

# Idiomas disponibles (código → nombre visible)
AVAILABLE_LANGS = {
    "es": "Español",
    "en": "English",
    "ca": "Català",
    "pt": "Português",
}

_cache: dict[str, dict] = {}


def _load(lang: str) -> dict:
    """Carga y cachea el JSON de un idioma. Devuelve dict vacío si no existe."""
    if lang not in _cache:
        path = os.path.join(_LOCALES, f"{lang}.json")
        try:
            with open(path, encoding="utf-8") as f:
                _cache[lang] = json.load(f)
        except Exception:
            _cache[lang] = {}
    return _cache[lang]


def get_lang() -> str:
    """Detecta el idioma del sistema. Devuelve código de dos letras o 'en'."""
    loc = (
        os.environ.get("LANG")
        or os.environ.get("LANGUAGE")
        or locale.getdefaultlocale()[0]
        or "en"
    )
    code = loc[:2].lower()
    return code if code in AVAILABLE_LANGS else "en"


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
