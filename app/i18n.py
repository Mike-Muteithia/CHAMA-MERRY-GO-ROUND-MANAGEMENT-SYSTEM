import json
import os
from typing import Dict

from flask import session
from flask_login import current_user

_BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_TRANSLATIONS: Dict[str, Dict[str, str]] = {}


def _load_bundle(lang: str) -> Dict[str, str]:
    if lang not in _TRANSLATIONS:
        path = os.path.join(_BASE_DIR, "translations", f"{lang}.json")
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                _TRANSLATIONS[lang] = json.load(fh)
        else:
            _TRANSLATIONS[lang] = {}
    return _TRANSLATIONS[lang]


def get_current_lang() -> str:
    lang = session.get("lang")
    if lang in ("en", "sw"):
        return lang
    if current_user.is_authenticated and current_user.preferred_lang in ("en", "sw"):
        return current_user.preferred_lang
    return "sw"


def translate(key: str) -> str:
    lang = get_current_lang()
    bundle = _load_bundle(lang)
    if key in bundle:
        return bundle[key]
    return _load_bundle("en").get(key, key)
