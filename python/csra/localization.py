import ctypes
import gettext
import locale
import struct
import sys
from pathlib import Path

from csra.addons import addons_of_type


_idioma_actual = "en"
_traduccion = gettext.NullTranslations()
if getattr(sys, "frozen", False):
    _CATALOGO_POR_DEFECTO = Path(sys.executable).resolve().parent / "csra" / "locale"
else:
    _CATALOGO_POR_DEFECTO = Path(__file__).resolve().parent / "locale"


def _normalize_locale(value):
    if not value:
        return None
    value = str(value).replace("-", "_")
    if "_" in value:
        language, region = value.split("_", 1)
        return f"{language.lower()}_{region.upper()}"
    return value.lower()


def detect_system_language():
    candidates = []
    try:
        lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
        nombre = locale.windows_locale.get(lang_id)
        if nombre:
            candidates.append(nombre.split(".")[0])
    except Exception:
        pass
    try:
        current_locale = locale.getlocale()[0]
        if current_locale:
            candidates.append(current_locale.split(".")[0])
    except Exception:
        pass
    available = {lang["locale"]: lang for lang in available_languages()}
    for candidate in candidates:
        normalized = _normalize_locale(candidate)
        if not normalized:
            continue
        if normalized in available:
            return normalized
        base = normalized.split("_", 1)[0]
        if base in available:
            return base
        for code in available:
            if code.split("_", 1)[0] == base:
                return code
    # Fallback to English source strings
    return "en"


def available_languages():
    languages = [
        {"locale": "en", "nombre": "English", "integrado": True},
        {"locale": "es", "nombre": "Español", "integrado": True},
    ]
    for addon in addons_of_type("translation"):
        locale_code = addon.get("locale")
        if not locale_code or any(item["locale"] == locale_code for item in languages):
            continue
        languages.append(
            {
                "locale": locale_code,
                "name": addon.get("name", locale_code),
                "builtin": False,
            }
        )
    return languages


def set_language(locale_code):
    """Loads the selected gettext catalog. English is the source language."""
    global _idioma_actual, _traduccion
    languages = {lang["locale"]: lang for lang in available_languages()}
    locale_code = _normalize_locale(locale_code) or locale_code
    if locale_code not in languages:
        base = (locale_code or "").split("_", 1)[0]
        if base in languages:
            locale_code = base
        else:
            raise ValueError(f"CSRA language not installed: {locale_code}")
    traduccion = gettext.NullTranslations()
    language = languages[locale_code]
    catalogo = None
    if language.get("builtin", language.get("integrado", False)):
        catalogo = _CATALOGO_POR_DEFECTO / locale_code / "LC_MESSAGES" / "csra.mo"
    else:
        addon = next(
            item
            for item in addons_of_type("translation")
            if item.get("locale") == locale_code
        )
        catalogo = Path(addon.get("directory") or addon.get("directorio")) / "locale" / locale_code / "LC_MESSAGES" / "csra.mo"
    if catalogo and catalogo.is_file():
        try:
            with catalogo.open("rb") as archivo:
                traduccion = gettext.GNUTranslations(archivo)
        except (OSError, EOFError, ValueError, UnicodeError, struct.error) as error:
            if language.get("builtin", language.get("integrado", False)):
                traduccion = gettext.NullTranslations()
            else:
                raise RuntimeError(
                    f"Could not load gettext catalog for {locale_code}: {error}"
                ) from error
    _idioma_actual = locale_code
    _traduccion = traduccion
    return _idioma_actual


def get_language():
    return _idioma_actual


def translate(message):
    return _traduccion.gettext(message)


_ = translate


