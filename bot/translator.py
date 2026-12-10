import gettext
import os
import struct
import shutil
import subprocess
from typing import Dict, List, Tuple

from bot import app_vars, errors


class Translator:
    def __init__(self, language: str) -> None:
        self._locale = "en"
        self.set_locale(language)

    def get_locale(self) -> str:
        return self._locale

    def get_locales(self) -> List[str]:
        locales_dir = os.path.join(app_vars.directory, "locale")
        locales: List[str] = ["en"]
        if not os.path.isdir(locales_dir):
            return locales
        for entry in os.listdir(locales_dir):
            entry_path = os.path.join(locales_dir, entry)
            if not os.path.isdir(entry_path):
                continue
            lc_messages = os.path.join(entry_path, "LC_MESSAGES")
            po_path = os.path.join(lc_messages, "RayoBotTT.po")
            mo_path = os.path.join(lc_messages, "RayoBotTT.mo")
            legacy_po = os.path.join(lc_messages, "TTMediaBot.po")
            legacy_mo = os.path.join(lc_messages, "TTMediaBot.mo")
            if (
                os.path.isfile(po_path)
                or os.path.isfile(mo_path)
                or os.path.isfile(legacy_po)
                or os.path.isfile(legacy_mo)
            ):
                locales.append(entry)
        return locales

    def set_locale(self, locale: str) -> None:
        if locale in self.get_locales() or locale == "en":
            self._locale = locale
            domain = "RayoBotTT"
            base_dir = os.path.join(app_vars.directory, "locale", locale, "LC_MESSAGES")
            if (
                not os.path.isfile(os.path.join(base_dir, "RayoBotTT.po"))
                and not os.path.isfile(os.path.join(base_dir, "RayoBotTT.mo"))
                and (
                    os.path.isfile(os.path.join(base_dir, "TTMediaBot.po"))
                    or os.path.isfile(os.path.join(base_dir, "TTMediaBot.mo"))
                )
            ):
                domain = "TTMediaBot"
            self._compile_mo_if_missing(locale, domain=domain)
            self.translation = gettext.translation(
                domain,
                os.path.join(app_vars.directory, "locale"),
                languages=[locale],
                fallback=True,
            )
        else:
            raise errors.LocaleNotFoundError()

    def _compile_mo_if_missing(self, locale: str, domain: str = "RayoBotTT") -> None:
        if locale == "en":
            return
        base_dir = os.path.join(app_vars.directory, "locale", locale, "LC_MESSAGES")
        po_path = os.path.join(base_dir, f"{domain}.po")
        mo_path = os.path.join(base_dir, f"{domain}.mo")
        if not os.path.isfile(po_path) or os.path.isfile(mo_path):
            return
        try:
            if self._compile_with_msgfmt(po_path, mo_path):
                return
            messages = self._parse_po(po_path)
            self._write_mo(mo_path, messages)
        except Exception:
            # Fallback to English if compilation fails
            return

    def _compile_with_msgfmt(self, po_path: str, mo_path: str) -> bool:
        msgfmt = shutil.which("msgfmt")
        if not msgfmt:
            return False
        try:
            subprocess.run(
                [msgfmt, po_path, "-o", mo_path],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception:
            return False

    def _parse_po(self, po_path: str) -> Dict[str, str]:
        messages: Dict[str, str] = {}
        msgid = None
        msgstr = None
        state = None
        with open(po_path, "r", encoding="utf-8") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith("msgid "):
                    if msgid is not None and msgstr is not None:
                        messages[msgid] = msgstr
                    msgid = self._unquote(line[6:])
                    msgstr = ""
                    state = "msgid"
                elif line.startswith("msgstr "):
                    msgstr = self._unquote(line[7:])
                    state = "msgstr"
                elif line.startswith("\""):
                    if state == "msgid" and msgid is not None:
                        msgid += self._unquote(line)
                    elif state == "msgstr" and msgstr is not None:
                        msgstr += self._unquote(line)
        if msgid is not None and msgstr is not None:
            messages[msgid] = msgstr
        messages.pop("", None)
        return messages

    def _unquote(self, value: str) -> str:
        if value.startswith("\"") and value.endswith("\""):
            value = value[1:-1]
        return value.encode("utf-8").decode("unicode_escape")

    def _write_mo(self, mo_path: str, messages: Dict[str, str]) -> None:
        keys = sorted(messages.keys())
        offsets: List[Tuple[int, int]] = []
        ids = b""
        strs = b""
        for k in keys:
            id_bytes = k.encode("utf-8")
            str_bytes = messages[k].encode("utf-8")
            offsets.append((len(ids), len(id_bytes)))
            ids += id_bytes + b"\0"
            offsets.append((len(strs), len(str_bytes)))
            strs += str_bytes + b"\0"

        keystart = 7 * 4
        valuestart = keystart + len(keys) * 8
        id_offset_base = valuestart + len(keys) * 8
        str_offset_base = id_offset_base + len(ids)

        output = []
        output.append(struct.pack("I", 0x950412de))
        output.append(struct.pack("I", 0))
        output.append(struct.pack("I", len(keys)))
        output.append(struct.pack("I", keystart))
        output.append(struct.pack("I", valuestart))
        output.append(struct.pack("I", 0))
        output.append(struct.pack("I", 0))

        for i, k in enumerate(keys):
            off, length = offsets[i * 2]
            output.append(struct.pack("II", length, id_offset_base + off))
        for i, k in enumerate(keys):
            off, length = offsets[i * 2 + 1]
            output.append(struct.pack("II", length, str_offset_base + off))
        output.append(ids)
        output.append(strs)

        with open(mo_path, "wb") as f:
            f.write(b"".join(output))

    def translate(self, message: str) -> str:
        return self.translation.gettext(message)
