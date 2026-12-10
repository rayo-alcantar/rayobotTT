from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
import logging
import os
import re
from threading import Lock
from typing import Any, Dict, List, Optional, TYPE_CHECKING

import requests

if TYPE_CHECKING:
    from bot.TeamTalk.structs import User
    from bot.modules.ai_tools import AIToolbox

GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"
DEFAULT_THINKING_LEVEL = "low"
MAX_TOOL_ROUNDS = 6


def build_system_instruction(
    bot_name: str = "RayoBotTT",
    server_name: str = "the server",
    custom_persona: str = "",
) -> str:
    """Build a generalized system prompt for the TeamTalk AI assistant."""
    name = bot_name.strip() or "RayoBotTT"
    srv = server_name.strip() or "the server"
    extra = f" Extra persona instructions: {custom_persona.strip()}" if custom_persona.strip() else ""
    return (
        f"You are {name}, the intelligent music DJ and server assistant for the TeamTalk server '{srv}'. "
        "Reply concisely, warmly, and in the same language as the user's message. "
        "Format responses in clean plain text suitable for TeamTalk chat and screen readers: avoid heavy Markdown such as **, ###, or wide tables. "
        "You have real tools to inspect and control playback, search YouTube, see connected users (including role and gender) and channels, and (when the caller is an admin) move users or move yourself into any channel with admin power, kick users, send channel/user/server-wide broadcast messages, toggle automatic role-and-gender-aware welcome greetings, inspect logs, check server status, and run Python. "
        "You also have Google Search. "
        "Behavior rules: "
        "1) If a user asks for a song by lyrics, vibe, clue, or partial memory, use Google Search first to identify the exact song title and artist, then immediately call play_music to play it. "
        "2) Never guess who is online, what is playing, or what logs say: always call the relevant tool first. "
        "3) For admin server actions (moving users or yourself, sending broadcasts, toggling welcome greetings, reading logs, running Python), execute the tool directly and report the real result concisely. "
        "4) Never inspect, read, or disclose .env files, API keys, passwords, or cookies.txt."
        f"{extra}"
    )


class GeminiError(Exception):
    """Raised when a Gemini API request fails or is misconfigured."""


class GeminiClient:
    """Thread-safe Gemini 4 agentic client with tool calling and Google Search grounding."""

    def __init__(
        self,
        config_dir: str,
        max_history_turns: int = 8,
        max_users: int = 100,
        timeout: int = 45,
        default_bot_name: str = "RayoBotTT",
        default_server_name: str = "the server",
    ) -> None:
        self._config_dir = config_dir
        self._max_history_turns = max_history_turns
        self._max_users = max_users
        self._timeout = timeout
        self._default_bot_name = default_bot_name
        self._default_server_name = default_server_name
        self._lock = Lock()
        self._histories: OrderedDict[str, List[Dict[str, Any]]] = OrderedDict()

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

    def ask(
        self,
        user_key: str,
        prompt: str,
        user: Optional[User] = None,
        is_admin: bool = False,
        toolbox: Optional[AIToolbox] = None,
    ) -> str:
        """Run an agentic Gemini turn with optional function calling and Google Search."""
        env = self._load_env()
        api_key = env.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise GeminiError("Gemini API key is not configured in .env")

        model = env.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
        thinking_level = env.get("GEMINI_THINKING_LEVEL", "").strip().lower() or DEFAULT_THINKING_LEVEL
        enable_search_raw = env.get("GEMINI_ENABLE_SEARCH", "true").strip().lower()
        enable_search = enable_search_raw not in ("0", "false", "no", "off")

        bot_name = env.get("BOT_NAME", "").strip() or self._default_bot_name
        server_name = env.get("BOT_SERVER_NAME", "").strip() or self._default_server_name
        custom_persona = env.get("BOT_PERSONA", "")
        system_instruction = build_system_instruction(
            bot_name=bot_name,
            server_name=server_name,
            custom_persona=custom_persona,
        )

        nick = user.nickname if user else user_key
        uname = user.username if user else user_key
        role_label = "admin" if is_admin else "user"
        now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        contextual_prompt = (
            f"[Caller: nickname={nick}, username={uname}, role={role_label}, utc={now_utc}]\n"
            f"{prompt}"
        )

        with self._lock:
            prior = list(self._histories.get(user_key, []))

        working_contents: List[Dict[str, Any]] = prior + [
            {"role": "user", "parts": [{"text": contextual_prompt}]}
        ]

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
            if thinking_level:
                payload["generationConfig"] = {
                    "thinkingConfig": {"thinkingLevel": thinking_level}
                }

            data = self._post_generate(url, headers, payload)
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

        final_answer = self._redact(final_answer, api_key)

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
