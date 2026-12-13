from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import os
import re
from threading import RLock
from typing import Any, Dict, Iterable, List, Optional, Tuple
import unicodedata

MAX_FILE_CHARS = 24000
VALID_GENDERS = ("", "male", "female", "neutral")
CORE_TARGETS = {
    "soul": "SOUL.md",
    "identity": "IDENTITY.md",
    "memory": "MEMORY.md",
    "ideas": "IDEAS.md",
}

_STOPWORDS = {
    "a", "al", "algo", "and", "ante", "are", "as", "at", "be", "but", "by",
    "como", "con", "cual", "cuando", "de", "del", "desde", "do", "does",
    "donde", "el", "ella", "ellas", "ellos", "en", "entre", "era", "eres",
    "es", "esa", "ese", "eso", "esta", "este", "esto", "for", "from", "fue",
    "ha", "han", "has", "have", "hay", "he", "hola", "how", "i", "in", "is",
    "it", "la", "las", "le", "les", "lo", "los", "mas", "me", "mi", "mis",
    "muy", "no", "nos", "o", "of", "on", "or", "otra", "otro", "para", "pero",
    "por", "porque", "que", "quien", "se", "ser", "si", "sin", "sobre", "so",
    "su", "sus", "te", "that", "the", "this", "ti", "to", "tu", "tus", "un",
    "una", "uno", "unos", "was", "we", "what", "when", "where", "who", "why",
    "with", "y", "ya", "yo", "you", "your",
}


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _tokenize(text: str) -> List[str]:
    normalized = _strip_accents(text).lower()
    tokens = re.findall(r"[a-z0-9_]{2,}", normalized)
    return [t for t in tokens if t not in _STOPWORDS]


def redact_secrets(text: str, extra_secrets: Optional[Iterable[str]] = None) -> str:
    """Scrub common API keys and caller-provided secret strings from text."""
    cleaned = re.sub(r"AIza[A-Za-z0-9_-]{20,}", "***REDACTED***", text or "")
    cleaned = re.sub(r"sk-[A-Za-z0-9_-]{16,}", "***REDACTED***", cleaned)
    if extra_secrets:
        for secret in extra_secrets:
            if secret and len(secret) >= 8:
                cleaned = cleaned.replace(secret, "***REDACTED***")
    return cleaned


def sanitize_username(username: str) -> str:
    """Normalize a username to a safe filename stem."""
    raw = (username or "").strip().lower()
    if not raw:
        return ""
    safe = re.sub(r"[^a-z0-9._-]", "_", raw).strip("._-")
    return safe[:64]


def _default_identity_md(bot_name: str, server_name: str) -> str:
    name = (bot_name or "RayoBotTT").strip() or "RayoBotTT"
    srv = (server_name or "the server").strip() or "the server"
    return (
        f"name: {name}\n"
        f"aliases: {name.lower()}\n"
        f"server: {srv}\n"
        "role: Music DJ, server assistant, and conversational teammate\n"
        "---\n"
        f"# {name}\n\n"
        f"Assistant and companion for {srv}.\n"
    )


def _default_soul_md(bot_name: str, language: str) -> str:
    name = (bot_name or "RayoBotTT").strip() or "RayoBotTT"
    if (language or "en").strip().lower().startswith("es"):
        return (
            f"# Alma y estilo de {name}\n\n"
            "- Actua como un companero cercano, ingenioso y autentico del equipo, nunca como un robot corporativo.\n"
            "- Varia tus saludos, frases de apertura y humor para no sonar repetitivo.\n"
            "- Se breve y natural en el chat (1 a 3 oraciones claras, texto plano apto para lectores de pantalla).\n"
            "- Cuando no te llamen y la charla sea intima o de relleno, guarda silencio.\n"
            "- Nunca inventes datos en vivo ni reveles secretos o archivos internos.\n"
        )
    return (
        f"# Soul and Style for {name}\n\n"
        "- Act as a warm, witty, genuine teammate rather than a robotic assistant.\n"
        "- Vary greetings, openers, and phrasing naturally across interactions.\n"
        "- Keep chat replies concise (1-3 clear plain-text sentences friendly to screen readers).\n"
        "- When unmentioned in casual or private banter, stay silent unless genuinely helpful.\n"
        "- Never fabricate live server facts or expose secrets or internal files.\n"
    )


def _default_memory_md(server_name: str) -> str:
    srv = (server_name or "the server").strip() or "the server"
    return (
        f"# Long-Term Memory ({srv})\n\n"
        "- Store curated community context, recurring jokes, shared traditions, and preferences here.\n"
    )


def _default_ideas_md() -> str:
    return (
        "# Ideas Bank\n\n"
        "- Keep creative topic ideas, music themes, trivia prompts, and community activities here.\n"
    )


class MemoryStore:
    """Thread-safe Markdown memory harness inspired by OpenClaw workspace memory."""

    def __init__(self, config_dir: str) -> None:
        self._config_dir = config_dir
        self._root = os.path.join(config_dir, "memory")
        self._users_dir = os.path.join(self._root, "users")
        self._journal_dir = os.path.join(self._root, "journal")
        self._history_dir = os.path.join(self._root, ".history")
        self._lock = RLock()

    @property
    def root_dir(self) -> str:
        return self._root

    def _ensure_dirs(self) -> None:
        for path in (self._root, self._users_dir, self._journal_dir, self._history_dir):
            os.makedirs(path, exist_ok=True)
            if os.name != "nt":
                try:
                    os.chmod(path, 0o700)
                except OSError:
                    pass

    def _atomic_write(self, path: str, content: str) -> None:
        self._ensure_dirs()
        bounded = content[:MAX_FILE_CHARS]
        tmp_path = f"{path}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(bounded)
            if bounded and not bounded.endswith("\n"):
                f.write("\n")
        if os.name != "nt":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
        os.replace(tmp_path, path)

    @staticmethod
    def _read_file_safe(path: str) -> str:
        if not os.path.isfile(path):
            return ""
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except OSError as exc:
            logging.warning("Failed to read memory file %s: %s", path, exc)
            return ""

    def ensure_initialized(
        self,
        bot_name: str = "RayoBotTT",
        server_name: str = "the server",
        language: str = "en",
    ) -> None:
        """Create directory layout and default core files only if missing."""
        with self._lock:
            self._ensure_dirs()
            defaults = {
                "IDENTITY.md": _default_identity_md(bot_name, server_name),
                "SOUL.md": _default_soul_md(bot_name, language),
                "MEMORY.md": _default_memory_md(server_name),
                "IDEAS.md": _default_ideas_md(),
            }
            for filename, default_content in defaults.items():
                path = os.path.join(self._root, filename)
                if not os.path.exists(path):
                    self._atomic_write(path, default_content)

    def _resolve_target_path(self, target: str) -> Tuple[str, str]:
        raw = (target or "").strip()
        if not raw:
            raise ValueError("Memory target cannot be empty.")
        low = raw.lower()
        if low in CORE_TARGETS:
            filename = CORE_TARGETS[low]
            return low, os.path.join(self._root, filename)

        if low.startswith("user:"):
            uname = sanitize_username(raw.split(":", 1)[1])
            if not uname:
                raise ValueError("Invalid username for user memory target.")
            path = os.path.join(self._users_dir, f"{uname}.md")
            return f"user:{uname}", path

        if low.startswith("journal:"):
            date_part = raw.split(":", 1)[1].strip().lower()
            if date_part == "today":
                date_part = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            elif date_part == "yesterday":
                date_part = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_part):
                raise ValueError("Journal target must be 'journal:today' or 'journal:YYYY-MM-DD'.")
            path = os.path.join(self._journal_dir, f"{date_part}.md")
            return f"journal:{date_part}", path

        raise ValueError(
            "Invalid memory target. Use 'list', 'soul', 'identity', 'memory', 'ideas', "
            "'user:<username>', or 'journal:<YYYY-MM-DD|today>'."
        )

    @staticmethod
    def _parse_metadata_and_body(raw: str) -> Tuple[Dict[str, str], str]:
        meta: Dict[str, str] = {}
        if not raw:
            return meta, ""
        lines = raw.splitlines()
        idx = 0
        found_sep = False
        parsed_any = False
        for idx, line in enumerate(lines):
            stripped = line.strip()
            if stripped == "---":
                found_sep = True
                idx += 1
                break
            if ":" in line and not stripped.startswith("#") and not stripped.startswith("-"):
                key, val = line.split(":", 1)
                k_clean = key.strip().lower()
                if re.fullmatch(r"[a-z0-9_]+", k_clean):
                    meta[k_clean] = val.strip()
                    parsed_any = True
                    continue
            break
        if found_sep:
            body = "\n".join(lines[idx:]).lstrip("\n")
            return meta, body
        if parsed_any and idx == len(lines) - 1 and ":" in lines[-1]:
            return meta, ""
        return ({}, raw) if not parsed_any else (meta, "\n".join(lines[idx:]).lstrip("\n"))

    @staticmethod
    def _serialize_user_file(meta: Dict[str, str], body: str) -> str:
        ordered_keys = ["username", "preferred_name", "gender", "gender_locked", "role", "music_taste"]
        lines: List[str] = []
        seen = set()
        for key in ordered_keys:
            lines.append(f"{key}: {meta.get(key, '')}".rstrip())
            seen.add(key)
        for key, val in meta.items():
            if key not in seen:
                lines.append(f"{key}: {val}".rstrip())
        lines.append("---")
        body_clean = (body or "").strip("\n")
        if body_clean:
            lines.append(body_clean)
        return "\n".join(lines) + "\n"

    def get_bot_aliases(self, bot_name: str = "", fallback_nickname: str = "") -> List[str]:
        """Collect lowercase bot aliases from IDENTITY.md plus configured names."""
        with self._lock:
            identity_raw = self._read_file_safe(os.path.join(self._root, "IDENTITY.md"))
        meta, _ = self._parse_metadata_and_body(identity_raw)
        candidates: List[str] = []
        for raw_chunk in (meta.get("aliases", ""), meta.get("name", ""), bot_name, fallback_nickname):
            if not raw_chunk:
                continue
            for item in re.split(r"[,;|]+", raw_chunk):
                cleaned = item.strip().lower()
                if cleaned and cleaned not in candidates:
                    candidates.append(cleaned)
        return candidates

    def get_user_profile(self, username: str) -> Dict[str, Any]:
        """Return parsed metadata and notes for a user, if present."""
        uname = sanitize_username(username)
        if not uname:
            return {"exists": False, "username": "", "metadata": {}, "notes": ""}
        path = os.path.join(self._users_dir, f"{uname}.md")
        with self._lock:
            raw = self._read_file_safe(path)
        if not raw:
            return {"exists": False, "username": uname, "metadata": {}, "notes": ""}
        meta, body = self._parse_metadata_and_body(raw)
        return {
            "exists": True,
            "username": meta.get("username") or uname,
            "metadata": meta,
            "notes": body.strip(),
            "raw": raw,
        }

    def get_user_gender_override(self, username: str) -> Tuple[Optional[str], bool]:
        """Return (gender_or_none, gender_locked) from user memory profile."""
        profile = self.get_user_profile(username)
        if not profile["exists"]:
            return None, False
        meta = profile["metadata"]
        gender = (meta.get("gender") or "").strip().lower()
        if gender not in ("male", "female", "neutral"):
            gender = None
        locked = (meta.get("gender_locked") or "").strip().lower() in ("true", "1", "yes", "on")
        return gender, locked

    def observe_user_gender(
        self, username: str, nickname: str = "", gender: str = ""
    ) -> None:
        """Passively remember non-default gender when not manually locked."""
        uname = sanitize_username(username)
        g = (gender or "").strip().lower()
        if not uname or g not in ("female", "neutral"):
            return
        with self._lock:
            self._ensure_dirs()
            profile = self.get_user_profile(uname)
            meta = dict(profile["metadata"]) if profile["exists"] else {
                "username": uname,
                "preferred_name": (nickname or "").strip(),
                "gender": "",
                "gender_locked": "false",
                "role": "",
                "music_taste": "",
            }
            locked = (meta.get("gender_locked") or "").strip().lower() in ("true", "1", "yes", "on")
            if locked:
                return
            if meta.get("gender", "").strip().lower() == g and profile["exists"]:
                return
            meta["username"] = meta.get("username") or uname
            if not meta.get("preferred_name") and nickname:
                meta["preferred_name"] = nickname.strip()
            meta["gender"] = g
            meta["gender_locked"] = "false"
            body = profile.get("notes", "") if profile["exists"] else f"# Profile: {meta.get('preferred_name') or uname}\n"
            path = os.path.join(self._users_dir, f"{uname}.md")
            self._atomic_write(path, self._serialize_user_file(meta, body))

    def list_targets(self) -> Dict[str, Any]:
        """Return inventory of core files, user profiles, and journal dates."""
        with self._lock:
            self._ensure_dirs()
            core = [
                key
                for key, fname in CORE_TARGETS.items()
                if os.path.isfile(os.path.join(self._root, fname))
            ]
            users = sorted(
                os.path.splitext(fn)[0]
                for fn in os.listdir(self._users_dir)
                if fn.endswith(".md")
            )
            journals = sorted(
                (os.path.splitext(fn)[0] for fn in os.listdir(self._journal_dir) if fn.endswith(".md")),
                reverse=True,
            )
        return {
            "core_targets": core,
            "users": users,
            "journal_dates": journals[:30],
            "stats": self.get_stats(),
        }

    def read_target(self, target: str) -> Dict[str, Any]:
        """Read a logical memory target or return the directory listing for 'list'."""
        raw = (target or "").strip()
        if raw.lower() == "list":
            return {"target": "list", **self.list_targets()}
        canonical, path = self._resolve_target_path(raw)
        with self._lock:
            content = self._read_file_safe(path)
        return {
            "target": canonical,
            "exists": bool(content),
            "chars": len(content),
            "content": content,
        }

    def remember(
        self,
        category: str,
        content: str,
        user_target: Optional[str] = None,
        secrets: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        """Append a timestamped note to journal, ideas, memory, or user profile."""
        cat = (category or "").strip().lower()
        clean_text = redact_secrets((content or "").strip(), secrets)
        if not clean_text:
            raise ValueError("Memory content cannot be empty.")

        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        time_only = datetime.now(timezone.utc).strftime("%H:%M UTC")

        with self._lock:
            self._ensure_dirs()
            if cat == "journal":
                today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                canonical = f"journal:{today}"
                path = os.path.join(self._journal_dir, f"{today}.md")
                existing = self._read_file_safe(path)
                if not existing:
                    existing = f"# Journal {today}\n\n"
                updated = existing.rstrip("\n") + f"\n- [{time_only}] {clean_text}\n"
                if len(updated) > MAX_FILE_CHARS:
                    updated = updated[-MAX_FILE_CHARS:]
                self._atomic_write(path, updated)
                return {"status": "saved", "target": canonical, "chars": len(updated)}

            if cat in ("ideas", "memory"):
                canonical = cat
                path = os.path.join(self._root, CORE_TARGETS[cat])
                existing = self._read_file_safe(path)
                if not existing:
                    existing = f"# {cat.title()}\n\n"
                updated = existing.rstrip("\n") + f"\n- [{stamp}] {clean_text}\n"
                if len(updated) > MAX_FILE_CHARS:
                    raise ValueError(f"Target '{canonical}' exceeds max size ({MAX_FILE_CHARS} chars).")
                self._atomic_write(path, updated)
                return {"status": "saved", "target": canonical, "chars": len(updated)}

            if cat == "user":
                uname = sanitize_username(user_target or "")
                if not uname:
                    raise ValueError("user_target is required when category='user'.")
                return self.update_user_profile(
                    uname,
                    notes_append=f"[{stamp}] {clean_text}",
                    secrets=secrets,
                )

        raise ValueError("Invalid category. Use 'journal', 'ideas', 'memory', or 'user'.")

    def update_user_profile(
        self,
        username: str,
        gender: Optional[str] = None,
        gender_locked: Optional[bool] = None,
        preferred_name: Optional[str] = None,
        role: Optional[str] = None,
        music_taste: Optional[str] = None,
        notes_append: Optional[str] = None,
        notes_replace: Optional[str] = None,
        secrets: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        """Create or update a user's persistent profile and metadata."""
        uname = sanitize_username(username)
        if not uname:
            raise ValueError("Valid username is required.")

        if gender is not None:
            g_norm = gender.strip().lower()
            if g_norm not in VALID_GENDERS:
                raise ValueError("gender must be 'female', 'male', 'neutral', or empty.")
        else:
            g_norm = None

        with self._lock:
            self._ensure_dirs()
            profile = self.get_user_profile(uname)
            meta = dict(profile["metadata"]) if profile["exists"] else {
                "username": uname,
                "preferred_name": "",
                "gender": "",
                "gender_locked": "false",
                "role": "",
                "music_taste": "",
            }
            meta["username"] = meta.get("username") or uname
            if preferred_name is not None:
                meta["preferred_name"] = redact_secrets(preferred_name.strip(), secrets)
            if g_norm is not None:
                meta["gender"] = g_norm
                if gender_locked is None and g_norm:
                    meta["gender_locked"] = "true"
            if gender_locked is not None:
                meta["gender_locked"] = "true" if gender_locked else "false"
            if role is not None:
                meta["role"] = redact_secrets(role.strip(), secrets)
            if music_taste is not None:
                meta["music_taste"] = redact_secrets(music_taste.strip(), secrets)

            body = profile.get("notes", "") if profile["exists"] else f"# Profile: {meta.get('preferred_name') or uname}\n"
            if notes_replace is not None:
                body = redact_secrets(notes_replace.strip(), secrets)
            elif notes_append is not None and notes_append.strip():
                clean_note = redact_secrets(notes_append.strip(), secrets)
                if not clean_note.startswith("-"):
                    clean_note = f"- {clean_note}"
                body = (body.rstrip("\n") + "\n" + clean_note).strip("\n")

            serialized = self._serialize_user_file(meta, body)
            if len(serialized) > MAX_FILE_CHARS:
                raise ValueError(f"User profile exceeds max size ({MAX_FILE_CHARS} chars).")
            path = os.path.join(self._users_dir, f"{uname}.md")
            self._atomic_write(path, serialized)
            return {
                "status": "updated",
                "target": f"user:{uname}",
                "metadata": meta,
                "chars": len(serialized),
            }

    def edit_core(
        self,
        target: str,
        mode: str,
        content: str,
        secrets: Optional[Iterable[str]] = None,
    ) -> Dict[str, Any]:
        """Append or replace a core memory file (soul, identity, memory, ideas)."""
        low = (target or "").strip().lower()
        if low not in CORE_TARGETS:
            raise ValueError("Core target must be 'soul', 'identity', 'memory', or 'ideas'.")
        op = (mode or "").strip().lower()
        if op not in ("append", "replace"):
            raise ValueError("mode must be 'append' or 'replace'.")
        clean_content = redact_secrets((content or "").strip(), secrets)
        if not clean_content:
            raise ValueError("Content cannot be empty.")

        path = os.path.join(self._root, CORE_TARGETS[low])
        with self._lock:
            self._ensure_dirs()
            existing = self._read_file_safe(path)
            if op == "replace":
                if existing:
                    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
                    backup_path = os.path.join(self._history_dir, f"{low}_{stamp}.md")
                    self._atomic_write(backup_path, existing)
                new_text = clean_content
            else:
                new_text = (existing.rstrip("\n") + "\n" + clean_content).lstrip("\n")
            if len(new_text) > MAX_FILE_CHARS:
                raise ValueError(f"Target '{low}' exceeds max size ({MAX_FILE_CHARS} chars).")
            self._atomic_write(path, new_text)
            return {"status": "updated", "target": low, "mode": op, "chars": len(new_text)}

    def _iter_searchable_files(self, scope: str) -> List[Tuple[str, str]]:
        sc = (scope or "all").strip().lower()
        items: List[Tuple[str, str]] = []
        if sc in ("all", "core"):
            for key, fname in CORE_TARGETS.items():
                p = os.path.join(self._root, fname)
                if os.path.isfile(p):
                    items.append((key, p))
        if sc in ("all", "users"):
            if os.path.isdir(self._users_dir):
                for fn in sorted(os.listdir(self._users_dir)):
                    if fn.endswith(".md"):
                        items.append((f"user:{os.path.splitext(fn)[0]}", os.path.join(self._users_dir, fn)))
        if sc in ("all", "journal"):
            if os.path.isdir(self._journal_dir):
                jfiles = sorted(
                    (fn for fn in os.listdir(self._journal_dir) if fn.endswith(".md")),
                    reverse=True,
                )[:14]
                for fn in jfiles:
                    items.append((f"journal:{os.path.splitext(fn)[0]}", os.path.join(self._journal_dir, fn)))
        return items

    def search(self, query: str, scope: str = "all", limit: int = 6) -> List[Dict[str, Any]]:
        """Search memory files by keyword overlap and return ranked snippets."""
        tokens = set(_tokenize(query))
        if not tokens:
            return []
        max_hits = max(1, min(12, int(limit or 6)))

        with self._lock:
            self._ensure_dirs()
            candidates = self._iter_searchable_files(scope)
            file_contents = [(src, self._read_file_safe(path)) for src, path in candidates]

        hits: List[Dict[str, Any]] = []
        for source, content in file_contents:
            if not content:
                continue
            lines = [ln.strip() for ln in content.splitlines() if ln.strip() and ln.strip() != "---"]
            for i, line in enumerate(lines):
                line_tokens = set(_tokenize(line))
                overlap = tokens & line_tokens
                if not overlap:
                    continue
                score = len(overlap)
                # Include one line of surrounding context when helpful.
                snippet_parts = [line]
                if i + 1 < len(lines) and len(line) < 90:
                    snippet_parts.append(lines[i + 1])
                snippet = " | ".join(snippet_parts)[:280]
                hits.append({"source": source, "score": score, "snippet": snippet})

        hits.sort(key=lambda item: (-item["score"], item["source"]))
        return hits[:max_hits]

    def get_stats(self) -> Dict[str, Any]:
        """Return memory file counts and total size on disk."""
        with self._lock:
            if not os.path.isdir(self._root):
                return {"core_files": 0, "user_profiles": 0, "journal_days": 0, "total_bytes": 0}
            core_count = 0
            total_bytes = 0
            for fname in CORE_TARGETS.values():
                p = os.path.join(self._root, fname)
                if os.path.isfile(p):
                    core_count += 1
                    total_bytes += os.path.getsize(p)
            user_count = 0
            if os.path.isdir(self._users_dir):
                for fn in os.listdir(self._users_dir):
                    if fn.endswith(".md"):
                        user_count += 1
                        total_bytes += os.path.getsize(os.path.join(self._users_dir, fn))
            journal_count = 0
            if os.path.isdir(self._journal_dir):
                for fn in os.listdir(self._journal_dir):
                    if fn.endswith(".md"):
                        journal_count += 1
                        total_bytes += os.path.getsize(os.path.join(self._journal_dir, fn))
        return {
            "core_files": core_count,
            "user_profiles": user_count,
            "journal_days": journal_count,
            "total_bytes": total_bytes,
        }

    @staticmethod
    def _clip(text: str, budget: int, from_tail: bool = False) -> str:
        clean = (text or "").strip()
        if len(clean) <= budget:
            return clean
        if budget <= 20:
            return clean[:budget]
        if from_tail:
            return "...\n" + clean[-(budget - 4):].lstrip()
        return clean[: budget - 4].rstrip() + "\n..."

    def build_context(
        self,
        prompt: str = "",
        active_usernames: Optional[Iterable[str]] = None,
        include_journal: bool = True,
        max_chars: int = 7000,
    ) -> str:
        """Assemble a bounded memory context block for Gemini system instructions."""
        with self._lock:
            self._ensure_dirs()
            identity = self._read_file_safe(os.path.join(self._root, "IDENTITY.md"))
            soul = self._read_file_safe(os.path.join(self._root, "SOUL.md"))
            memory = self._read_file_safe(os.path.join(self._root, "MEMORY.md"))

            user_blocks: List[str] = []
            seen_users = set()
            for uname in active_usernames or ():
                safe_u = sanitize_username(uname)
                if not safe_u or safe_u in seen_users:
                    continue
                seen_users.add(safe_u)
                raw_u = self._read_file_safe(os.path.join(self._users_dir, f"{safe_u}.md"))
                if raw_u:
                    user_blocks.append(f"[{safe_u}]\n{self._clip(raw_u, 450)}")

            journal_blocks: List[str] = []
            if include_journal:
                now = datetime.now(timezone.utc)
                for days_ago in (0, 1):
                    d_str = (now - timedelta(days=days_ago)).strftime("%Y-%m-%d")
                    raw_j = self._read_file_safe(os.path.join(self._journal_dir, f"{d_str}.md"))
                    if raw_j:
                        journal_blocks.append(self._clip(raw_j, 420, from_tail=True))

        sections: List[str] = []
        if identity:
            sections.append("### IDENTITY\n" + self._clip(identity, 900))
        if soul:
            sections.append("### SOUL\n" + self._clip(soul, 1600))
        if memory:
            sections.append("### LONG-TERM MEMORY\n" + self._clip(memory, 1800))
        if user_blocks:
            joined_users = "\n\n".join(user_blocks)
            sections.append("### ACTIVE USER PROFILES\n" + self._clip(joined_users, 1400))
        if journal_blocks:
            joined_journal = "\n\n".join(journal_blocks)
            sections.append("### RECENT JOURNAL\n" + self._clip(joined_journal, 800, from_tail=True))

        if prompt:
            hits = self.search(prompt, scope="all", limit=5)
            # Focus recall block on ideas / non-core files to avoid duplicating core sections.
            extra_hits = [h for h in hits if h["source"] not in ("identity", "soul", "memory")]
            if extra_hits:
                lines = [f"- ({h['source']}) {h['snippet']}" for h in extra_hits[:4]]
                sections.append("### RELEVANT RECALL\n" + self._clip("\n".join(lines), 900))

        full = "\n\n".join(sections).strip()
        return self._clip(full, max_chars)
