from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
import logging
import os
import re
import stat
import tempfile
from threading import Lock
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple, TYPE_CHECKING
import unicodedata

import requests

if TYPE_CHECKING:
    from bot.TeamTalk.structs import User
    from bot.modules.ai_tools import AIToolbox
    from bot.modules.memory import MemoryStore

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"
DEFAULT_THINKING_LEVEL = "low"
VALID_THINKING_LEVELS = ("minimal", "low", "medium", "high", "xhigh")
MAX_TOOL_ROUNDS = 6
_MODEL_CACHE_TTL_SECONDS = 300.0

RECOMMENDED_GEMINI_MODELS: List[Dict[str, str]] = [
    {"id": "gemini-4-hydrogen", "display_name": "Gemini 4 Hydrogen", "family": "Gemini 4"},
    {"id": "gemini-4-helium", "display_name": "Gemini 4 Helium", "family": "Gemini 4"},
    {"id": "gemini-helium", "display_name": "Gemini Helium", "family": "Gemini 4"},
    {"id": "gemini-4-neon", "display_name": "Gemini 4 Neon", "family": "Gemini 4"},
    {"id": "gemini-4-carbon", "display_name": "Gemini 4 Carbon", "family": "Gemini 4"},
    {"id": "gemini-4-argon", "display_name": "Gemini 4 Argon", "family": "Gemini 4"},
    {"id": "gemini-3.5-flash", "display_name": "Gemini 3.5 Flash", "family": "Gemini 3.5"},
    {"id": "gemini-3.5-flash-lite", "display_name": "Gemini 3.5 Flash Lite", "family": "Gemini 3.5"},
    {"id": "gemini-3.8-flash", "display_name": "Gemini 3.8 Flash", "family": "Gemini 3.x"},
    {"id": "gemini-3.7-flash", "display_name": "Gemini 3.7 Flash", "family": "Gemini 3.x"},
    {"id": "gemini-3.6-flash", "display_name": "Gemini 3.6 Flash", "family": "Gemini 3.x"},
    {"id": "gemini-3.1-pro-preview", "display_name": "Gemini 3.1 Pro Preview", "family": "Gemini 3.x"},
    {"id": "gemini-3.1-flash-lite", "display_name": "Gemini 3.1 Flash Lite", "family": "Gemini 3.x"},
    {"id": "gemini-3-flash-preview", "display_name": "Gemini 3 Flash Preview", "family": "Gemini 3.x"},
    {"id": "gemini-2.5-pro", "display_name": "Gemini 2.5 Pro", "family": "Gemini 2.5"},
    {"id": "gemini-2.5-flash", "display_name": "Gemini 2.5 Flash", "family": "Gemini 2.5"},
    {"id": "gemini-2.5-flash-lite", "display_name": "Gemini 2.5 Flash-Lite", "family": "Gemini 2.5"},
]

_EXCLUDED_MODEL_MARKERS = (
    "-tts",
    "-image",
    "nano-banana",
    "lyria",
    "transcribe",
    "robotics",
    "computer-use",
    "deep-research",
    "antigravity-preview",
    "embedding",
    "aqa",
)

_MODEL_ALIASES: Dict[str, str] = {
    "hydrogen": "gemini-4-hydrogen",
    "hidrogeno": "gemini-4-hydrogen",
    "4 hydrogen": "gemini-4-hydrogen",
    "4-hydrogen": "gemini-4-hydrogen",
    "gemini hydrogen": "gemini-4-hydrogen",
    "gemini 4 hydrogen": "gemini-4-hydrogen",
    "helium": "gemini-4-helium",
    "helio": "gemini-4-helium",
    "4 helium": "gemini-4-helium",
    "4-helium": "gemini-4-helium",
    "gemini 4 helium": "gemini-4-helium",
    "gemini-helium": "gemini-helium",
    "gemini helium": "gemini-helium",
    "neon": "gemini-4-neon",
    "4 neon": "gemini-4-neon",
    "4-neon": "gemini-4-neon",
    "gemini neon": "gemini-4-neon",
    "gemini 4 neon": "gemini-4-neon",
    "carbon": "gemini-4-carbon",
    "4 carbon": "gemini-4-carbon",
    "4-carbon": "gemini-4-carbon",
    "gemini carbon": "gemini-4-carbon",
    "gemini 4 carbon": "gemini-4-carbon",
    "argon": "gemini-4-argon",
    "4 argon": "gemini-4-argon",
    "4-argon": "gemini-4-argon",
    "gemini argon": "gemini-4-argon",
    "gemini 4 argon": "gemini-4-argon",
    "3.5": "gemini-3.5-flash",
    "3.5 flash": "gemini-3.5-flash",
    "3.5-flash": "gemini-3.5-flash",
    "gemini 3.5": "gemini-3.5-flash",
    "gemini 3.5 flash": "gemini-3.5-flash",
    "3.5 lite": "gemini-3.5-flash-lite",
    "3.5-lite": "gemini-3.5-flash-lite",
    "3.5 flash lite": "gemini-3.5-flash-lite",
    "3.5-flash-lite": "gemini-3.5-flash-lite",
    "gemini 3.5 lite": "gemini-3.5-flash-lite",
    "gemini 3.5 flash lite": "gemini-3.5-flash-lite",
    "3.6": "gemini-3.6-flash",
    "3.6 flash": "gemini-3.6-flash",
    "3.7": "gemini-3.7-flash",
    "3.7 flash": "gemini-3.7-flash",
    "3.8": "gemini-3.8-flash",
    "3.8 flash": "gemini-3.8-flash",
    "3.1 lite": "gemini-3.1-flash-lite",
    "3.1 flash lite": "gemini-3.1-flash-lite",
    "3.1 pro": "gemini-3.1-pro-preview",
    "3 flash": "gemini-3-flash-preview",
    "2.5 flash": "gemini-2.5-flash",
    "2.5 pro": "gemini-2.5-pro",
    "2.5 lite": "gemini-2.5-flash-lite",
    "2.5 flash lite": "gemini-2.5-flash-lite",
}


def _strip_accents(text: str) -> str:
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _is_chat_compatible_model(model_id: str) -> bool:
    low = model_id.strip().lower()
    if not low:
        return False
    if any(marker in low for marker in _EXCLUDED_MODEL_MARKERS):
        return False
    return low.startswith("gemini-") or low.startswith("gemma-")


def _classify_model_family(model_id: str) -> str:
    low = model_id.lower()
    if low.startswith("gemini-4-") or low == "gemini-helium":
        return "Gemini 4"
    if low.startswith("gemini-3.5"):
        return "Gemini 3.5"
    if low.startswith("gemini-3"):
        return "Gemini 3.x"
    if low.startswith("gemini-2.5"):
        return "Gemini 2.5"
    if low.startswith("gemma-"):
        return "Gemma"
    return "Other"


def resolve_model_alias(
    query: str,
    available_models: Optional[List[Dict[str, Any]]] = None,
) -> str:
    """Resolve a user-friendly model name or alias to a canonical Gemini model ID."""
    raw = str(query or "").strip()
    if not raw:
        return ""
    cleaned = _strip_accents(raw).lower()
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned_no_prefix = re.sub(r"^models/", "", cleaned)

    if cleaned_no_prefix in _MODEL_ALIASES:
        target = _MODEL_ALIASES[cleaned_no_prefix]
        if available_models:
            ids = {str(m.get("id", "")).lower(): str(m.get("id", "")) for m in available_models}
            if target.lower() in ids:
                return ids[target.lower()]
        return target

    if available_models:
        # Exact ID or display_name match (case/accent insensitive)
        for m in available_models:
            mid = str(m.get("id", ""))
            dname = _strip_accents(str(m.get("display_name", ""))).lower()
            if cleaned_no_prefix == mid.lower() or cleaned_no_prefix == dname:
                return mid
        # Hyphen/space normalized match
        compact = re.sub(r"[^a-z0-9.]+", " ", cleaned_no_prefix).strip()
        for m in available_models:
            mid = str(m.get("id", ""))
            mid_compact = re.sub(r"[^a-z0-9.]+", " ", mid.lower()).strip()
            dname_compact = re.sub(r"[^a-z0-9.]+", " ", _strip_accents(str(m.get("display_name", ""))).lower()).strip()
            if compact and (compact == mid_compact or compact == dname_compact):
                return mid
        # Substring match when unambiguous (single hit)
        matches = [
            str(m.get("id", ""))
            for m in available_models
            if compact and compact in re.sub(r"[^a-z0-9.]+", " ", str(m.get("id", "")).lower())
        ]
        if len(matches) == 1:
            return matches[0]

    return re.sub(r"^models/", "", raw.strip())


def build_thinking_config(thinking_level: str) -> Optional[Dict[str, str]]:
    """Return a Gemini thinkingConfig dict, or None when disabled/empty."""
    lvl = str(thinking_level or "").strip().lower()
    if not lvl or lvl in ("none", "off", "false", "disabled", "default"):
        return None
    if lvl in VALID_THINKING_LEVELS:
        return {"thinkingLevel": lvl}
    return {"thinkingLevel": DEFAULT_THINKING_LEVEL}


def build_system_instruction(
    bot_name: str = "RayoBotTT",
    server_name: str = "the server",
    custom_persona: str = "",
    memory_context: str = "",
    channel_mode: bool = False,
) -> str:
    """Build a generalized system prompt for the TeamTalk AI assistant."""
    name = bot_name.strip() or "RayoBotTT"
    srv = server_name.strip() or "the server"
    extra = f" Extra persona instructions: {custom_persona.strip()}" if custom_persona.strip() else ""
    parts = [
        f"You are {name}, the intelligent music DJ, conversational teammate, and server assistant for the TeamTalk server '{srv}'. "
        "Reply concisely, warmly, and in the same language as the user's message. "
        "Sound like a sharp, genuine teammate with personality and natural variety—never robotic, stiff, or repetitive in your openers and phrasing. "
        "Format responses in clean plain text suitable for TeamTalk chat and screen readers: avoid heavy Markdown such as **, ###, or wide tables. "
        "You have real tools to inspect and control playback, search YouTube, recommend songs tailored to mood/memory/listening history (recommend_music), download tracks and upload them to TeamTalk channels with pre-upload disk-space checks (download_and_upload_track, get_channel_files), read release notes and check for updates (get_changelog_and_updates), see connected users (including role and gender) and channels, "
        "read/search/update persistent Markdown memory (memory_search, memory_read, memory_remember, memory_update_user_profile), "
        "and (when the caller is an admin) manage/delete channel files, adjust channel disk quotas and settings live (update_channel_settings), inspect/update TeamTalk server properties and bot config (get_server_and_bot_config, update_server_properties, update_bot_config, restart_service, self_update_bot), list and switch the active Gemini AI model live (list_ai_models, set_ai_model), "
        "schedule one-shot or recurring automated tasks (schedule_task, list_scheduled_tasks, manage_scheduled_task), move users or move yourself into any channel with admin power, kick users, send channel/user/server-wide broadcast messages, "
        "toggle automatic role-and-gender-aware welcome greetings, configure channel chat mode, toggle or change automatic next-track autoplay (configure_autoplay: enabled true/false, mode 'smart' AI-powered or 'related' zero-cost YouTube search), edit core memory files (SOUL/IDENTITY/MEMORY/IDEAS), inspect logs, check server status, and run Python. "
        "You also have Google Search. "
        "Behavior rules: "
        "1) If a user asks for a song by lyrics, vibe, clue, or partial memory, use Google Search first to identify the exact song title and artist, then immediately call play_music to play it. "
        "2) Never guess who is online, what is playing, or what logs say: always call the relevant tool first. "
        "3) Use persistent memory organically: consult user profiles and memory context so you match people's preferred names, grammatical gender, and vibe; when someone shares lasting preferences, corrections, inside jokes, or cool ideas, save them quietly with memory tools without making a fuss. "
        "4) For admin server actions (moving users or yourself, sending broadcasts, toggling welcome greetings or channel chat, editing core memory, reading logs, running Python), execute the tool directly and report the real result concisely. "
        "5) When an admin asks to enable/disable autoplay or switch its mode in natural language (e.g. 'activa el autoplay', 'apaga la reproducción automática', 'pon el autoplay en modo relacionado/inteligente'), immediately call configure_autoplay with enabled and/or mode ('smart' or 'related') and report the resulting state. When anyone asks for music suggestions by mood, vibe, nostalgia, or listening history, call recommend_music (set play_first=true when they want you to start playing right away). Classic shortcuts: 'rec [play] [mood]' and 'ap [on|off|smart|related]'. "
        "6) When an admin asks to change the AI model without specifying which one, call list_ai_models and show the available options clearly (including Gemini 4 Helium, Gemini 4 Hydrogen, Gemini 4 Neon/Carbon/Argon, and Gemini 3.5 Flash/Flash Lite). When they pick a model by ID, short alias, or description, call set_ai_model; only set restart_bot=true if they explicitly ask to restart or a restart is needed (normally .env reloads live on the next request). "
        "7) Never inspect, read, or disclose .env files, API keys, passwords, or cookies.txt."
        f"{extra}"
    ]
    if channel_mode:
        parts.append(
            "Channel Chat Mode Rules:\n"
            "- You are reading a shared TeamTalk channel transcript with multiple people.\n"
            "- Keep replies brief, natural, and conversational (usually 1-3 short sentences, unless a detailed answer or lookup is genuinely needed).\n"
            "- Respect social flow: if people are having an intimate, affectionate, or private two-person exchange, or just laughing/reacting, output EXACTLY [SILENT] and nothing else.\n"
            "- If you are not directly addressed, reply ONLY when you are clearly helpful (answering a question, verifying a fact, offering a great idea/song, or naturally invited by the topic). When in doubt, output [SILENT]."
        )
    if memory_context and memory_context.strip():
        parts.append("Persistent Workspace Memory:\n" + memory_context.strip())
    return "\n\n".join(parts)


class GeminiError(Exception):
    """Raised when a Gemini API request fails or is misconfigured."""


class GeminiClient:
    """Thread-safe Gemini 4 agentic client with tool calling, memory, and Google Search grounding."""

    def __init__(
        self,
        config_dir: str,
        max_history_turns: int = 8,
        max_users: int = 100,
        timeout: int = 45,
        default_bot_name: str = "RayoBotTT",
        default_server_name: str = "the server",
        memory_store: Optional[MemoryStore] = None,
    ) -> None:
        self._config_dir = config_dir
        self._max_history_turns = max_history_turns
        self._max_users = max_users
        self._timeout = timeout
        self._default_bot_name = default_bot_name
        self._default_server_name = default_server_name
        self._memory_store = memory_store
        self._lock = Lock()
        self._env_lock = Lock()
        self._models_cache: Optional[Tuple[float, List[Dict[str, Any]]]] = None
        self._histories: OrderedDict[str, List[Dict[str, Any]]] = OrderedDict()

    def set_env_values(self, updates: Dict[str, str]) -> str:
        """Atomically update selected keys in config_dir/.env while preserving comments and mode."""
        allowed_keys = {"GEMINI_MODEL", "GEMINI_THINKING_LEVEL", "GEMINI_ENABLE_SEARCH"}
        filtered = {k: str(v).strip() for k, v in updates.items() if k in allowed_keys}
        if not filtered:
            raise ValueError("No allowed .env keys provided.")
        for key, val in filtered.items():
            if "\n" in val or "\r" in val:
                raise ValueError(f"Invalid value for {key}: newlines are not allowed.")

        env_path = os.path.join(self._config_dir, ".env")
        with self._env_lock:
            existing_lines: List[str] = []
            existing_mode: Optional[int] = None
            if os.path.isfile(env_path):
                try:
                    existing_mode = stat.S_IMODE(os.stat(env_path).st_mode)
                except OSError:
                    existing_mode = None
                with open(env_path, "r", encoding="utf-8") as f:
                    existing_lines = f.read().splitlines()

            updated_keys = set()
            new_lines: List[str] = []
            for line in existing_lines:
                stripped = line.strip()
                if stripped and not stripped.startswith("#") and "=" in stripped:
                    k = stripped.split("=", 1)[0].strip()
                    if k in filtered:
                        new_lines.append(f"{k}={filtered[k]}")
                        updated_keys.add(k)
                        continue
                new_lines.append(line)

            for k, v in filtered.items():
                if k not in updated_keys:
                    new_lines.append(f"{k}={v}")

            content = "\n".join(new_lines) + "\n"
            os.makedirs(self._config_dir, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(prefix=".env.tmp.", dir=self._config_dir)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                    tmp_file.write(content)
                if existing_mode is not None:
                    os.chmod(tmp_path, existing_mode)
                else:
                    os.chmod(tmp_path, 0o600)
                os.replace(tmp_path, env_path)
            except Exception:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
        return env_path

    def list_available_models(
        self, include_all: bool = False, force_refresh: bool = False
    ) -> Dict[str, Any]:
        """List available Gemini chat models from the live API, falling back to curated catalog."""
        env = self._load_env()
        current_model = env.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
        current_thinking = env.get("GEMINI_THINKING_LEVEL", "").strip().lower() or DEFAULT_THINKING_LEVEL
        api_key = env.get("GEMINI_API_KEY", "").strip()

        raw_models: Optional[List[Dict[str, Any]]] = None
        source = "fallback"
        now = time.monotonic()

        with self._lock:
            if (
                not force_refresh
                and self._models_cache is not None
                and (now - self._models_cache[0]) < _MODEL_CACHE_TTL_SECONDS
            ):
                raw_models = list(self._models_cache[1])
                source = "live_api"

        if raw_models is None and api_key:
            try:
                resp = requests.get(
                    GEMINI_API_BASE,
                    params={"pageSize": 200},
                    headers={"x-goog-api-key": api_key},
                    timeout=min(self._timeout, 15),
                )
                if resp.status_code == 200:
                    fetched: List[Dict[str, Any]] = []
                    for item in resp.json().get("models") or []:
                        if not isinstance(item, dict):
                            continue
                        methods = item.get("supportedGenerationMethods") or []
                        if "generateContent" not in methods:
                            continue
                        mid = str(item.get("name") or "").replace("models/", "").strip()
                        if not mid:
                            continue
                        fetched.append(
                            {
                                "id": mid,
                                "display_name": str(item.get("displayName") or mid).strip(),
                                "family": _classify_model_family(mid),
                                "thinking": bool(item.get("thinking")),
                            }
                        )
                    if fetched:
                        raw_models = fetched
                        source = "live_api"
                        with self._lock:
                            self._models_cache = (now, list(fetched))
                else:
                    logging.warning("Gemini list models HTTP %s; using fallback catalog.", resp.status_code)
            except Exception as exc:
                logging.warning("Failed to fetch live Gemini models: %s", type(exc).__name__)

        if raw_models is None:
            raw_models = [dict(m, thinking=True) for m in RECOMMENDED_GEMINI_MODELS]

        models = raw_models if include_all else [m for m in raw_models if _is_chat_compatible_model(m["id"])]
        family_order = {"Gemini 4": 0, "Gemini 3.5": 1, "Gemini 3.x": 2, "Gemini 2.5": 3, "Gemma": 4, "Other": 5}
        models.sort(key=lambda m: (family_order.get(m.get("family", "Other"), 9), m["id"]))

        return {
            "current_model": current_model,
            "current_thinking_level": current_thinking,
            "valid_thinking_levels": list(VALID_THINKING_LEVELS),
            "source": source,
            "count": len(models),
            "models": models,
        }

    def _load_env(self) -> Dict[str, str]:
        env: Dict[str, str] = {}
        env_path = os.path.join(self._config_dir, ".env")
        if os.path.isfile(env_path):
            with open(env_path, "r", encoding="utf-8") as f:
                for raw_line in f:
                    line = raw_line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, val = line.split("=", 1)
                    key = key.strip()
                    val = val.strip()
                    if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                        val = val[1:-1]
                    if key:
                        env[key] = val
        for key in (
            "GEMINI_API_KEY",
            "GEMINI_MODEL",
            "GEMINI_THINKING_LEVEL",
            "GEMINI_ENABLE_SEARCH",
            "BOT_NAME",
            "BOT_SERVER_NAME",
            "BOT_PERSONA",
        ):
            if key not in env and key in os.environ:
                env[key] = os.environ[key]
        return env

    def clear_history(self, user_key: str) -> None:
        """Clear stored conversation history for one user."""
        with self._lock:
            self._histories.pop(user_key, None)

    def get_history_length(self, user_key: str) -> int:
        """Return number of stored turns/messages for one user."""
        with self._lock:
            return len(self._histories.get(user_key, []))

    def _build_memory_context(
        self,
        prompt: str,
        active_usernames: Optional[Iterable[str]],
        bot_name: str,
        server_name: str,
    ) -> str:
        if self._memory_store is None:
            return ""
        try:
            self._memory_store.ensure_initialized(bot_name=bot_name, server_name=server_name)
            return self._memory_store.build_context(
                prompt=prompt,
                active_usernames=active_usernames,
            )
        except Exception as exc:
            logging.warning("Failed to build memory context: %s", exc)
            return ""

    def _run_agentic_loop(
        self,
        env: Dict[str, str],
        system_instruction: str,
        working_contents: List[Dict[str, Any]],
        user: Optional[User],
        is_admin: bool,
        toolbox: Optional[AIToolbox],
        temperature: Optional[float] = None,
    ) -> Tuple[str, List[str]]:
        api_key = env.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise GeminiError("Gemini API key is not configured in .env")

        model = env.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
        thinking_level = env.get("GEMINI_THINKING_LEVEL", "").strip().lower() or DEFAULT_THINKING_LEVEL
        enable_search_raw = env.get("GEMINI_ENABLE_SEARCH", "true").strip().lower()
        enable_search = enable_search_raw not in ("0", "false", "no", "off")

        tools: List[Dict[str, Any]] = []
        has_fn_tools = False
        if toolbox is not None:
            from bot.modules.ai_tools import get_tool_declarations

            decls = get_tool_declarations(is_admin=is_admin)
            if decls:
                tools.append({"functionDeclarations": decls})
                has_fn_tools = True
        if enable_search:
            tools.append({"google_search": {}})

        url = f"{GEMINI_API_BASE}/{model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }

        collected_sources: List[str] = []
        seen_uris = set()
        final_answer = ""

        for _round in range(MAX_TOOL_ROUNDS):
            payload: Dict[str, Any] = {
                "system_instruction": {"parts": [{"text": system_instruction}]},
                "contents": working_contents,
            }
            if tools:
                payload["tools"] = tools
                if has_fn_tools and enable_search:
                    payload["tool_config"] = {"include_server_side_tool_invocations": True}

            gen_cfg: Dict[str, Any] = {}
            thinking_cfg = build_thinking_config(thinking_level)
            if thinking_cfg is not None:
                gen_cfg["thinkingConfig"] = thinking_cfg
            if temperature is not None:
                gen_cfg["temperature"] = temperature
            if gen_cfg:
                payload["generationConfig"] = gen_cfg

            try:
                data = self._post_generate(url, headers, payload)
            except GeminiError as exc:
                if (
                    "thinkingConfig" in gen_cfg
                    and any(tok in str(exc).lower() for tok in ("thinkinglevel", "thinkingconfig", "thinking"))
                ):
                    logging.warning("Model %s rejected thinkingConfig; retrying without it.", model)
                    gen_cfg_retry = dict(gen_cfg)
                    gen_cfg_retry.pop("thinkingConfig", None)
                    payload_retry = dict(payload)
                    if gen_cfg_retry:
                        payload_retry["generationConfig"] = gen_cfg_retry
                    else:
                        payload_retry.pop("generationConfig", None)
                    data = self._post_generate(url, headers, payload_retry)
                else:
                    raise
            candidates = data.get("candidates") or []
            if not candidates:
                block_reason = ((data.get("promptFeedback") or {}).get("blockReason")) or ""
                if block_reason:
                    raise GeminiError(f"Gemini blocked this request ({block_reason}).")
                raise GeminiError("Gemini did not return any answer.")

            candidate = candidates[0]
            for src in self._extract_sources(candidate, seen_uris):
                collected_sources.append(src)

            model_content = candidate.get("content") or {}
            parts = model_content.get("parts") or []
            fn_calls = [p["functionCall"] for p in parts if isinstance(p, dict) and "functionCall" in p]

            if fn_calls and toolbox is not None:
                working_contents.append(model_content)
                response_parts: List[Dict[str, Any]] = []
                for fc in fn_calls:
                    fn_name = str(fc.get("name") or "")
                    fn_args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                    fn_result = toolbox.execute(
                        fn_name,
                        fn_args,
                        user=user,
                        is_admin=is_admin,
                        redact_secrets=[api_key],
                    )
                    fn_resp: Dict[str, Any] = {
                        "name": fn_name,
                        "response": fn_result,
                    }
                    if fc.get("id"):
                        fn_resp["id"] = fc["id"]
                    response_parts.append({"functionResponse": fn_resp})
                working_contents.append({"role": "user", "parts": response_parts})
                continue

            text_chunks = [
                p["text"]
                for p in parts
                if isinstance(p, dict) and not p.get("thought") and p.get("text")
            ]
            final_answer = "\n".join(text_chunks).strip()
            if not final_answer:
                finish_reason = candidate.get("finishReason") or "unknown"
                raise GeminiError(f"Gemini returned an empty response ({finish_reason}).")
            break
        else:
            raise GeminiError("Reached the maximum tool steps for this request.")

        return self._redact(final_answer, api_key), collected_sources

    def ask(
        self,
        user_key: str,
        prompt: str,
        user: Optional[User] = None,
        is_admin: bool = False,
        toolbox: Optional[AIToolbox] = None,
        user_gender: Optional[str] = None,
    ) -> str:
        """Run an agentic Gemini turn with optional function calling and Google Search."""
        env = self._load_env()
        bot_name = env.get("BOT_NAME", "").strip() or self._default_bot_name
        server_name = env.get("BOT_SERVER_NAME", "").strip() or self._default_server_name
        custom_persona = env.get("BOT_PERSONA", "")

        nick = user.nickname if user else user_key
        uname = user.username if user else user_key
        memory_context = self._build_memory_context(
            prompt=prompt,
            active_usernames=[uname] if uname else None,
            bot_name=bot_name,
            server_name=server_name,
        )
        system_instruction = build_system_instruction(
            bot_name=bot_name,
            server_name=server_name,
            custom_persona=custom_persona,
            memory_context=memory_context,
            channel_mode=False,
        )

        role_label = "admin" if is_admin else "user"
        gender_part = f", gender={user_gender}" if user_gender else ""
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        contextual_prompt = (
            f"[Caller: nickname={nick}, username={uname}, role={role_label}{gender_part}, utc={now_utc}]\n"
            f"{prompt}"
        )

        with self._lock:
            prior = list(self._histories.get(user_key, []))

        working_contents: List[Dict[str, Any]] = prior + [
            {"role": "user", "parts": [{"text": contextual_prompt}]}
        ]

        final_answer, collected_sources = self._run_agentic_loop(
            env=env,
            system_instruction=system_instruction,
            working_contents=working_contents,
            user=user,
            is_admin=is_admin,
            toolbox=toolbox,
        )

        with self._lock:
            history = list(self._histories.pop(user_key, []))
            history.append({"role": "user", "parts": [{"text": prompt}]})
            history.append({"role": "model", "parts": [{"text": final_answer}]})
            max_entries = self._max_history_turns * 2
            if len(history) > max_entries:
                history = history[-max_entries:]
            self._histories[user_key] = history
            while len(self._histories) > self._max_users:
                self._histories.popitem(last=False)

        if collected_sources:
            return final_answer + "\n\nSources:\n" + "\n".join(collected_sources[:3])
        return final_answer

    def ask_channel(
        self,
        channel_name: str,
        transcript: List[Dict[str, Any]],
        trigger_text: str,
        mentioned: bool,
        user: Optional[User] = None,
        user_gender: Optional[str] = None,
        is_admin: bool = False,
        toolbox: Optional[AIToolbox] = None,
        active_usernames: Optional[Iterable[str]] = None,
        in_active_window: bool = False,
    ) -> Optional[str]:
        """Evaluate a channel chat turn without touching private DM histories."""
        env = self._load_env()
        if not env.get("GEMINI_API_KEY", "").strip():
            return None

        bot_name = env.get("BOT_NAME", "").strip() or self._default_bot_name
        server_name = env.get("BOT_SERVER_NAME", "").strip() or self._default_server_name
        custom_persona = env.get("BOT_PERSONA", "")

        memory_context = self._build_memory_context(
            prompt=trigger_text,
            active_usernames=active_usernames,
            bot_name=bot_name,
            server_name=server_name,
        )
        system_instruction = build_system_instruction(
            bot_name=bot_name,
            server_name=server_name,
            custom_persona=custom_persona,
            memory_context=memory_context,
            channel_mode=True,
        )

        transcript_lines: List[str] = []
        for item in transcript:
            ts = item.get("ts") or ""
            nick = item.get("nickname") or "User"
            uname = item.get("username") or ""
            gender = item.get("gender") or ""
            txt = item.get("text") or ""
            if item.get("is_bot"):
                transcript_lines.append(f"[{ts}] {nick} (you): {txt}")
            else:
                meta_bits = []
                if uname:
                    meta_bits.append(f"@{uname}")
                if gender:
                    meta_bits.append(gender)
                if item.get("is_admin"):
                    meta_bits.append("admin")
                meta_str = f" ({', '.join(meta_bits)})" if meta_bits else ""
                transcript_lines.append(f"[{ts}] {nick}{meta_str}: {txt}")

        nick = user.nickname if user else "User"
        uname = user.username if user else ""
        role_label = "admin" if is_admin else "user"
        gender_part = f", gender={user_gender}" if user_gender else ""
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")

        if mentioned:
            decision_hint = (
                "You were directly addressed in this channel message. Reply naturally and concisely unless "
                "it is clearly a third-person remark that does not want your intervention (in which case return [SILENT])."
            )
        elif in_active_window:
            decision_hint = (
                "You were recently active in this channel thread, but NOT directly named in the latest message. "
                "Reply ONLY if this is a clear follow-up to you or you add genuine value; otherwise output EXACTLY [SILENT]."
            )
        else:
            decision_hint = (
                "You were NOT directly named. Output EXACTLY [SILENT] unless someone asked an open question, "
                "wants help/music/info, or your chime-in clearly helps or enriches the conversation without interrupting private banter."
            )

        user_prompt = (
            f"[Channel: {channel_name}, utc={now_utc}, mentioned={mentioned}]\n"
            f"[Latest speaker: nickname={nick}, username={uname}, role={role_label}{gender_part}]\n"
            "Recent channel transcript:\n"
            + ("\n".join(transcript_lines) if transcript_lines else "(empty)")
            + f"\n\nLatest message: {trigger_text}\n\n"
            + decision_hint
        )

        working_contents = [{"role": "user", "parts": [{"text": user_prompt}]}]
        final_answer, collected_sources = self._run_agentic_loop(
            env=env,
            system_instruction=system_instruction,
            working_contents=working_contents,
            user=user,
            is_admin=is_admin,
            toolbox=toolbox,
            temperature=0.85,
        )

        cleaned = final_answer.strip()
        if not cleaned or cleaned.upper() == "[SILENT]" or cleaned.upper().startswith("[SILENT]"):
            return None

        # Strip accidental speaker prefix such as "RayoBotTT: ...".
        prefix_match = re.match(rf"^{re.escape(bot_name)}\s*:\s*", cleaned, flags=re.IGNORECASE)
        if prefix_match:
            cleaned = cleaned[prefix_match.end():].strip()
        if not cleaned or cleaned.upper() == "[SILENT]":
            return None

        if collected_sources:
            return cleaned + "\n\nSources:\n" + "\n".join(collected_sources[:2])
        return cleaned

    def ask_scheduled(
        self,
        task_name: str,
        instruction: str,
        user: Optional[User] = None,
        is_admin: bool = True,
        toolbox: Optional[AIToolbox] = None,
    ) -> str:
        """Execute a scheduled task instruction via the agentic loop without altering DM history."""
        env = self._load_env()
        bot_name = env.get("BOT_NAME", "").strip() or self._default_bot_name
        server_name = env.get("BOT_SERVER_NAME", "").strip() or self._default_server_name
        custom_persona = env.get("BOT_PERSONA", "")

        uname = user.username if user else ""
        memory_context = self._build_memory_context(
            prompt=instruction,
            active_usernames=[uname] if uname else None,
            bot_name=bot_name,
            server_name=server_name,
        )
        system_instruction = build_system_instruction(
            bot_name=bot_name,
            server_name=server_name,
            custom_persona=custom_persona,
            memory_context=memory_context,
            channel_mode=False,
        )
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        prompt = (
            f"[Scheduled Task: '{task_name}', utc={now_utc}]\n"
            "Execute this scheduled action directly using your tools and report the concise real outcome.\n"
            f"Instruction: {instruction}"
        )
        working_contents = [{"role": "user", "parts": [{"text": prompt}]}]
        final_answer, _ = self._run_agentic_loop(
            env=env,
            system_instruction=system_instruction,
            working_contents=working_contents,
            user=user,
            is_admin=is_admin,
            toolbox=toolbox,
        )
        return final_answer

    def generate_welcome_greeting(
        self,
        nickname: str,
        username: str,
        is_admin: bool,
        gender: str,
        language: str,
        bot_name: str,
        server_name: str,
        recent_greetings: Optional[List[str]] = None,
        online_count: int = 0,
        now_playing: str = "",
        scope: str = "broadcast",
    ) -> Optional[str]:
        """Generate a creative, varied, gender-accurate welcome greeting via Gemini."""
        env = self._load_env()
        api_key = env.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            return None

        model = env.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
        effective_bot = env.get("BOT_NAME", "").strip() or bot_name
        effective_srv = env.get("BOT_SERVER_NAME", "").strip() or server_name
        custom_persona = env.get("BOT_PERSONA", "")

        mem_parts: List[str] = []
        if self._memory_store is not None:
            try:
                self._memory_store.ensure_initialized(
                    bot_name=effective_bot, server_name=effective_srv, language=language
                )
                id_info = self._memory_store.read_target("identity")
                soul_info = self._memory_store.read_target("soul")
                if id_info.get("content"):
                    mem_parts.append("IDENTITY:\n" + id_info["content"][:600])
                if soul_info.get("content"):
                    mem_parts.append("SOUL:\n" + soul_info["content"][:900])
                if username:
                    profile = self._memory_store.get_user_profile(username)
                    if profile.get("exists") and profile.get("raw"):
                        mem_parts.append("USER PROFILE:\n" + profile["raw"][:500])
            except Exception as exc:
                logging.debug("Skipping memory context in welcome greeting: %s", exc)

        lang_label = "Spanish" if (language or "en").strip().lower().startswith("es") else "English"
        role_desc = "administrator" if is_admin else "member"
        gender_rules = {
            "female": "User is FEMALE. Use strictly feminine grammar (e.g. in Spanish: bienvenida, jefa, lista, etc.; NEVER masculine forms like bienvenido or jefe).",
            "male": "User is MALE. Use masculine grammar (e.g. in Spanish: bienvenido, jefe, etc.).",
            "neutral": "User uses NEUTRAL gender. Avoid gendered nouns/adjectives (e.g. use neutral phrasing like 'Qué gusto verte por acá' instead of bienvenido/a).",
        }
        g_rule = gender_rules.get(gender, gender_rules["male"])
        avoid_block = ""
        if recent_greetings:
            avoid_block = "Do NOT reuse openers, jokes, or phrasing from these recent greetings:\n- " + "\n- ".join(
                recent_greetings[-6:]
            )

        playing_info = f"Currently playing: {now_playing}." if now_playing else "Nothing is currently playing."
        scope_hint = (
            "Write a public server-wide welcome broadcast announcing their arrival warmly."
            if scope == "broadcast"
            else "Write a warm direct welcome message to the user."
        )
        persona_line = f" Persona: {custom_persona.strip()}." if custom_persona.strip() else ""

        sys_instr = (
            f"You are {effective_bot} on TeamTalk server '{effective_srv}'.{persona_line} "
            f"Output ONLY the final plain-text greeting in {lang_label} (1-2 short, natural sentences, no Markdown, no quotes, no stage directions). "
            "Be genuinely varied, creative, and warm like a lively teammate."
        )
        if mem_parts:
            sys_instr += "\n\n" + "\n\n".join(mem_parts)

        prompt = (
            f"{scope_hint}\n"
            f"Arriving user: nickname='{nickname}', username='{username or 'guest'}', role={role_desc}.\n"
            f"Grammatical gender requirement: {g_rule}\n"
            f"Online users right now: {online_count}. {playing_info}\n"
            f"{avoid_block}"
        ).strip()

        url = f"{GEMINI_API_BASE}/{model}:generateContent"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        }
        gen_cfg_welcome: Dict[str, Any] = {"temperature": 0.95}
        thinking_cfg_welcome = build_thinking_config("low")
        if thinking_cfg_welcome is not None:
            gen_cfg_welcome["thinkingConfig"] = thinking_cfg_welcome
        payload: Dict[str, Any] = {
            "system_instruction": {"parts": [{"text": sys_instr}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": gen_cfg_welcome,
        }
        try:
            resp = requests.post(
                url, headers=headers, json=payload, timeout=min(self._timeout, 10)
            )
            if resp.status_code != 200:
                return None
            data = resp.json()
            candidates = data.get("candidates") or []
            if not candidates:
                return None
            parts = ((candidates[0].get("content") or {}).get("parts")) or []
            chunks = [
                p["text"]
                for p in parts
                if isinstance(p, dict) and not p.get("thought") and p.get("text")
            ]
            greeting = " ".join(" ".join(chunks).split()).strip()
            if not greeting:
                return None
            if len(greeting) > 360:
                greeting = greeting[:357].rstrip() + "..."
            return self._redact(greeting, api_key)
        except Exception as exc:
            logging.debug("AI welcome greeting fallback triggered: %s", exc)
            return None

    def _post_generate(
        self, url: str, headers: Dict[str, str], payload: Dict[str, Any]
    ) -> Dict[str, Any]:
        try:
            resp = requests.post(url, headers=headers, json=payload, timeout=self._timeout)
        except requests.Timeout as exc:
            logging.error("Gemini API request timed out after %ss", self._timeout)
            raise GeminiError("Gemini request timed out. Please try again.") from exc
        except requests.RequestException as exc:
            logging.error("Gemini API network error: %s", type(exc).__name__)
            raise GeminiError("Network error while contacting Gemini.") from exc

        if resp.status_code != 200:
            err_msg = ""
            try:
                err_data = resp.json()
                err_msg = str((err_data.get("error") or {}).get("message") or "")
            except ValueError:
                err_msg = ""
            logging.error("Gemini API HTTP %s: %s", resp.status_code, err_msg)
            if err_msg:
                raise GeminiError(f"Gemini error ({resp.status_code}): {err_msg}")
            raise GeminiError(f"Gemini returned HTTP {resp.status_code}")

        try:
            return resp.json()
        except ValueError as exc:
            raise GeminiError("Invalid JSON response from Gemini.") from exc

    @staticmethod
    def _redact(text: str, api_key: str) -> str:
        cleaned = re.sub(r"AIza[A-Za-z0-9_-]{20,}", "***REDACTED***", text)
        if api_key and len(api_key) >= 8:
            cleaned = cleaned.replace(api_key, "***REDACTED***")
        return cleaned

    @staticmethod
    def _extract_sources(candidate: Dict[str, Any], seen_uris: set) -> List[str]:
        metadata = candidate.get("groundingMetadata") or {}
        if not isinstance(metadata, dict):
            return []
        chunks = metadata.get("groundingChunks") or []
        if not isinstance(chunks, list):
            return []
        formatted: List[str] = []
        for chunk in chunks:
            if not isinstance(chunk, dict):
                continue
            web = chunk.get("web") or {}
            if not isinstance(web, dict):
                continue
            uri = str(web.get("uri") or "").strip()
            if not uri or uri in seen_uris:
                continue
            seen_uris.add(uri)
            title = str(web.get("title") or "").strip()
            formatted.append(f"- {title}: {uri}" if title else f"- {uri}")
        return formatted
