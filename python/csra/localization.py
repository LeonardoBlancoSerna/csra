import ctypes
import gettext
import locale
import struct
import sys
from pathlib import Path

from csra.addons import addons_of_type


_current_language = "en"
_translation = gettext.NullTranslations()
if getattr(sys, "frozen", False):
    _DEFAULT_CATALOG = Path(sys.executable).resolve().parent / "csra" / "locale"
else:
    _DEFAULT_CATALOG = Path(__file__).resolve().parent / "locale"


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
        name = locale.windows_locale.get(lang_id)
        if name:
            candidates.append(name.split(".")[0])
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
        {"locale": "auto", "name": "Auto", "builtin": True},
        {"locale": "en", "name": "English", "builtin": True},
        {"locale": "es", "name": "Español", "builtin": True},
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


class _CatalogTranslations(gettext.GNUTranslations):
    def __init__(self, catalog, charset="utf-8"):
        # Skip GNUTranslations.__init__(fp) parsing; we provide the catalog.
        gettext.NullTranslations.__init__(self)
        self._catalog = catalog
        self._charset = charset
        self._output_charset = "utf-8"
        self.plural = lambda n: int(n != 1)

    def gettext(self, message):
        value = self._catalog.get(message)
        if value is None:
            return message
        return value

    def ngettext(self, msgid1, msgid2, n):
        try:
            value = self._catalog[(msgid1, self.plural(n))]
        except KeyError:
            if n == 1:
                value = self._catalog.get(msgid1)
                if value is None:
                    return msgid1
            else:
                value = self._catalog.get(msgid2)
                if value is None:
                    return msgid2
        return value


def _load_mo_catalog(path):
    """Load a .mo file, tolerating catalogs missing an explicit UTF-8 charset header."""
    with path.open("rb") as catalog_file:
        try:
            return gettext.GNUTranslations(catalog_file)
        except UnicodeDecodeError:
            catalog_file.seek(0)
            data = catalog_file.read()
    # Fallback parser with UTF-8 decoding (some catalogs omit Content-Type charset).
    magic = struct.unpack("<I", data[:4])[0]
    if magic == 0x950412DE:
        endian = "<"
    elif magic == 0xDE120495:
        endian = ">"
    else:
        raise ValueError(f"Invalid gettext catalog magic: {magic:#x}")
    _version, num_strings, orig_offset, trans_offset = struct.unpack(
        endian + "IIII", data[4:20]
    )
    catalog = {}
    for index in range(num_strings):
        orig_len, orig_pos = struct.unpack(
            endian + "II", data[orig_offset + 8 * index : orig_offset + 8 * index + 8]
        )
        trans_len, trans_pos = struct.unpack(
            endian + "II", data[trans_offset + 8 * index : trans_offset + 8 * index + 8]
        )
        msgid = data[orig_pos : orig_pos + orig_len].decode("utf-8", errors="replace")
        msgstr = data[trans_pos : trans_pos + trans_len].decode("utf-8", errors="replace")
        if "\x00" in msgid:
            parts = msgid.split("\x00")
            tparts = msgstr.split("\x00")
            singular = parts[0]
            plural = parts[1] if len(parts) > 1 else singular
            catalog[singular] = tparts[0] if tparts else msgstr
            if len(tparts) > 1:
                catalog[plural] = tparts[1]
            for i, tp in enumerate(tparts):
                catalog[(singular, i)] = tp
        else:
            catalog[msgid] = msgstr
    info = {}
    header = catalog.get("", "")
    for line in header.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            info[key.strip().lower()] = value.strip()
    charset = info.get("content-type", "")
    if "charset=" in charset:
        charset = charset.split("charset=", 1)[1].split(";", 1)[0].strip()
    else:
        charset = "utf-8"
    return _CatalogTranslations(catalog, charset=charset)


def set_language(locale_code):
    """Load the selected gettext catalog. English is the source language."""
    global _current_language, _translation
    locale_code = _normalize_locale(locale_code) or locale_code
    if locale_code == "auto":
        locale_code = detect_system_language()
    languages = {lang["locale"]: lang for lang in available_languages()}
    if locale_code not in languages:
        base = (locale_code or "").split("_", 1)[0]
        if base in languages:
            locale_code = base
        else:
            raise ValueError(f"CSRA language not installed: {locale_code}")
    translation = gettext.NullTranslations()
    language = languages[locale_code]
    catalog = None
    if language.get("builtin", False):
        catalog = _DEFAULT_CATALOG / locale_code / "LC_MESSAGES" / "csra.mo"
    else:
        addon = next(
            item
            for item in addons_of_type("translation")
            if item.get("locale") == locale_code
        )
        catalog = Path(addon.get("directory") or addon.get("directorio")) / "locale" / locale_code / "LC_MESSAGES" / "csra.mo"
    if catalog and catalog.is_file():
        try:
            translation = _load_mo_catalog(catalog)
        except (OSError, EOFError, ValueError, UnicodeError, struct.error) as error:
            if language.get("builtin", False):
                translation = gettext.NullTranslations()
            else:
                raise RuntimeError(
                    f"Could not load gettext catalog for {locale_code}: {error}"
                ) from error
    _current_language = locale_code
    _translation = translation
    return _current_language


def get_language():
    return _current_language


def translate(message):
    return _translation.gettext(message)


_ = translate
