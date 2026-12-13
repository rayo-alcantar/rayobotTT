from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import logging
import re
from threading import Lock
import time
from typing import Any, Deque, Dict, List, Optional, TYPE_CHECKING
import unicodedata

from bot import app_vars
from bot.TeamTalk.structs import Message, UserType

if TYPE_CHECKING:
    from bot.commands import CommandProcessor

_QUESTION_STARTERS = (
    "alguien sabe",
    "anyone know",
    "como ",
    "como?",
    "cual ",
    "cuando ",
    "donde ",
    "does anyone",
    "how can",
    "how do",
    "how to",
    "por que",
    "pueden ",
    "puedo ",
    "que es",
    "que opinan",
    "que piensan",
    "quien ",
    "recomiend",
    "recommend",
    "sabes ",
    "saben ",
    "what is",
    "who knows",
    "why does",
)

_FILLER_WORDS = {
    "ah",
    "ahi",
    "aj",
    "aja",
    "ay",
    "bye",
    "chao",
    "claro",
    "dale",
    "eh",
    "em",
    "hm",
    "hmm",
    "j",
    "k",
    "listo",
    "lmao",
    "lol",
    "mmm",
    "nmms",
    "no",
    "nop",
    "nope",
    "oh",
    "ok",
    "oki",
    "okis",
    "ola",
    "oye",
    "pues",
    "si",
    "sii",
    "siii",
    "sip",
    "simon",
    "sale",
    "va",
    "vale",
    "wow",
    "ya",
    "yep",
    "yes",
}


def _strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text or "")
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


class ChannelChatManager:
    """Manages selective, context-aware AI participation in TeamTalk channel chat."""

    def __init__(self, command_processor: CommandProcessor) -> None:
        self.cp = command_processor
        self._lock = Lock()
        self._channel_locks: Dict[int, Lock] = {}
        self._transcripts: Dict[int, Deque[Dict[str, Any]]] = {}
        self._last_reply_at: Dict[int, float] = {}
        self._last_spontaneous_at: Dict[int, float] = {}
        self._pending_seq: Dict[int, int] = {}
        self._debounce_seconds: float = 0.8
        self._active_window_seconds: float = 45.0
        self._mention_anti_flood_seconds: float = 2.0

    def _get_channel_lock(self, channel_id: int) -> Lock:
        with self._lock:
            lock = self._channel_locks.get(channel_id)
            if lock is None:
                lock = Lock()
                self._channel_locks[channel_id] = lock
            return lock

    @staticmethod
    def is_direct_mention(text: str, aliases: List[str]) -> bool:
        """Return True if the message explicitly addresses one of the bot's aliases."""
        norm_text = _strip_accents(text).lower()
        if not norm_text:
            return False
        for alias in aliases:
            clean_alias = _strip_accents(str(alias or "")).strip().lower()
            if len(clean_alias) < 2:
                continue
            pattern = rf"(?<![a-z0-9_]){re.escape(clean_alias)}(?![a-z0-9_])"
            if re.search(pattern, norm_text):
                return True
        return False

    @staticmethod
    def is_low_signal_noise(text: str) -> bool:
        """Filter out laughter, single-word reactions, emojis, and micro-utterances."""
        stripped = (text or "").strip()
        if not stripped:
            return True
        norm = _strip_accents(stripped).lower()
        alnum = re.findall(r"[a-z0-9]+", norm)
        if not alnum:
            return True
        joined = "".join(alnum)
        if len(joined) < 3:
            return True
        if re.fullmatch(r"(?:j+a+|h+a+|j+e+|x+d+|k+)+", joined):
            return True
        if len(alnum) == 1 and alnum[0] in _FILLER_WORDS:
            return True
        if len(alnum) <= 2 and all(tok in _FILLER_WORDS for tok in alnum):
            return True
        return False

    @staticmethod
    def _has_question_cue(text: str) -> bool:
        if "?" in text or "\u00bf" in text:
            return True
        norm = _strip_accents(text).strip().lower()
        return any(norm.startswith(prefix) for prefix in _QUESTION_STARTERS)

    @staticmethod
    def is_channel_allowed(
        channel_id: int, channel_path: str, allowed_channels: List[str]
    ) -> bool:
        """Check whether channel chat is permitted in the given channel."""
        if not allowed_channels:
            return True
        norm_path = (channel_path or "").strip().lower().rstrip("/") or "/"
        leaf_name = norm_path.split("/")[-1] if norm_path != "/" else "/"
        cid_str = str(channel_id)
        for entry in allowed_channels:
            raw = str(entry or "").strip().lower()
            if not raw:
                continue
            if raw == cid_str:
                return True
            entry_norm = raw.rstrip("/") or "/"
            if entry_norm == norm_path or entry_norm == leaf_name:
                return True
        return False

    def _collect_aliases(self, settings: Dict[str, Any]) -> List[str]:
        aliases: List[str] = []
        for item in settings.get("channel_chat_aliases") or []:
            clean = str(item or "").strip().lower()
            if clean and clean not in aliases:
                aliases.append(clean)

        bot_name, _ = self.cp.ai_toolbox._get_bot_and_server_names()
        fallback_nick = getattr(getattr(self.cp.config, "teamtalk", None), "nickname", "") or ""
        mem_store = getattr(self.cp, "memory_store", None)
        if mem_store is not None:
            for item in mem_store.get_bot_aliases(bot_name, fallback_nick):
                if item and item not in aliases:
                    aliases.append(item)
        else:
            for item in (bot_name, fallback_nick):
                clean = str(item or "").strip().lower()
                if clean and clean not in aliases:
                    aliases.append(clean)
        return aliases

    def record_bot_message(self, channel_id: int, text: str) -> None:
        """Record a bot message in the channel transcript."""
        clean = (text or "").strip()
        if not clean:
            return
        bot_name, _ = self.cp.ai_toolbox._get_bot_and_server_names()
        now_str = datetime.now(timezone.utc).strftime("%H:%M")
        with self._lock:
            transcript = self._transcripts.setdefault(channel_id, deque(maxlen=25))
            transcript.append(
                {
                    "ts": now_str,
                    "user_id": 0,
                    "nickname": bot_name,
                    "username": "",
                    "gender": "neutral",
                    "is_admin": True,
                    "text": clean,
                    "is_bot": True,
                }
            )
            self._last_reply_at[channel_id] = time.monotonic()

    def _resolve_channel_path(self, channel_id: int, fallback_name: str) -> str:
        try:
            raw_path = self.cp.ttclient.tt.getChannelPath(channel_id)
            if isinstance(raw_path, (bytes, bytearray)):
                decoded = bytes(raw_path).decode("utf-8", errors="ignore").strip()
            else:
                decoded = str(raw_path or "").strip()
            if decoded:
                return decoded
        except Exception:
            pass
        if fallback_name:
            return f"/{fallback_name.strip('/')}/"
        return "/"

    def handle_channel_message(self, message: Message) -> Optional[str]:
        """Evaluate an incoming channel message and reply only when appropriate."""
        try:
            settings = self.cp.ai_toolbox._load_settings()
            if not settings.get("channel_chat_enabled", False):
                return None

            if not message or not getattr(message, "user", None):
                return None
            text = (message.text or "").strip()
            if not text:
                return None

            user = message.user
            try:
                my_id = int(self.cp.ttclient.tt.getMyUserID())
            except Exception:
                my_id = -1
            bot_uname = (getattr(self.cp.config.teamtalk, "username", "") or "").strip().lower()
            uname_low = (getattr(user, "username", "") or "").strip().lower()
            if getattr(user, "id", -2) == my_id or (bot_uname and uname_low == bot_uname):
                return None
            if app_vars.app_name in (getattr(user, "client_name", "") or ""):
                return None
            if getattr(user, "is_banned", False):
                return None

            channel = getattr(message, "channel", None)
            channel_id = int(getattr(channel, "id", 0) or 0)
            channel_name = (getattr(channel, "name", "") or "").strip()
            if isinstance(channel_name, (bytes, bytearray)):
                channel_name = bytes(channel_name).decode("utf-8", errors="ignore").strip()
            channel_path = self._resolve_channel_path(channel_id, channel_name)

            allowed_channels = list(settings.get("channel_chat_allowed_channels") or [])
            if not self.is_channel_allowed(channel_id, channel_path, allowed_channels):
                return None

            gender = self.cp.ai_toolbox._resolve_user_gender(
                int(getattr(user, "id", 0) or 0),
                getattr(user, "username", "") or "",
                getattr(user, "gender", 0),
            )
            is_admin = bool(
                getattr(user, "is_admin", False)
                or getattr(user, "type", None) == UserType.Admin
            )

            now_str = datetime.now(timezone.utc).strftime("%H:%M")
            with self._lock:
                transcript = self._transcripts.setdefault(channel_id, deque(maxlen=25))
                transcript.append(
                    {
                        "ts": now_str,
                        "user_id": int(getattr(user, "id", 0) or 0),
                        "nickname": getattr(user, "nickname", "") or getattr(user, "username", "") or "User",
                        "username": getattr(user, "username", "") or "",
                        "gender": gender,
                        "is_admin": is_admin,
                        "text": text,
                        "is_bot": False,
                    }
                )
                seq = self._pending_seq.get(channel_id, 0) + 1
                self._pending_seq[channel_id] = seq

            aliases = self._collect_aliases(settings)
            mentioned = self.is_direct_mention(text, aliases)
            mode = str(settings.get("channel_chat_mode") or "smart").strip().lower()

            if mode == "mentions_only" and not mentioned:
                return None

            if not mentioned and self.is_low_signal_noise(text):
                return None

            now_mono = time.monotonic()
            with self._lock:
                last_reply = self._last_reply_at.get(channel_id, 0.0)
                last_spont = self._last_spontaneous_at.get(channel_id, 0.0)

            cooldown_sec = float(settings.get("channel_chat_cooldown_sec") or 12)
            spont_cooldown_sec = float(settings.get("channel_chat_spontaneous_cooldown_sec") or 75)
            in_active_window = last_reply > 0.0 and (now_mono - last_reply) <= self._active_window_seconds

            if mentioned:
                if last_reply > 0.0 and (now_mono - last_reply) < self._mention_anti_flood_seconds:
                    return None
            else:
                if in_active_window:
                    effective_cd = min(cooldown_sec, 4.0) if self._has_question_cue(text) else cooldown_sec
                    if (now_mono - last_reply) < effective_cd:
                        return None
                else:
                    if last_spont > 0.0 and (now_mono - last_spont) < spont_cooldown_sec:
                        return None
                    has_q = self._has_question_cue(text)
                    substantive = len(text) >= 18 and len(text.split()) >= 4
                    if not (has_q or substantive):
                        return None

            if not mentioned and self._debounce_seconds > 0.0:
                time.sleep(self._debounce_seconds)
                with self._lock:
                    if self._pending_seq.get(channel_id) != seq:
                        return None

            ch_lock = self._get_channel_lock(channel_id)
            with ch_lock:
                settings = self.cp.ai_toolbox._load_settings()
                if not settings.get("channel_chat_enabled", False):
                    return None

                now_mono = time.monotonic()
                with self._lock:
                    last_reply = self._last_reply_at.get(channel_id, 0.0)
                    last_spont = self._last_spontaneous_at.get(channel_id, 0.0)
                    transcript_snapshot = list(self._transcripts.get(channel_id, ()))[-15:]

                if mentioned:
                    if last_reply > 0.0 and (now_mono - last_reply) < self._mention_anti_flood_seconds:
                        return None
                else:
                    in_active_window = (
                        last_reply > 0.0 and (now_mono - last_reply) <= self._active_window_seconds
                    )
                    if in_active_window:
                        effective_cd = min(cooldown_sec, 4.0) if self._has_question_cue(text) else cooldown_sec
                        if (now_mono - last_reply) < effective_cd:
                            return None
                    elif last_spont > 0.0 and (now_mono - last_spont) < spont_cooldown_sec:
                        return None

                active_usernames = []
                for entry in transcript_snapshot:
                    u_name = (entry.get("username") or "").strip()
                    if u_name and u_name not in active_usernames:
                        active_usernames.append(u_name)

                reply = self.cp.gemini_client.ask_channel(
                    channel_name=channel_path or channel_name or "/",
                    transcript=transcript_snapshot,
                    trigger_text=text,
                    mentioned=mentioned,
                    user=user,
                    user_gender=gender,
                    is_admin=is_admin,
                    toolbox=self.cp.ai_toolbox,
                    active_usernames=active_usernames,
                    in_active_window=in_active_window,
                )
                if not reply:
                    return None

                self.cp.ttclient.send_message(reply, type=2)
                self.record_bot_message(channel_id, reply)
                if not mentioned:
                    with self._lock:
                        self._last_spontaneous_at[channel_id] = time.monotonic()
                return reply
        except Exception as exc:
            logging.error("Channel chat handling failed: %s", exc, exc_info=True)
            return None
