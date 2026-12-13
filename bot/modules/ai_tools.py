from __future__ import annotations

from collections import deque
import json
import logging
import os
import random
import re
import shutil
import subprocess
from threading import Lock
import time
from typing import Any, Deque, Dict, List, Optional, Tuple, TYPE_CHECKING

from bot.TeamTalk.structs import User, UserType
from bot.commands.task_processor import Task
from bot.player.enums import Mode

if TYPE_CHECKING:
    from bot.commands import CommandProcessor

ADMIN_ONLY_TOOLS = {
    "move_user",
    "kick_user",
    "join_channel",
    "send_message_to_server",
    "update_bot_profile",
    "configure_welcome_greetings",
    "configure_channel_chat",
    "memory_edit_core",
    "get_bot_logs",
    "get_server_system_status",
    "run_python",
}

_MODE_ALIASES = {
    "st": Mode.SingleTrack,
    "single": Mode.SingleTrack,
    "single_track": Mode.SingleTrack,
    "rt": Mode.RepeatTrack,
    "repeat": Mode.RepeatTrack,
    "repeat_track": Mode.RepeatTrack,
    "tl": Mode.TrackList,
    "list": Mode.TrackList,
    "track_list": Mode.TrackList,
    "rtl": Mode.RepeatTrackList,
    "repeat_list": Mode.RepeatTrackList,
    "repeat_track_list": Mode.RepeatTrackList,
    "rnd": Mode.Random,
    "random": Mode.Random,
    "shuffle": Mode.Random,
}

_DEFAULT_SETTINGS: Dict[str, Any] = {
    "welcome_enabled": True,
    "welcome_broadcast": True,
    "welcome_direct": True,
    "welcome_ai_enabled": True,
    "channel_chat_enabled": False,
    "channel_chat_mode": "smart",
    "channel_chat_aliases": [],
    "channel_chat_cooldown_sec": 12,
    "channel_chat_spontaneous_cooldown_sec": 75,
    "channel_chat_allowed_channels": [],
}

_VALID_CHAT_MODES = ("smart", "mentions_only")


def _decode_tt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).decode("utf-8", errors="ignore")
    return str(value)


def _detect_gender(status_mode: Any) -> str:
    try:
        val = int(status_mode.value) if hasattr(status_mode, "value") else int(status_mode)
    except (TypeError, ValueError):
        return "male"
    if val & 256:
        return "female"
    if val & 4096:
        return "neutral"
    return "male"


def _redact_text(text: str, secrets: List[str]) -> str:
    cleaned = re.sub(r"AIza[A-Za-z0-9_-]{20,}", "***REDACTED***", text)
    for secret in secrets:
        if secret and len(secret) >= 8:
            cleaned = cleaned.replace(secret, "***REDACTED***")
    return cleaned


def _pick_varied_pair(
    pairs: List[Tuple[str, str]], avoid_recent: Optional[List[str]] = None
) -> Tuple[str, str]:
    if not avoid_recent:
        return random.choice(pairs)
    recent_set = {r.strip() for r in avoid_recent if r}
    fresh = [p for p in pairs if p[0].strip() not in recent_set and p[1].strip() not in recent_set]
    return random.choice(fresh or pairs)


def build_welcome_messages(
    nickname: str,
    is_admin: bool,
    gender: str,
    bot_name: str = "RayoBotTT",
    server_name: str = "the server",
    language: str = "en",
    avoid_recent: Optional[List[str]] = None,
) -> Tuple[str, str]:
    """Return varied (broadcast_msg, direct_msg) tailored to role, gender, and language."""
    nick = nickname.strip() or "friend"
    bot_label = bot_name.strip() or "RayoBotTT"
    srv_label = server_name.strip() or "the server"
    lang = (language or "en").strip().lower()

    if lang.startswith("es"):
        if is_admin:
            if gender == "female":
                pairs = [
                    (
                        f"¡Atención! Ya llegó la jefa {nick}. ¡Bienvenida a {srv_label}!",
                        f"¡Hola jefa {nick}! Qué gusto verla por acá. Soy {bot_label}, a la orden para música o administración del servidor.",
                    ),
                    (
                        f"¡Se armó el ambiente! Ya cayó la jefa {nick} a {srv_label}. ¡Bienvenida!",
                        f"¡Buenas, jefa {nick}! Aquí {bot_label} reportándose al cien para lo que necesites en el server.",
                    ),
                    (
                        f"¡Bienvenida a {srv_label}, jefa {nick}! Ya estaba haciendo falta su presencia.",
                        f"¡Qué alegría saludarla, jefa {nick}! Soy {bot_label}, listo para poner rolitas o mover lo que haga falta.",
                    ),
                    (
                        f"¡Paso libre! Llegó la jefa {nick} a {srv_label}. ¡Bienvenida!",
                        f"¡Hola jefa {nick}! Ya sabe que aquí {bot_label} le cuida la cabina y el servidor.",
                    ),
                    (
                        f"¡Buenas noticias en {srv_label}: ya se conectó la jefa {nick}! ¡Bienvenida!",
                        f"¡Bienvenida de vuelta, jefa {nick}! Soy {bot_label}, dime qué se arma hoy.",
                    ),
                ]
                return _pick_varied_pair(pairs, avoid_recent)
            if gender == "neutral":
                pairs = [
                    (
                        f"¡Atención! Ya llegó {nick} (admin). ¡Qué gusto tenerte en {srv_label}!",
                        f"¡Hola {nick}! Qué gusto tenerte por acá. Soy {bot_label}, a la orden para música o administración del servidor.",
                    ),
                    (
                        f"¡Ya se conectó {nick} en {srv_label}! Que empiece lo bueno.",
                        f"¡Buenas, {nick}! Aquí {bot_label}, listo para música o cualquier movida en el servidor.",
                    ),
                    (
                        f"¡Llegó {nick} a {srv_label}! Siempre es buena señal cuando anda por acá.",
                        f"¡Qué tal {nick}! Soy {bot_label}, avísame si ponemos música o revisamos algo del server.",
                    ),
                    (
                        f"¡Saludos, {nick}! Ya estás en {srv_label}.",
                        f"¡Hola {nick}! Aquí {bot_label} a la orden para cabina o administración.",
                    ),
                ]
                return _pick_varied_pair(pairs, avoid_recent)
            pairs = [
                (
                    f"¡Atención! Ya llegó el jefe {nick}. ¡Bienvenido a {srv_label}!",
                    f"¡Hola jefe {nick}! Qué gusto verlo por acá. Soy {bot_label}, a la orden para música o administración del servidor.",
                ),
                (
                    f"¡Ya cayó el jefe {nick} a {srv_label}! ¡Bienvenido!",
                    f"¡Buenas, jefe {nick}! Aquí {bot_label} listo para música, dudas o lo que se ofrezca en el server.",
                ),
                (
                    f"¡Bienvenido a {srv_label}, jefe {nick}! Ya se siente el movimiento.",
                    f"¡Qué gusto saludarlo, jefe {nick}! Soy {bot_label}, tú dirás qué ponemos o qué movemos.",
                ),
                (
                    f"¡Se reporta el jefe {nick} en {srv_label}! ¡Bienvenido!",
                    f"¡Hola jefe {nick}! Aquí {bot_label} en guardia; dime si quieres rolita o gestión del servidor.",
                ),
                (
                    f"¡Llegó el jefe {nick} a poner orden en {srv_label}! ¡Bienvenido!",
                    f"¡Bienvenido, jefe {nick}! Soy {bot_label}, al tiro para lo que necesites.",
                ),
            ]
            return _pick_varied_pair(pairs, avoid_recent)

        if gender == "female":
            pairs = [
                (
                    f"¡Bienvenida a {srv_label}, {nick}! Cualquier canción o duda, aquí está {bot_label}.",
                    f"¡Hola {nick}, bienvenida! Soy {bot_label}, solo escríbeme qué canción quieres escuchar o pregúntame lo que necesites.",
                ),
                (
                    f"¡Qué gusto verte en {srv_label}, {nick}! ¡Bienvenida! Si quieres música, avísame.",
                    f"¡Bienvenida, {nick}! Aquí {bot_label} listo para ponerte buena música o echarte la mano con lo que sea.",
                ),
                (
                    f"¡Bienvenida a la sala, {nick}! Ya estás en {srv_label}.",
                    f"¡Hola {nick}! Qué bueno que llegaste. Soy {bot_label}, pídeme cualquier rolita cuando gustes.",
                ),
                (
                    f"¡Llegó {nick} a {srv_label}! ¡Bienvenida!",
                    f"¡Buenas, {nick}, bienvenida! Soy {bot_label}, aquí ando por si quieres escuchar algo.",
                ),
            ]
            return _pick_varied_pair(pairs, avoid_recent)
        if gender == "neutral":
            pairs = [
                (
                    f"¡Qué gusto verte en {srv_label}, {nick}! Cualquier canción o duda, aquí está {bot_label}.",
                    f"¡Hola {nick}! Qué bueno verte por acá. Soy {bot_label}, solo escríbeme qué canción quieres escuchar.",
                ),
                (
                    f"¡Ya llegó {nick} a {srv_label}! Pásala genial por acá.",
                    f"¡Buenas, {nick}! Soy {bot_label}, avísame si te pongo música o necesitas algo.",
                ),
                (
                    f"¡Saludos, {nick}! Ya te encuentras en {srv_label}.",
                    f"¡Hola {nick}! Aquí {bot_label} a la orden para música o preguntas.",
                ),
                (
                    f"¡Se sumó {nick} a {srv_label}! A disfrutar la estancia.",
                    f"¡Qué tal {nick}! Soy {bot_label}, dime qué quieres escuchar hoy.",
                ),
            ]
            return _pick_varied_pair(pairs, avoid_recent)
        pairs = [
            (
                f"¡Bienvenido a {srv_label}, {nick}! Cualquier canción o duda, aquí está {bot_label}.",
                f"¡Hola {nick}, bienvenido! Soy {bot_label}, solo escríbeme qué canción quieres escuchar o pregúntame lo que necesites.",
            ),
            (
                f"¡Qué gusto verte por {srv_label}, {nick}! ¡Bienvenido!",
                f"¡Bienvenido, {nick}! Aquí {bot_label} listo para poner buena música o ayudarte en lo que ocupes.",
            ),
            (
                f"¡Bienvenido a la sala, {nick}! Ya estás en {srv_label}.",
                f"¡Hola {nick}! Qué bueno tenerte por acá. Soy {bot_label}, pídeme cualquier canción cuando quieras.",
            ),
            (
                f"¡Ya llegó {nick} a {srv_label}! ¡Bienvenido!",
                f"¡Buenas, {nick}, bienvenido! Soy {bot_label}, aquí ando al pendiente.",
            ),
        ]
        return _pick_varied_pair(pairs, avoid_recent)

    if is_admin:
        if gender == "female":
            pairs = [
                (
                    f"Heads up everyone, admin {nick} has arrived! Welcome to {srv_label}!",
                    f"Hello boss {nick}! Welcome back. I am {bot_label}, ready for music or server administration.",
                ),
                (
                    f"Admin {nick} just joined {srv_label} — welcome back!",
                    f"Great to see you, boss {nick}! {bot_label} is standing by for tunes or server tasks.",
                ),
                (
                    f"Welcome to {srv_label}, admin {nick}! The room just leveled up.",
                    f"Hey boss {nick}, welcome! Let {bot_label} know what music or admin action you need.",
                ),
            ]
            return _pick_varied_pair(pairs, avoid_recent)
        if gender == "neutral":
            pairs = [
                (
                    f"Heads up everyone, admin {nick} has arrived! Welcome to {srv_label}!",
                    f"Hello {nick}! Great to have you here. I am {bot_label}, ready for music or server administration.",
                ),
                (
                    f"Admin {nick} just hopped into {srv_label}! Great to see you here.",
                    f"Hey {nick}! {bot_label} is online and ready whenever you need music or server tools.",
                ),
                (
                    f"Welcome to {srv_label}, admin {nick}!",
                    f"Good to have you around, {nick}! {bot_label} at your service.",
                ),
            ]
            return _pick_varied_pair(pairs, avoid_recent)
        pairs = [
            (
                f"Heads up everyone, admin {nick} has arrived! Welcome to {srv_label}!",
                f"Hello boss {nick}! Welcome back. I am {bot_label}, ready for music or server administration.",
            ),
            (
                f"Admin {nick} just dropped into {srv_label} — welcome!",
                f"Good to see you, boss {nick}! {bot_label} is ready for music or server controls.",
            ),
            (
                f"Welcome back to {srv_label}, admin {nick}!",
                f"Hey boss {nick}! Let {bot_label} know if you want tracks queued or server checks.",
            ),
        ]
        return _pick_varied_pair(pairs, avoid_recent)

    if gender == "female":
        pairs = [
            (
                f"Welcome to {srv_label}, {nick}! Ask {bot_label} anytime for music or help.",
                f"Hello {nick}, welcome! I am {bot_label} — tell me what song you want to play or ask me anything.",
            ),
            (
                f"Great to see you in {srv_label}, {nick}! Welcome!",
                f"Hey {nick}, welcome! {bot_label} here whenever you want music or a quick answer.",
            ),
            (
                f"Welcome aboard {srv_label}, {nick}!",
                f"Hi {nick}! I am {bot_label} — ping me anytime for songs or chat.",
            ),
        ]
        return _pick_varied_pair(pairs, avoid_recent)
    if gender == "neutral":
        pairs = [
            (
                f"Welcome to {srv_label}, {nick}! Ask {bot_label} anytime for music or help.",
                f"Hello {nick}, welcome! I am {bot_label} — tell me what song you want to play or ask me anything.",
            ),
            (
                f"Glad to have you in {srv_label}, {nick}!",
                f"Hey {nick}, welcome! {bot_label} is here for music or anything you need.",
            ),
        ]
        return _pick_varied_pair(pairs, avoid_recent)
    pairs = [
        (
            f"Welcome to {srv_label}, {nick}! Ask {bot_label} anytime for music or help.",
            f"Hello {nick}, welcome! I am {bot_label} — tell me what song you want to play or ask me anything.",
        ),
        (
            f"Good to see you in {srv_label}, {nick}! Welcome!",
            f"Hey {nick}, welcome! {bot_label} here whenever you want music or help.",
        ),
        (
            f"Welcome aboard {srv_label}, {nick}!",
            f"Hi {nick}! I am {bot_label} — message me anytime for tracks or questions.",
        ),
    ]
    return _pick_varied_pair(pairs, avoid_recent)


def get_tool_declarations(is_admin: bool) -> List[Dict[str, Any]]:
    """Return Gemini functionDeclarations allowed for the caller's role."""
    decls: List[Dict[str, Any]] = [
        {
            "name": "get_playback_status",
            "description": "Get the bot's current audio player state, active track, volume, speed, playback mode, and up to 10 tracks in the current playlist.",
            "parameters": {"type": "object", "properties": {}},
        },
        {
            "name": "search_music",
            "description": "Search YouTube / the active music service for tracks matching a query without playing them yet.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query (song title, artist, etc.)."},
                    "limit": {"type": "integer", "description": "Max results to return (1-10, default 5)."},
                },
                "required": ["query"],
            },
        },
        {
            "name": "play_music",
            "description": "Search and immediately play a song or playlist from the active music service (YouTube) in the TeamTalk channel.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Exact or descriptive song title and artist to search and play."},
                },
                "required": ["query"],
            },
        },
        {
            "name": "play_url",
            "description": "Play audio from a direct media URL or YouTube/stream URL.",
            "parameters": {
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "Direct URL to play."},
                },
                "required": ["url"],
            },
        },
        {
            "name": "control_playback",
            "description": "Control the audio player: pause, resume, stop, next, previous, select_track, set_volume, set_speed, seek_forward, seek_back, or set_mode.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "pause",
                            "resume",
                            "stop",
                            "next",
                            "previous",
                            "select_track",
                            "set_volume",
                            "set_speed",
                            "seek_forward",
                            "seek_back",
                            "set_mode",
                        ],
                        "description": "Playback control action to perform.",
                    },
                    "value": {
                        "type": "string",
                        "description": "Optional value: track number (1-based) for select_track, volume integer for set_volume, float for set_speed/seek, or mode (single_track, repeat_track, track_list, repeat_track_list, random) for set_mode.",
                    },
                },
                "required": ["action"],
            },
        },
        {
            "name": "get_recents",
            "description": "Get recently played tracks from the bot cache.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Max recent tracks to return (1-20, default 10)."},
                },
            },
        },
        {
            "name": "get_favorites",
            "description": "Get the requesting user's favorite saved tracks.",
            "parameters": {"type": "object", "properties": {}},
        },
        {
            "name": "get_server_overview",
            "description": "List all TeamTalk channels and currently connected users (nicknames, usernames, gender, channels, status messages, admin flag), plus welcome and channel chat settings.",
            "parameters": {"type": "object", "properties": {}},
        },
        {
            "name": "memory_search",
            "description": "Search persistent Markdown memory (SOUL, IDENTITY, MEMORY, IDEAS, user profiles, and daily journals) by keyword.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keywords or topic to search for in persistent memory."},
                    "scope": {
                        "type": "string",
                        "enum": ["all", "core", "users", "journal"],
                        "description": "Optional search scope (default 'all').",
                    },
                    "limit": {"type": "integer", "description": "Maximum snippets to return (1-12, default 6)."},
                },
                "required": ["query"],
            },
        },
        {
            "name": "memory_read",
            "description": "Read a specific persistent memory file or list available memory targets.",
            "parameters": {
                "type": "object",
                "properties": {
                    "target": {
                        "type": "string",
                        "description": "Target: 'list', 'soul', 'identity', 'memory', 'ideas', 'user:<username>', or 'journal:<today|YYYY-MM-DD>'.",
                    },
                },
                "required": ["target"],
            },
        },
        {
            "name": "memory_remember",
            "description": "Save a new timestamped note to persistent memory (journal, ideas, user profile, or long-term memory for admins).",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "enum": ["journal", "ideas", "memory", "user"],
                        "description": "Memory category to append to.",
                    },
                    "content": {"type": "string", "description": "Concise fact, preference, idea, or note to remember."},
                    "user_target": {
                        "type": "string",
                        "description": "Username when category='user' (non-admins can only update their own profile).",
                    },
                },
                "required": ["category", "content"],
            },
        },
        {
            "name": "memory_update_user_profile",
            "description": "Update a user's persistent profile (preferred name, gender, gender_locked, music_taste, notes). Non-admins may only update their own profile.",
            "parameters": {
                "type": "object",
                "properties": {
                    "username": {"type": "string", "description": "TeamTalk username to update."},
                    "preferred_name": {"type": "string", "description": "Preferred name or nickname."},
                    "gender": {
                        "type": "string",
                        "enum": ["female", "male", "neutral", "unset"],
                        "description": "Grammatical gender for greetings and chat (use 'unset' to clear).",
                    },
                    "gender_locked": {
                        "type": "boolean",
                        "description": "When true, keeps this gender even if a secondary client reports neutral/default status.",
                    },
                    "music_taste": {"type": "string", "description": "Favorite artists or genres."},
                    "notes_append": {"type": "string", "description": "Short note to append to the user's profile."},
                    "notes_replace": {"type": "string", "description": "Optional full replacement for the Markdown notes section."},
                    "role": {"type": "string", "description": "Admin only: user role description."},
                },
                "required": ["username"],
            },
        },
    ]

    if is_admin:
        decls.extend(
            [
                {
                    "name": "memory_edit_core",
                    "description": "Admin only: Append to or replace core bot memory files ('soul', 'identity', 'memory', 'ideas') with automatic backup before replacement.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "target": {
                                "type": "string",
                                "enum": ["soul", "identity", "memory", "ideas"],
                            },
                            "mode": {"type": "string", "enum": ["append", "replace"]},
                            "content": {"type": "string", "description": "Markdown text to append or replace with."},
                        },
                        "required": ["target", "mode", "content"],
                    },
                },
                {
                    "name": "configure_channel_chat",
                    "description": "Admin only: Check or configure Channel Chat Mode (enable/disable channel participation, mode 'smart' or 'mentions_only', trigger aliases, cooldowns, allowed channels).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "enabled": {"type": "boolean", "description": "Enable or disable channel chat participation."},
                            "mode": {
                                "type": "string",
                                "enum": ["smart", "mentions_only"],
                                "description": "'smart' responds to mentions and selective relevant conversation; 'mentions_only' responds only when named.",
                            },
                            "aliases": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "List of name/nickname aliases that trigger direct mention detection.",
                            },
                            "cooldown_sec": {
                                "type": "integer",
                                "description": "Cooldown seconds between follow-up replies in the same channel (2-300).",
                            },
                            "spontaneous_cooldown_sec": {
                                "type": "integer",
                                "description": "Cooldown seconds between unmentioned spontaneous replies in the same channel (5-600).",
                            },
                            "allowed_channels": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Optional channel IDs, names, or paths to restrict channel chat; empty allows all.",
                            },
                        },
                    },
                },
                {
                    "name": "move_user",
                    "description": "Admin only: Move a connected TeamTalk user (or the bot itself using 'me'/'self'/'bot') to another channel.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "user_query": {"type": "string", "description": "User ID, username, nickname, or 'me'/'self'/'bot' to move the bot itself."},
                            "target_channel": {"type": "string", "description": "Channel ID, full path (e.g. /Lobby), or channel name."},
                        },
                        "required": ["user_query", "target_channel"],
                    },
                },
                {
                    "name": "kick_user",
                    "description": "Admin only: Kick a connected user from their current channel or from the entire TeamTalk server.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "user_query": {"type": "string", "description": "User ID, username, or nickname."},
                            "from_server": {"type": "boolean", "description": "If true, kick from the server; if false (default), kick only from their channel."},
                        },
                        "required": ["user_query"],
                    },
                },
                {
                    "name": "join_channel",
                    "description": "Admin only: Move the bot itself to a different TeamTalk channel using admin doMoveUser power (works even on password-protected channels) or channel password.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "target_channel": {"type": "string", "description": "Channel ID, path, or name."},
                            "password": {"type": "string", "description": "Optional channel password."},
                        },
                        "required": ["target_channel"],
                    },
                },
                {
                    "name": "send_message_to_server",
                    "description": "Admin only: Send a text message to the bot's current channel, privately to a user, or as a server-wide broadcast to everyone.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "scope": {"type": "string", "enum": ["channel", "user", "broadcast"]},
                            "text": {"type": "string", "description": "Message text to send."},
                            "target_user": {"type": "string", "description": "Required when scope='user': user ID, username, or nickname."},
                        },
                        "required": ["scope", "text"],
                    },
                },
                {
                    "name": "update_bot_profile",
                    "description": "Admin only: Update the bot's nickname, status text, command lock state, or voice transmission.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "nickname": {"type": "string"},
                            "status": {"type": "string"},
                            "locked": {"type": "boolean"},
                            "voice_transmission": {"type": "boolean"},
                        },
                    },
                },
                {
                    "name": "configure_welcome_greetings",
                    "description": "Admin only: Check or toggle automatic welcome greetings (broadcast, direct, and AI-varied generation tailored by role and gender) when a user logs into the server.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "enabled": {"type": "boolean", "description": "Enable or disable automatic welcome greetings."},
                            "send_broadcast": {"type": "boolean", "description": "Whether to send a server-wide broadcast greeting."},
                            "send_direct": {"type": "boolean", "description": "Whether to send a private greeting to the entering user."},
                            "ai_greetings": {"type": "boolean", "description": "Whether to generate varied AI welcome greetings (falls back to template pool if unavailable)."},
                        },
                    },
                },
                {
                    "name": "get_bot_logs",
                    "description": "Admin only: Read the most recent lines from the bot log file, optionally filtering by keyword.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "lines": {"type": "integer", "description": "Number of tail lines to read (1-120, default 40)."},
                            "grep": {"type": "string", "description": "Optional case-insensitive filter substring."},
                        },
                    },
                },
                {
                    "name": "get_server_system_status",
                    "description": "Admin only: Inspect host uptime, CPU load, memory, disk usage, yt-dlp version, active Gemini model, welcome/channel-chat state, persistent memory stats, and user count.",
                    "parameters": {"type": "object", "properties": {}},
                },
                {
                    "name": "run_python",
                    "description": "Admin only: Execute Python 3 code in an isolated subprocess (no access to .env secrets) for math, data parsing, diagnostics, or scripting.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "code": {"type": "string", "description": "Python 3 source code to run."},
                        },
                        "required": ["code"],
                    },
                },
            ]
        )

    return decls


class AIToolbox:
    """Executes Gemini function calls, persistent memory ops, and welcome events safely."""

    def __init__(self, command_processor: CommandProcessor) -> None:
        self.cp = command_processor
        self._settings_lock = Lock()
        self._settings_path = os.path.join(
            self.cp.config_manager.config_dir, "ai_settings.json"
        )
        self._live_gender_lock = Lock()
        self._live_user_genders: Dict[int, Tuple[str, float]] = {}
        self._live_username_genders: Dict[str, Tuple[str, float]] = {}
        self._recent_welcomes: Dict[str, float] = {}
        self._recent_greetings_broadcast: Deque[str] = deque(maxlen=6)
        self._recent_greetings_direct: Deque[str] = deque(maxlen=6)
        self._welcome_wait_timeout: float = 1.6
        self._welcome_poll_interval: float = 0.2
        self._welcome_dedupe_seconds: float = 25.0

    def _load_settings(self) -> Dict[str, Any]:
        with self._settings_lock:
            settings: Dict[str, Any] = {
                k: list(v) if isinstance(v, list) else v
                for k, v in _DEFAULT_SETTINGS.items()
            }
            if os.path.isfile(self._settings_path):
                try:
                    with open(self._settings_path, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        for k, default_val in _DEFAULT_SETTINGS.items():
                            if k not in loaded:
                                continue
                            val = loaded[k]
                            if isinstance(default_val, bool):
                                settings[k] = bool(val)
                            elif isinstance(default_val, int):
                                try:
                                    parsed = int(val)
                                    if k == "channel_chat_cooldown_sec":
                                        parsed = max(2, min(300, parsed))
                                    elif k == "channel_chat_spontaneous_cooldown_sec":
                                        parsed = max(5, min(600, parsed))
                                    settings[k] = parsed
                                except (TypeError, ValueError):
                                    pass
                            elif isinstance(default_val, list):
                                if isinstance(val, list):
                                    settings[k] = [
                                        str(item).strip()
                                        for item in val
                                        if str(item or "").strip()
                                    ]
                            elif isinstance(default_val, str):
                                s_val = str(val or "").strip().lower()
                                if k == "channel_chat_mode":
                                    if s_val in _VALID_CHAT_MODES:
                                        settings[k] = s_val
                                else:
                                    settings[k] = s_val
                except Exception as exc:
                    logging.warning("Failed to read ai_settings.json: %s", exc)
            return settings

    def _save_settings(self, settings: Dict[str, Any]) -> None:
        with self._settings_lock:
            tmp_path = self._settings_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(settings, f, indent=2, ensure_ascii=False)
                f.write("\n")
            if os.name != "nt":
                try:
                    os.chmod(tmp_path, 0o600)
                except OSError:
                    pass
            os.replace(tmp_path, self._settings_path)

    def _schedule(self, func: Any, *args: Any, **kwargs: Any) -> None:
        self.cp.task_processor.task_queue.put(Task(id(self), func, args, kwargs))

    def _get_bot_and_server_names(self) -> Tuple[str, str]:
        env = self.cp.gemini_client._load_env() if hasattr(self.cp, "gemini_client") else {}
        bot_name = (
            env.get("BOT_NAME", "").strip()
            or getattr(getattr(self.cp.config, "teamtalk", None), "nickname", "")
            or "RayoBotTT"
        )
        server_name = (
            env.get("BOT_SERVER_NAME", "").strip()
            or getattr(getattr(self.cp.config, "teamtalk", None), "hostname", "")
            or "the server"
        )
        return bot_name, server_name

    def _fetch_live_user(self, user_id: int) -> Optional[Any]:
        try:
            raw = self.cp.ttclient.tt.getUser(user_id)
        except Exception:
            return None
        if raw is None or not hasattr(raw, "nUserID"):
            return None
        try:
            if int(raw.nUserID) != int(user_id):
                return None
        except (TypeError, ValueError):
            return None
        return raw

    def _fetch_live_status_mode(self, user_id: int) -> Optional[int]:
        raw = self._fetch_live_user(user_id)
        if raw is None or not hasattr(raw, "nStatusMode"):
            return None
        try:
            return int(raw.nStatusMode)
        except (TypeError, ValueError):
            return None

    def handle_user_update(self, user: User) -> None:
        """Record live status/gender updates from TeamTalk USER_UPDATE events."""
        if not user:
            return
        try:
            gender = _detect_gender(getattr(user, "gender", 0))
            now = time.monotonic()
            uname = (getattr(user, "username", "") or "").strip().lower()
            uid = int(getattr(user, "id", 0) or 0)
            with self._live_gender_lock:
                if uid > 0:
                    self._live_user_genders[uid] = (gender, now)
                if uname:
                    self._live_username_genders[uname] = (gender, now)
            if gender in ("female", "neutral") and uname:
                mem_store = getattr(self.cp, "memory_store", None)
                if mem_store is not None:
                    mem_store.observe_user_gender(
                        uname,
                        getattr(user, "nickname", "") or "",
                        gender,
                    )
        except Exception as exc:
            logging.debug("handle_user_update skipped: %s", exc)

    def _resolve_user_gender(
        self,
        user_id: int,
        username: str,
        fallback_status_mode: Any = 0,
    ) -> str:
        uname = (username or "").strip().lower()
        mem_store = getattr(self.cp, "memory_store", None)
        mem_gender: Optional[str] = None
        if mem_store is not None and uname:
            try:
                mem_gender, is_locked = mem_store.get_user_gender_override(uname)
                if mem_gender and is_locked:
                    return mem_gender
            except Exception as exc:
                logging.debug("Memory gender lookup failed: %s", exc)

        live_sm = self._fetch_live_status_mode(user_id) if user_id > 0 else None
        if live_sm is not None:
            live_g = _detect_gender(live_sm)
            if live_g in ("female", "neutral"):
                return live_g

        with self._live_gender_lock:
            cached_id = self._live_user_genders.get(user_id)
            cached_uname = self._live_username_genders.get(uname) if uname else None

        if cached_id and cached_id[0] in ("female", "neutral"):
            return cached_id[0]

        fb_g = _detect_gender(fallback_status_mode)
        if fb_g in ("female", "neutral"):
            return fb_g

        if mem_gender in ("female", "neutral"):
            return mem_gender

        if cached_uname and cached_uname[0] in ("female", "neutral"):
            return cached_uname[0]

        return "male"

    def execute(
        self,
        name: str,
        args: Dict[str, Any],
        user: Optional[User],
        is_admin: bool,
        redact_secrets: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        secrets = redact_secrets or []
        if name in ADMIN_ONLY_TOOLS and not is_admin:
            return {"error": f"Permission denied: '{name}' requires admin privileges."}

        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return {"error": f"Unknown tool '{name}'."}

        try:
            return handler(args or {}, user=user, is_admin=is_admin, secrets=secrets)
        except Exception as exc:
            logging.error("Tool %s failed: %s", name, exc, exc_info=True)
            return {"error": _redact_text(str(exc) or type(exc).__name__, secrets)}

    def handle_user_logged_in(self, user: User) -> None:
        """Greet a newly logged-in user with live gender verification and varied phrasing."""
        try:
            settings = self._load_settings()
            if not settings.get("welcome_enabled", True):
                return
            if not user or not user.nickname:
                return
            my_id = int(self.cp.ttclient.tt.getMyUserID())
            bot_uname = (self.cp.config.teamtalk.username or "").strip().lower()
            uname = (user.username or "").strip()
            uname_low = uname.lower()
            if user.id == my_id or (bot_uname and uname_low == bot_uname):
                return

            dedupe_key = uname_low or str(user.id)
            now = time.monotonic()
            with self._live_gender_lock:
                prev_welcome = self._recent_welcomes.get(dedupe_key, 0.0)
                if prev_welcome > 0.0 and (now - prev_welcome) < self._welcome_dedupe_seconds:
                    return
                self._recent_welcomes[dedupe_key] = now

            mem_store = getattr(self.cp, "memory_store", None)
            locked_gender = None
            if mem_store is not None and uname_low:
                try:
                    mg, is_locked = mem_store.get_user_gender_override(uname_low)
                    if mg and is_locked:
                        locked_gender = mg
                except Exception:
                    pass

            # TeamTalk emits USER_LOGGEDIN before the client's status/gender packet arrives.
            # Wait briefly and poll live user status so we do not greet from a stale default status=0.
            total_timeout = max(0.0, float(self._welcome_wait_timeout))
            poll_interval = max(0.01, float(self._welcome_poll_interval))
            min_settle = min(0.4, total_timeout)
            deadline = time.monotonic() + total_timeout
            start_ts = time.monotonic()

            while True:
                elapsed = time.monotonic() - start_ts
                live_sm = self._fetch_live_status_mode(user.id)
                live_g = _detect_gender(live_sm) if live_sm is not None else None
                with self._live_gender_lock:
                    cached_g = (self._live_user_genders.get(user.id) or (None, 0.0))[0]
                gender_confirmed = bool(
                    locked_gender
                    or (live_g in ("female", "neutral"))
                    or (cached_g in ("female", "neutral"))
                )
                if elapsed >= min_settle and (gender_confirmed or time.monotonic() >= deadline):
                    break
                if time.monotonic() >= deadline:
                    break
                remaining = deadline - time.monotonic()
                time.sleep(min(poll_interval, max(0.01, remaining)))

            live_raw = self._fetch_live_user(user.id)
            effective_nick = user.nickname
            is_admin = bool(user.is_admin or user.type == UserType.Admin)
            if live_raw is not None:
                live_nick = _decode_tt(getattr(live_raw, "szNickname", ""))
                if live_nick:
                    effective_nick = live_nick
                try:
                    if int(getattr(live_raw, "uUserType", 0)) == 2:
                        is_admin = True
                except (TypeError, ValueError):
                    pass

            gender = self._resolve_user_gender(user.id, uname_low, user.gender)
            if gender in ("female", "neutral") and mem_store is not None and uname_low:
                try:
                    mem_store.observe_user_gender(uname_low, effective_nick, gender)
                except Exception:
                    pass

            bot_name, server_name = self._get_bot_and_server_names()
            language = getattr(getattr(self.cp.config, "general", None), "language", "en")

            with self._live_gender_lock:
                recent_b = list(self._recent_greetings_broadcast)
                recent_d = list(self._recent_greetings_direct)

            fallback_b, fallback_d = build_welcome_messages(
                effective_nick,
                is_admin=is_admin,
                gender=gender,
                bot_name=bot_name,
                server_name=server_name,
                language=language,
                avoid_recent=recent_b + recent_d,
            )
            broadcast_msg = fallback_b
            direct_msg = fallback_d

            if settings.get("welcome_ai_enabled", True) and hasattr(self.cp, "gemini_client"):
                online_count = 0
                now_playing = ""
                try:
                    online_count = len(self._list_users())
                except Exception:
                    pass
                try:
                    player = getattr(self.cp, "player", None)
                    if player is not None and getattr(player, "track_index", -1) >= 0:
                        tr = player.track
                        now_playing = getattr(tr, "_name", "") or getattr(tr, "name", "") or ""
                except Exception:
                    pass

                if settings.get("welcome_broadcast", True):
                    ai_b = self.cp.gemini_client.generate_welcome_greeting(
                        nickname=effective_nick,
                        username=uname_low,
                        is_admin=is_admin,
                        gender=gender,
                        language=language,
                        bot_name=bot_name,
                        server_name=server_name,
                        recent_greetings=recent_b,
                        online_count=online_count,
                        now_playing=now_playing,
                        scope="broadcast",
                    )
                    if ai_b:
                        broadcast_msg = ai_b

                if settings.get("welcome_direct", True):
                    ai_d = self.cp.gemini_client.generate_welcome_greeting(
                        nickname=effective_nick,
                        username=uname_low,
                        is_admin=is_admin,
                        gender=gender,
                        language=language,
                        bot_name=bot_name,
                        server_name=server_name,
                        recent_greetings=recent_d,
                        online_count=online_count,
                        now_playing=now_playing,
                        scope="direct",
                    )
                    if ai_d:
                        direct_msg = ai_d

            if settings.get("welcome_broadcast", True):
                self.cp.ttclient.send_message(broadcast_msg, type=3)
                with self._live_gender_lock:
                    self._recent_greetings_broadcast.append(broadcast_msg)
            if settings.get("welcome_direct", True):
                self.cp.ttclient.send_message(direct_msg, user=user.id, type=1)
                with self._live_gender_lock:
                    self._recent_greetings_direct.append(direct_msg)
        except Exception as exc:
            logging.error("Auto-welcome failed: %s", exc, exc_info=True)

    def _list_channels(self) -> List[Dict[str, Any]]:
        tt = self.cp.ttclient.tt
        raw_channels = tt.getServerChannels()
        channels: List[Dict[str, Any]] = []
        for ch in raw_channels:
            cid = int(ch.nChannelID)
            path = _decode_tt(tt.getChannelPath(cid))
            channels.append(
                {
                    "id": cid,
                    "parent_id": int(ch.nParentID),
                    "name": _decode_tt(ch.szName),
                    "path": path or "/",
                    "topic": _decode_tt(ch.szTopic),
                    "has_password": bool(ch.bPassword),
                    "max_users": int(ch.nMaxUsers),
                }
            )
        return channels

    def _list_users(self, channels_by_id: Optional[Dict[int, str]] = None) -> List[Dict[str, Any]]:
        tt = self.cp.ttclient.tt
        if channels_by_id is None:
            channels_by_id = {c["id"]: c["path"] for c in self._list_channels()}
        admins = set(self.cp.config.teamtalk.users.admins)
        raw_users = tt.getServerUsers()
        users: List[Dict[str, Any]] = []
        for u in raw_users:
            uid = int(u.nUserID)
            uname = _decode_tt(u.szUsername)
            cid = int(u.nChannelID)
            users.append(
                {
                    "id": uid,
                    "nickname": _decode_tt(u.szNickname),
                    "username": uname,
                    "gender": self._resolve_user_gender(uid, uname, int(u.nStatusMode)),
                    "is_admin": bool(int(u.uUserType) == 2 or uname in admins),
                    "channel_id": cid,
                    "channel_path": channels_by_id.get(cid, ""),
                    "status_msg": _decode_tt(u.szStatusMsg),
                }
            )
        return users

    def _resolve_user(self, query: str) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
        q = query.strip()
        users = self._list_users()
        bot_nick = (getattr(self.cp.config.teamtalk, "nickname", "") or "").strip().lower()
        bot_uname = (getattr(self.cp.config.teamtalk, "username", "") or "").strip().lower()
        self_aliases = {"me", "self", "yo", "bot"}
        if bot_nick:
            self_aliases.add(bot_nick)
        if bot_uname:
            self_aliases.add(bot_uname)
        if q.lower() in self_aliases:
            my_id = int(self.cp.ttclient.tt.getMyUserID())
            for u in users:
                if u["id"] == my_id:
                    return u, [u]
        if q.isdigit():
            uid = int(q)
            for u in users:
                if u["id"] == uid:
                    return u, [u]
        q_low = q.lower()
        exact_uname = [u for u in users if u["username"].lower() == q_low]
        if len(exact_uname) == 1:
            return exact_uname[0], exact_uname
        exact_nick = [u for u in users if u["nickname"].lower() == q_low]
        if len(exact_nick) == 1:
            return exact_nick[0], exact_nick
        partial = [
            u
            for u in users
            if q_low in u["nickname"].lower() or q_low in u["username"].lower()
        ]
        if len(partial) == 1:
            return partial[0], partial
        return None, partial

    def _resolve_channel(self, query: str) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
        q = query.strip()
        channels = self._list_channels()
        if q.isdigit():
            cid = int(q)
            for c in channels:
                if c["id"] == cid:
                    return c, [c]
        q_low = q.lower().rstrip("/") or "/"
        exact_path = [c for c in channels if (c["path"].lower().rstrip("/") or "/") == q_low]
        if len(exact_path) == 1:
            return exact_path[0], exact_path
        q_raw = q.lower()
        exact_name = [c for c in channels if c["name"].lower() == q_raw]
        if len(exact_name) == 1:
            return exact_name[0], exact_name
        partial = [
            c
            for c in channels
            if q_raw in c["name"].lower() or q_raw in c["path"].lower()
        ]
        if len(partial) == 1:
            return partial[0], partial
        return None, partial

    def _require_memory_store(self) -> Any:
        mem_store = getattr(self.cp, "memory_store", None)
        if mem_store is None:
            raise RuntimeError("Persistent memory store is not initialized.")
        bot_name, server_name = self._get_bot_and_server_names()
        language = getattr(getattr(self.cp.config, "general", None), "language", "en")
        mem_store.ensure_initialized(bot_name=bot_name, server_name=server_name, language=language)
        return mem_store

    def _tool_memory_search(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        mem_store = self._require_memory_store()
        query = str(args.get("query") or "").strip()
        if not query:
            return {"error": "Missing search query."}
        scope = str(args.get("scope") or "all").strip().lower()
        limit = max(1, min(12, int(args.get("limit") or 6)))
        results = mem_store.search(query=query, scope=scope, limit=limit)
        return {"query": query, "scope": scope, "count": len(results), "results": results}

    def _tool_memory_read(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        mem_store = self._require_memory_store()
        target = str(args.get("target") or "").strip()
        if not target:
            return {"error": "Missing memory target."}
        try:
            return mem_store.read_target(target)
        except ValueError as exc:
            return {"error": str(exc)}

    def _tool_memory_remember(
        self,
        args: Dict[str, Any],
        user: Optional[User],
        is_admin: bool,
        secrets: List[str],
        **_: Any,
    ) -> Dict[str, Any]:
        mem_store = self._require_memory_store()
        category = str(args.get("category") or "").strip().lower()
        content = str(args.get("content") or "").strip()
        user_target = str(args.get("user_target") or "").strip()

        if not is_admin:
            caller_uname = (getattr(user, "username", "") or "").strip().lower()
            if category == "memory":
                return {"error": "Permission denied: only admins can append directly to shared MEMORY.md."}
            if category == "user":
                if not caller_uname or user_target.lower() != caller_uname:
                    return {"error": "Permission denied: non-admins can only update their own user memory."}
        try:
            return mem_store.remember(
                category=category,
                content=content,
                user_target=user_target or None,
                secrets=secrets,
            )
        except ValueError as exc:
            return {"error": str(exc)}

    def _tool_memory_update_user_profile(
        self,
        args: Dict[str, Any],
        user: Optional[User],
        is_admin: bool,
        secrets: List[str],
        **_: Any,
    ) -> Dict[str, Any]:
        mem_store = self._require_memory_store()
        target_uname = str(args.get("username") or "").strip()
        if not target_uname:
            return {"error": "Missing username."}

        caller_uname = (getattr(user, "username", "") or "").strip().lower()
        if not is_admin:
            if not caller_uname or target_uname.lower() != caller_uname:
                return {"error": "Permission denied: you can only update your own user profile."}
            if args.get("role") is not None:
                return {"error": "Permission denied: only admins can modify profile role."}

        raw_gender = args.get("gender")
        gender_locked = args.get("gender_locked")
        if raw_gender is not None and str(raw_gender).strip().lower() == "unset":
            raw_gender = ""
            if gender_locked is None:
                gender_locked = False

        try:
            return mem_store.update_user_profile(
                username=target_uname,
                gender=raw_gender,
                gender_locked=gender_locked,
                preferred_name=args.get("preferred_name"),
                role=args.get("role") if is_admin else None,
                music_taste=args.get("music_taste"),
                notes_append=args.get("notes_append"),
                notes_replace=args.get("notes_replace"),
                secrets=secrets,
            )
        except ValueError as exc:
            return {"error": str(exc)}

    def _tool_memory_edit_core(
        self, args: Dict[str, Any], secrets: List[str], **_: Any
    ) -> Dict[str, Any]:
        mem_store = self._require_memory_store()
        target = str(args.get("target") or "").strip().lower()
        mode = str(args.get("mode") or "").strip().lower()
        content = str(args.get("content") or "")
        try:
            return mem_store.edit_core(target=target, mode=mode, content=content, secrets=secrets)
        except ValueError as exc:
            return {"error": str(exc)}

    def _tool_configure_channel_chat(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        settings = self._load_settings()
        updated = False
        if "enabled" in args and args["enabled"] is not None:
            settings["channel_chat_enabled"] = bool(args["enabled"])
            updated = True
        if "mode" in args and args["mode"] is not None:
            mode = str(args["mode"]).strip().lower()
            if mode not in _VALID_CHAT_MODES:
                return {"error": "Invalid channel chat mode. Use 'smart' or 'mentions_only'."}
            settings["channel_chat_mode"] = mode
            updated = True
        if "aliases" in args and args["aliases"] is not None:
            if not isinstance(args["aliases"], list):
                return {"error": "aliases must be an array of strings."}
            settings["channel_chat_aliases"] = [
                str(x).strip().lower() for x in args["aliases"] if str(x or "").strip()
            ]
            updated = True
        if "cooldown_sec" in args and args["cooldown_sec"] is not None:
            settings["channel_chat_cooldown_sec"] = max(2, min(300, int(args["cooldown_sec"])))
            updated = True
        if "spontaneous_cooldown_sec" in args and args["spontaneous_cooldown_sec"] is not None:
            settings["channel_chat_spontaneous_cooldown_sec"] = max(
                5, min(600, int(args["spontaneous_cooldown_sec"]))
            )
            updated = True
        if "allowed_channels" in args and args["allowed_channels"] is not None:
            if not isinstance(args["allowed_channels"], list):
                return {"error": "allowed_channels must be an array of strings."}
            settings["channel_chat_allowed_channels"] = [
                str(x).strip() for x in args["allowed_channels"] if str(x or "").strip()
            ]
            updated = True
        if updated:
            self._save_settings(settings)
        return {
            "status": "updated" if updated else "current",
            "channel_chat_enabled": settings["channel_chat_enabled"],
            "channel_chat_mode": settings["channel_chat_mode"],
            "channel_chat_aliases": settings["channel_chat_aliases"],
            "channel_chat_cooldown_sec": settings["channel_chat_cooldown_sec"],
            "channel_chat_spontaneous_cooldown_sec": settings["channel_chat_spontaneous_cooldown_sec"],
            "channel_chat_allowed_channels": settings["channel_chat_allowed_channels"],
        }

    def _tool_get_playback_status(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        p = self.cp.player
        tr = p.track
        return {
            "state": p.state.value,
            "volume": p.volume,
            "speed": p.get_speed(),
            "mode": p.mode.name,
            "track_index": p.track_index + 1 if p.track_index >= 0 else 0,
            "playlist_count": len(p.track_list),
            "current_track": {
                "name": getattr(tr, "_name", "") or getattr(tr, "name", ""),
                "url": getattr(tr, "_source_url", "") or getattr(tr, "_url", ""),
                "service": getattr(tr, "service", ""),
                "format": getattr(tr, "format", ""),
            }
            if p.track_index >= 0
            else None,
            "playlist_preview": [
                {"index": i + 1, "name": getattr(t, "_name", "") or getattr(t, "_url", "")}
                for i, t in enumerate(p.track_list[:10])
            ],
        }

    def _tool_search_music(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        query = str(args.get("query") or "").strip()
        if not query:
            return {"error": "Missing query."}
        limit = max(1, min(10, int(args.get("limit") or 5)))
        tracks = self.cp.service_manager.service.search(query)
        return {
            "count": len(tracks),
            "results": [
                {"index": i + 1, "title": t.name, "url": t._url}
                for i, t in enumerate(tracks[:limit])
            ],
        }

    def _tool_play_music(self, args: Dict[str, Any], user: Optional[User], **_: Any) -> Dict[str, Any]:
        query = str(args.get("query") or "").strip()
        if not query:
            return {"error": "Missing query."}
        tracks = self.cp.service_manager.service.search(query)
        if not tracks:
            return {"error": f"No results found for '{query}'."}
        if self.cp.config.general.send_channel_messages and user is not None:
            self._schedule(
                self.cp.ttclient.send_message,
                self.cp.translator.translate("{nickname} requested {request}").format(
                    nickname=user.nickname, request=query
                ),
                type=2,
            )
        self._schedule(self.cp.player.play, tracks)
        return {
            "status": "playing",
            "title": tracks[0].name,
            "url": tracks[0]._url,
            "playlist_size": len(tracks),
        }

    def _tool_play_url(self, args: Dict[str, Any], user: Optional[User], is_admin: bool, **_: Any) -> Dict[str, Any]:
        url = str(args.get("url") or "").strip()
        if not url:
            return {"error": "Missing url."}
        tracks = self.cp.module_manager.streamer.get(url, is_admin)
        if self.cp.config.general.send_channel_messages and user is not None:
            self._schedule(
                self.cp.ttclient.send_message,
                self.cp.translator.translate("{nickname} requested playing from a URL").format(
                    nickname=user.nickname
                ),
                type=2,
            )
        self._schedule(self.cp.player.play, tracks)
        return {
            "status": "playing",
            "title": tracks[0].name or tracks[0]._url,
            "url": tracks[0]._url,
        }

    def _tool_control_playback(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        action = str(args.get("action") or "").strip().lower()
        value = str(args.get("value") or "").strip()
        p = self.cp.player

        if action == "pause":
            self._schedule(p.pause)
            return {"status": "paused"}
        if action == "resume":
            self._schedule(p.play)
            return {"status": "resumed"}
        if action == "stop":
            self._schedule(p.stop)
            return {"status": "stopped"}
        if action == "next":
            self._schedule(p.next)
            return {"status": "skipped_next"}
        if action == "previous":
            self._schedule(p.previous)
            return {"status": "skipped_previous"}
        if action == "select_track":
            idx = int(value)
            if idx < 1 or idx > len(p.track_list):
                return {"error": f"Track index must be between 1 and {len(p.track_list)}."}
            self._schedule(p.play_by_index, idx - 1)
            return {"status": "selected", "index": idx, "title": p.track_list[idx - 1]._name}
        if action == "set_volume":
            vol = int(value)
            max_vol = self.cp.config.player.max_volume
            if vol < 0 or vol > max_vol:
                return {"error": f"Volume must be between 0 and {max_vol}."}
            p.set_volume(vol)
            return {"status": "volume_updated", "volume": vol}
        if action == "set_speed":
            spd = float(value)
            if spd < 0.25 or spd > 4.0:
                return {"error": "Speed must be between 0.25 and 4.0."}
            p.set_speed(spd)
            return {"status": "speed_updated", "speed": spd}
        if action == "seek_forward":
            step = float(value) if value else None
            p.seek_forward(step)
            return {"status": "seeked_forward", "step": step}
        if action == "seek_back":
            step = float(value) if value else None
            p.seek_back(step)
            return {"status": "seeked_back", "step": step}
        if action == "set_mode":
            mode = _MODE_ALIASES.get(value.lower())
            if mode is None:
                return {"error": "Unknown mode. Use single_track, repeat_track, track_list, repeat_track_list, or random."}
            if mode == Mode.Random:
                p.shuffle(True)
            elif p.mode == Mode.Random:
                p.shuffle(False)
            p.mode = mode
            return {"status": "mode_updated", "mode": mode.name}
        return {"error": f"Unsupported action '{action}'."}

    def _tool_get_recents(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        limit = max(1, min(20, int(args.get("limit") or 10)))
        recents = list(self.cp.cache.recents)[::-1][:limit]
        return {
            "count": len(recents),
            "recents": [
                {
                    "index": i + 1,
                    "name": getattr(t, "_name", "") or getattr(t, "_url", ""),
                    "url": getattr(t, "_source_url", "") or getattr(t, "_url", ""),
                }
                for i, t in enumerate(recents)
            ],
        }

    def _tool_get_favorites(self, args: Dict[str, Any], user: Optional[User], **_: Any) -> Dict[str, Any]:
        uname = user.username if user else ""
        favs = self.cp.cache.favorites.get(uname, []) if uname else []
        return {
            "username": uname,
            "count": len(favs),
            "favorites": [
                {
                    "index": i + 1,
                    "name": getattr(t, "_name", "") or getattr(t, "_url", ""),
                    "url": getattr(t, "_source_url", "") or getattr(t, "_url", ""),
                }
                for i, t in enumerate(favs[:20])
            ],
        }

    def _tool_get_server_overview(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        channels = self._list_channels()
        ch_map = {c["id"]: c["path"] for c in channels}
        users = self._list_users(ch_map)
        settings = self._load_settings()
        return {
            "bot_user_id": int(self.cp.ttclient.tt.getMyUserID()),
            "bot_channel_id": int(self.cp.ttclient.tt.getMyChannelID()),
            "welcome_greetings": {
                "welcome_enabled": settings["welcome_enabled"],
                "welcome_broadcast": settings["welcome_broadcast"],
                "welcome_direct": settings["welcome_direct"],
                "welcome_ai_enabled": settings["welcome_ai_enabled"],
            },
            "channel_chat": {
                "enabled": settings["channel_chat_enabled"],
                "mode": settings["channel_chat_mode"],
                "aliases": settings["channel_chat_aliases"],
            },
            "channels": channels,
            "users": users,
        }

    def _tool_move_user(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        uq = str(args.get("user_query") or "").strip()
        cq = str(args.get("target_channel") or "").strip()
        u, u_matches = self._resolve_user(uq)
        if not u:
            return {"error": f"Could not uniquely match user '{uq}'.", "matches": u_matches[:5]}
        c, c_matches = self._resolve_channel(cq)
        if not c:
            return {"error": f"Could not uniquely match channel '{cq}'.", "matches": c_matches[:5]}
        cmd = self.cp.ttclient.tt.doMoveUser(u["id"], c["id"])
        if cmd <= 0:
            return {"error": "TeamTalk failed to enqueue doMoveUser command."}
        res = self.cp.ttclient.wait_for_command_result(cmd, timeout=5.0)
        if res is None:
            return {"error": "Timed out waiting for move confirmation."}
        if hasattr(res, "command_id"):
            return {"error": f"TeamTalk error: {res.message}"}
        return {"status": "moved", "user": u["nickname"], "username": u["username"], "channel": c["path"]}

    def _tool_kick_user(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        uq = str(args.get("user_query") or "").strip()
        from_server = bool(args.get("from_server", False))
        u, u_matches = self._resolve_user(uq)
        if not u:
            return {"error": f"Could not uniquely match user '{uq}'.", "matches": u_matches[:5]}
        if u["id"] == int(self.cp.ttclient.tt.getMyUserID()):
            return {"error": "Refusing to kick myself."}
        chan_id = 0 if from_server else u["channel_id"]
        cmd = self.cp.ttclient.tt.doKickUser(u["id"], chan_id)
        if cmd <= 0:
            return {"error": "TeamTalk failed to enqueue doKickUser command."}
        res = self.cp.ttclient.wait_for_command_result(cmd, timeout=5.0)
        if res is None:
            return {"error": "Timed out waiting for kick confirmation."}
        if hasattr(res, "command_id"):
            return {"error": f"TeamTalk error: {res.message}"}
        return {"status": "kicked", "user": u["nickname"], "from_server": from_server}

    def _tool_join_channel(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        cq = str(args.get("target_channel") or "").strip()
        password = str(args.get("password") or "")
        c, c_matches = self._resolve_channel(cq)
        if not c:
            return {"error": f"Could not uniquely match channel '{cq}'.", "matches": c_matches[:5]}

        if not password:
            my_id = int(self.cp.ttclient.tt.getMyUserID())
            cmd = self.cp.ttclient.tt.doMoveUser(my_id, c["id"])
            if cmd > 0:
                res = self.cp.ttclient.wait_for_command_result(cmd, timeout=5.0)
                if res is not None and not hasattr(res, "command_id"):
                    return {"status": "moved_self", "channel": c["path"], "method": "admin_move"}

        cmd = self.cp.ttclient.join_channel(c["id"], password)
        res = self.cp.ttclient.wait_for_command_result(cmd, timeout=8.0)
        if res is None:
            return {"error": "Timed out joining channel."}
        if hasattr(res, "command_id"):
            return {"error": f"TeamTalk error: {res.message}"}
        return {"status": "joined", "channel": c["path"], "method": "join_channel"}

    def _tool_send_message_to_server(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        scope = str(args.get("scope") or "").strip().lower()
        text = str(args.get("text") or "").strip()
        if not text:
            return {"error": "Message text cannot be empty."}
        if scope == "broadcast":
            self.cp.ttclient.send_message(text, type=3)
            return {"status": "sent", "scope": "broadcast"}
        if scope == "channel":
            self.cp.ttclient.send_message(text, type=2)
            ch_chat = getattr(self.cp, "channel_chat", None)
            if ch_chat is not None:
                try:
                    cid = int(self.cp.ttclient.tt.getMyChannelID())
                    ch_chat.record_bot_message(cid, text)
                except Exception:
                    pass
            return {"status": "sent", "scope": "channel"}
        if scope == "user":
            uq = str(args.get("target_user") or "").strip()
            u, u_matches = self._resolve_user(uq)
            if not u:
                return {"error": f"Could not uniquely match user '{uq}'.", "matches": u_matches[:5]}
            self.cp.ttclient.send_message(text, user=u["id"], type=1)
            return {"status": "sent", "scope": "user", "target": u["nickname"]}
        return {"error": "Invalid scope. Use 'channel', 'user', or 'broadcast'."}

    def _tool_update_bot_profile(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        changed: Dict[str, Any] = {}
        if "nickname" in args and str(args["nickname"]).strip():
            nick = str(args["nickname"]).strip()
            self.cp.ttclient.change_nickname(nick)
            changed["nickname"] = nick
        if "status" in args:
            st = str(args["status"] or "")
            self.cp.ttclient.change_status_text(st)
            changed["status"] = st
        if "locked" in args and args["locked"] is not None:
            self.cp.locked = bool(args["locked"])
            changed["locked"] = self.cp.locked
        if "voice_transmission" in args and args["voice_transmission"] is not None:
            enable = bool(args["voice_transmission"])
            if enable and not self.cp.ttclient.is_voice_transmission_enabled:
                self.cp.ttclient.enable_voice_transmission()
            elif not enable and self.cp.ttclient.is_voice_transmission_enabled:
                self.cp.ttclient.disable_voice_transmission()
            changed["voice_transmission"] = enable
        return {"status": "updated", "changes": changed}

    def _tool_configure_welcome_greetings(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        settings = self._load_settings()
        updated = False
        if "enabled" in args and args["enabled"] is not None:
            settings["welcome_enabled"] = bool(args["enabled"])
            updated = True
        if "send_broadcast" in args and args["send_broadcast"] is not None:
            settings["welcome_broadcast"] = bool(args["send_broadcast"])
            updated = True
        if "send_direct" in args and args["send_direct"] is not None:
            settings["welcome_direct"] = bool(args["send_direct"])
            updated = True
        if "ai_greetings" in args and args["ai_greetings"] is not None:
            settings["welcome_ai_enabled"] = bool(args["ai_greetings"])
            updated = True
        if updated:
            self._save_settings(settings)
        return {"status": "updated" if updated else "current", **settings}

    def _tool_get_bot_logs(self, args: Dict[str, Any], secrets: List[str], **_: Any) -> Dict[str, Any]:
        n = max(1, min(120, int(args.get("lines") or 40)))
        grep = str(args.get("grep") or "").strip().lower()
        log_path = os.path.join(self.cp.config_manager.config_dir, self.cp.config.logger.file_name)
        if not os.path.isfile(log_path):
            return {"error": "Log file not found."}
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            all_lines = f.readlines()
        if grep:
            all_lines = [ln for ln in all_lines if grep in ln.lower()]
        tail = "".join(all_lines[-n:])
        tail = _redact_text(tail, secrets)
        if len(tail) > 3500:
            tail = "...(truncated)\n" + tail[-3500:]
        return {"lines_returned": min(n, len(all_lines)), "content": tail}

    def _tool_get_server_system_status(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        import yt_dlp

        uptime_sec = None
        if os.path.isfile("/proc/uptime"):
            with open("/proc/uptime", "r", encoding="utf-8") as f:
                uptime_sec = float(f.read().split()[0])
        load_avg = ""
        if os.path.isfile("/proc/loadavg"):
            with open("/proc/loadavg", "r", encoding="utf-8") as f:
                load_avg = " ".join(f.read().split()[:3])
        mem_info: Dict[str, int] = {}
        if os.path.isfile("/proc/meminfo"):
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                for line in f:
                    k, v = line.split(":", 1)
                    if k in ("MemTotal", "MemAvailable"):
                        mem_info[k] = int(v.strip().split()[0]) // 1024
        disk = shutil.disk_usage(self.cp.config_manager.config_dir)
        env = self.cp.gemini_client._load_env()
        settings = self._load_settings()
        mem_store = getattr(self.cp, "memory_store", None)
        memory_stats = mem_store.get_stats() if mem_store is not None else {}
        return {
            "uptime_hours": round(uptime_sec / 3600.0, 2) if uptime_sec is not None else None,
            "load_avg_1_5_15": load_avg,
            "mem_total_mb": mem_info.get("MemTotal"),
            "mem_available_mb": mem_info.get("MemAvailable"),
            "disk_free_gb": round(disk.free / (1024**3), 2),
            "disk_total_gb": round(disk.total / (1024**3), 2),
            "yt_dlp_version": yt_dlp.version.__version__,
            "gemini_model": env.get("GEMINI_MODEL", "gemini-4-hydrogen"),
            "gemini_thinking_level": env.get("GEMINI_THINKING_LEVEL", "low"),
            "welcome_greetings": {
                "welcome_enabled": settings["welcome_enabled"],
                "welcome_broadcast": settings["welcome_broadcast"],
                "welcome_direct": settings["welcome_direct"],
                "welcome_ai_enabled": settings["welcome_ai_enabled"],
            },
            "channel_chat": {
                "enabled": settings["channel_chat_enabled"],
                "mode": settings["channel_chat_mode"],
                "aliases": settings["channel_chat_aliases"],
            },
            "memory_stats": memory_stats,
            "connected_users": len(self._list_users()),
        }

    def _tool_run_python(self, args: Dict[str, Any], secrets: List[str], **_: Any) -> Dict[str, Any]:
        code = str(args.get("code") or "")
        if not code.strip():
            return {"error": "Missing Python code."}
        sanitized_env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": "/tmp",
            "LANG": "C.UTF-8",
            "PYTHONIOENCODING": "utf-8",
        }
        try:
            proc = subprocess.run(
                ["python3", "-I", "-c", code],
                cwd="/tmp",
                capture_output=True,
                text=True,
                timeout=15,
                env=sanitized_env,
            )
            stdout = _redact_text(proc.stdout or "", secrets)[:3000]
            stderr = _redact_text(proc.stderr or "", secrets)[:1500]
            return {"exit_code": proc.returncode, "stdout": stdout, "stderr": stderr}
        except subprocess.TimeoutExpired:
            return {"error": "Python execution timed out after 15 seconds."}
