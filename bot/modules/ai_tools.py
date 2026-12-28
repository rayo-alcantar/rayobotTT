from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import json
import logging
import os
import random
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from threading import Lock, Timer
import time
from typing import Any, Deque, Dict, List, Optional, Tuple, TYPE_CHECKING

from bot import app_vars
from bot.TeamTalk.structs import User, UserRight, UserType
from bot.commands.task_processor import Task
from bot.modules.media_downloader import InsufficientSpaceError, download_audio_ytdlp
from bot.player.enums import Mode, State, TrackType
import requests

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
    "configure_autoplay",
    "memory_edit_core",
    "delete_channel_file",
    "update_channel_settings",
    "get_server_and_bot_config",
    "update_server_properties",
    "update_bot_config",
    "list_ai_models",
    "set_ai_model",
    "restart_service",
    "schedule_task",
    "list_scheduled_tasks",
    "manage_scheduled_task",
    "self_update_bot",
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
    "autoplay_enabled": False,
    "autoplay_mode": "smart",
}

_VALID_CHAT_MODES = ("smart", "mentions_only")
_VALID_AUTOPLAY_MODES = ("smart", "related")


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
            "name": "get_channel_files",
            "description": "List files and storage quota/usage/free space in a TeamTalk channel (defaults to the bot's current channel).",
            "parameters": {
                "type": "object",
                "properties": {
                    "target_channel": {
                        "type": "string",
                        "description": "Optional channel ID, path, or name. Omit to inspect the bot's current channel.",
                    },
                },
            },
        },
        {
            "name": "download_and_upload_track",
            "description": "Download an audio track via yt-dlp (either the currently playing track when query_or_url is omitted, or a requested song name or URL) and upload it to the TeamTalk channel after verifying available channel disk space.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query_or_url": {
                        "type": "string",
                        "description": "Optional song name/artist or YouTube/media URL. Omit or leave empty to download the currently playing track.",
                    },
                    "target_channel": {
                        "type": "string",
                        "description": "Optional target channel (admins only; regular users upload to the bot's current channel).",
                    },
                    "audio_format": {
                        "type": "string",
                        "enum": ["m4a", "mp3", "best"],
                        "description": "Audio format to download (default 'm4a').",
                    },
                    "auto_delete_after": {
                        "type": "integer",
                        "description": "Admin only: override auto-delete delay in seconds (0 keeps the file permanently).",
                    },
                },
            },
        },
        {
            "name": "get_changelog_and_updates",
            "description": "Read the bot's local CHANGELOG.md release notes and optionally check the remote GitHub repository for newer versions or commits.",
            "parameters": {
                "type": "object",
                "properties": {
                    "check_remote": {
                        "type": "boolean",
                        "description": "Check GitHub for newer releases/commits (default true).",
                    },
                    "max_chars": {
                        "type": "integer",
                        "description": "Maximum changelog characters to return (300-5000, default 2500).",
                    },
                },
            },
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
            "name": "recommend_music",
            "description": "Recommend songs tailored to mood, context, memory, energy, user music taste, and recent listening history. Optionally plays the top recommendation.",
            "parameters": {
                "type": "object",
                "properties": {
                    "mood": {
                        "type": "string",
                        "description": "Optional mood, vibe, activity, or era (e.g. 'chill coding', 'nostalgic 2000s rock', 'upbeat').",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Number of recommendations to return (1-5, default 3).",
                    },
                    "play_first": {
                        "type": "boolean",
                        "description": "If true, immediately start playing the first recommended track.",
                    },
                },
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
                    "name": "delete_channel_file",
                    "description": "Admin only: Delete one or more uploaded files from a TeamTalk channel to manage or free storage space.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "file_query": {
                                "type": "string",
                                "description": "File ID or partial filename to delete.",
                            },
                            "target_channel": {
                                "type": "string",
                                "description": "Optional channel ID, path, or name (defaults to bot's current channel).",
                            },
                            "delete_all": {
                                "type": "boolean",
                                "description": "If true, delete all files in the channel (or all matching older_than_hours).",
                            },
                            "older_than_hours": {
                                "type": "number",
                                "description": "Optional age threshold in hours; only delete files older than this.",
                            },
                        },
                    },
                },
                {
                    "name": "update_channel_settings",
                    "description": "Admin only: Modify a TeamTalk channel's disk quota (MB), topic, or max users live, and optionally persist the server config.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "target_channel": {
                                "type": "string",
                                "description": "Channel ID, path, or name (defaults to bot's current channel).",
                            },
                            "disk_quota_mb": {
                                "type": "number",
                                "description": "New channel disk quota in megabytes (e.g. 500 or 2048; 0 disables uploads).",
                            },
                            "topic": {"type": "string", "description": "Optional new channel topic."},
                            "max_users": {"type": "integer", "description": "Optional max users limit for the channel."},
                            "save_server_config": {
                                "type": "boolean",
                                "description": "Persist TeamTalk server config with doSaveConfig (default true).",
                            },
                        },
                    },
                },
                {
                    "name": "get_server_and_bot_config",
                    "description": "Admin only: Inspect TeamTalk server properties, per-channel storage quotas/usage, non-secret bot config.json settings, and AI settings.",
                    "parameters": {"type": "object", "properties": {}},
                },
                {
                    "name": "update_server_properties",
                    "description": "Admin only: Update TeamTalk server properties (server name, MOTD, max users, auto_save, user timeout) live and optionally save server config.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "server_name": {"type": "string"},
                            "motd": {"type": "string"},
                            "max_users": {"type": "integer"},
                            "auto_save": {"type": "boolean"},
                            "user_timeout": {"type": "integer"},
                            "save_server_config": {"type": "boolean"},
                        },
                    },
                },
                {
                    "name": "update_bot_config",
                    "description": "Admin only: Update non-secret bot configuration settings (delete_uploaded_files_after, send_channel_messages, default_volume, max_volume, language, start_channel) and save config.json.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "delete_uploaded_files_after": {
                                "type": "integer",
                                "description": "Seconds before auto-deleting uploaded files (0 disables auto-delete).",
                            },
                            "send_channel_messages": {"type": "boolean"},
                            "default_volume": {"type": "integer"},
                            "max_volume": {"type": "integer"},
                            "language": {"type": "string"},
                            "start_channel": {"type": "string"},
                            "save": {"type": "boolean", "description": "Persist changes to config.json (default true)."},
                        },
                    },
                },
                {
                    "name": "list_ai_models",
                    "description": "Admin only: List the active Gemini model, active thinking level, and available chat-compatible Gemini models (including Gemini 4 Helium, Hydrogen, Neon/Carbon/Argon, and Gemini 3.5 Flash/Flash Lite) from the live API or curated catalog.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "force_refresh": {
                                "type": "boolean",
                                "description": "Bypass the short cache and query the Gemini API again.",
                            },
                            "include_all": {
                                "type": "boolean",
                                "description": "Include specialized non-chat models (default false).",
                            },
                        },
                    },
                },
                {
                    "name": "set_ai_model",
                    "description": "Admin only: Switch the active Gemini AI model (and optionally thinking level) in data/.env. Accepts exact model IDs or natural aliases like 'helium', 'gemini-4-helium', 'hydrogen', '3.5 flash', or '3.5 flash lite'. Changes apply immediately on the next request; set restart_bot=true only if a full restart is requested or needed.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "model": {
                                "type": "string",
                                "description": "Model ID or friendly alias (e.g. 'helium', 'gemini-4-helium', 'gemini-3.5-flash', '3.5 lite').",
                            },
                            "thinking_level": {
                                "type": "string",
                                "enum": ["minimal", "low", "medium", "high", "xhigh"],
                                "description": "Optional thinking depth override.",
                            },
                            "validate": {
                                "type": "boolean",
                                "description": "Verify the model exists in the live API catalog before saving (default true).",
                            },
                            "restart_bot": {
                                "type": "boolean",
                                "description": "Schedule a graceful bot restart after replying (default false; .env reloads live).",
                            },
                        },
                        "required": ["model"],
                    },
                },
                {
                    "name": "restart_service",
                    "description": "Admin only: Restart the bot process gracefully ('bot') or trigger an external TeamTalk server restart command if configured ('tt_server').",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "target": {
                                "type": "string",
                                "enum": ["bot", "tt_server"],
                                "description": "Target service to restart (default 'bot').",
                            },
                        },
                    },
                },
                {
                    "name": "schedule_task",
                    "description": "Admin only: Schedule a one-shot delayed task or a recurring automated task (e.g. move to a channel in 2 minutes, check downloads every 24 hours, or run daily at HH:MM UTC).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string", "description": "Short task title."},
                            "instruction": {
                                "type": "string",
                                "description": "Exact action instruction for the assistant to execute when the schedule fires.",
                            },
                            "delay_seconds": {
                                "type": "integer",
                                "description": "Run once after this many seconds (minimum 5), or delay first run of an interval task.",
                            },
                            "interval_seconds": {
                                "type": "integer",
                                "description": "Repeat every N seconds (minimum 60, e.g. 86400 for every 24 hours).",
                            },
                            "daily_time_utc": {
                                "type": "string",
                                "description": "Run daily at 'HH:MM' in UTC (24-hour format).",
                            },
                            "run_at_iso": {
                                "type": "string",
                                "description": "Run once at an ISO-8601 UTC timestamp.",
                            },
                            "notify_scope": {
                                "type": "string",
                                "enum": ["creator", "channel", "broadcast", "none"],
                                "description": "Where to report the task result (default 'creator').",
                            },
                            "max_runs": {
                                "type": "integer",
                                "description": "Optional max executions for recurring tasks (0 = unlimited).",
                            },
                        },
                        "required": ["name", "instruction"],
                    },
                },
                {
                    "name": "list_scheduled_tasks",
                    "description": "Admin only: List all persistent scheduled tasks with next run time, status, and run count.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "include_disabled": {"type": "boolean"},
                        },
                    },
                },
                {
                    "name": "manage_scheduled_task",
                    "description": "Admin only: Cancel, enable, disable, or immediately run a scheduled task by ID.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "task_id": {"type": "string", "description": "Task ID (e.g. tsk_a1b2c3d4)."},
                            "action": {
                                "type": "string",
                                "enum": ["cancel", "enable", "disable", "run_now"],
                            },
                        },
                        "required": ["task_id", "action"],
                    },
                },
                {
                    "name": "self_update_bot",
                    "description": "Admin only: Pull updates and restart if running from a clean git checkout or configured RAYOBOT_SELF_UPDATE_CMD, or report exact host Docker update commands.",
                    "parameters": {"type": "object", "properties": {}},
                },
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
                    "name": "configure_autoplay",
                    "description": "Admin only: Enable/disable automatic next-track autoplay when the queue ends, or change its mode ('smart' AI-powered or 'related' zero-cost search).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "enabled": {"type": "boolean", "description": "Enable or disable autoplay."},
                            "mode": {
                                "type": "string",
                                "enum": ["smart", "related"],
                                "description": "'smart' uses Gemini + history + YouTube fallback; 'related' uses zero-cost YouTube search only.",
                            },
                        },
                    },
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
                                elif k == "autoplay_mode":
                                    if s_val in _VALID_AUTOPLAY_MODES:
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
            quota_bytes = int(getattr(ch, "nDiskQuota", 0) or 0)
            channels.append(
                {
                    "id": cid,
                    "parent_id": int(ch.nParentID),
                    "name": _decode_tt(ch.szName),
                    "path": path or "/",
                    "topic": _decode_tt(ch.szTopic),
                    "has_password": bool(ch.bPassword),
                    "max_users": int(ch.nMaxUsers),
                    "disk_quota_bytes": quota_bytes,
                    "disk_quota_mb": round(quota_bytes / (1024 * 1024), 2),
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

    def _tool_recommend_music(
        self, args: Dict[str, Any], user: Optional[User] = None, **_: Any
    ) -> Dict[str, Any]:
        mood = str(args.get("mood") or "").strip()
        limit = max(1, min(5, int(args.get("limit") or 3)))
        play_first = bool(args.get("play_first", False))
        seed = (
            self.cp.player.track
            if self.cp.player.state != State.Stopped
            else None
        )
        recommender = self.cp.music_recommender
        result = recommender.recommend(
            mood=mood,
            username=(user.username if user else "") or "",
            limit=limit,
            seed_track=seed,
            resolve_urls=True,
        )
        tracks = result.pop("tracks", [])
        if play_first and tracks:
            self._schedule(self.cp.player.play, tracks)
            result["status"] = "playing"
            result["playing_title"] = tracks[0].name
        else:
            result["status"] = "recommended"
        return result

    def _tool_configure_autoplay(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        settings = self._load_settings()
        updated = False
        if "enabled" in args and args["enabled"] is not None:
            settings["autoplay_enabled"] = bool(args["enabled"])
            updated = True
        if "mode" in args and args["mode"] is not None:
            mode = str(args["mode"]).strip().lower()
            if mode not in _VALID_AUTOPLAY_MODES:
                return {"error": "Invalid autoplay mode. Use 'smart' or 'related'."}
            settings["autoplay_mode"] = mode
            updated = True
        if updated:
            self._save_settings(settings)
        return {
            "status": "updated" if updated else "current",
            "autoplay_enabled": settings["autoplay_enabled"],
            "autoplay_mode": settings["autoplay_mode"],
        }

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

    @staticmethod
    def _encode_tt_field(current_val: Any, text: str) -> Any:
        if isinstance(current_val, (bytes, bytearray)) or os.supports_bytes_environ:
            return text.encode("utf-8")
        return text

    @staticmethod
    def _parse_upload_time(upload_time_str: str) -> Optional[float]:
        raw = (upload_time_str or "").strip()
        if not raw:
            return None
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M"):
            try:
                return datetime.strptime(raw, fmt).replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                continue
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None

    def _get_channel_storage(self, channel_id: int) -> Dict[str, Any]:
        tt = self.cp.ttclient.tt
        ch = tt.getChannel(channel_id)
        quota_bytes = max(0, int(getattr(ch, "nDiskQuota", 0) or 0))
        path = _decode_tt(tt.getChannelPath(channel_id)) or _decode_tt(getattr(ch, "szName", "")) or "/"
        raw_files = tt.getChannelFiles(channel_id) or []
        files: List[Dict[str, Any]] = []
        used_bytes = 0
        for f in raw_files:
            sz = max(0, int(getattr(f, "nFileSize", 0) or 0))
            used_bytes += sz
            files.append(
                {
                    "id": int(getattr(f, "nFileID", 0) or 0),
                    "name": _decode_tt(getattr(f, "szFileName", "")),
                    "size_bytes": sz,
                    "size_mb": round(sz / (1024 * 1024), 2),
                    "uploaded_by": _decode_tt(getattr(f, "szUsername", "")),
                    "upload_time": _decode_tt(getattr(f, "szUploadTime", "")),
                }
            )
        free_bytes = max(0, quota_bytes - used_bytes)
        return {
            "channel_id": channel_id,
            "channel_path": path,
            "quota_bytes": quota_bytes,
            "quota_mb": round(quota_bytes / (1024 * 1024), 2),
            "used_bytes": used_bytes,
            "used_mb": round(used_bytes / (1024 * 1024), 2),
            "free_bytes": free_bytes,
            "free_mb": round(free_bytes / (1024 * 1024), 2),
            "file_count": len(files),
            "files": files,
        }

    def _bot_has_upload_permission(self) -> bool:
        try:
            me = self.cp.ttclient.user
            acct = getattr(me, "user_account", None)
            if acct is None:
                return True
            if getattr(acct, "type", None) == UserType.Admin:
                return True
            rights = getattr(acct, "rights", None)
            if rights is None:
                return True
            return bool((rights & UserRight.UploadFiles) == UserRight.UploadFiles)
        except Exception:
            return True

    def _resolve_target_channel_id(
        self, target_channel: Optional[str], is_admin: bool
    ) -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
        my_cid = int(self.cp.ttclient.tt.getMyChannelID())
        cq = (target_channel or "").strip()
        if not cq:
            return my_cid, None
        c, matches = self._resolve_channel(cq)
        if not c:
            return None, {"error": f"Could not uniquely match channel '{cq}'.", "matches": matches[:5]}
        if not is_admin and int(c["id"]) != my_cid:
            return None, {"error": "Permission denied: regular users can only target the bot's current channel."}
        return int(c["id"]), None

    def _tool_get_channel_files(
        self, args: Dict[str, Any], is_admin: bool = False, **_: Any
    ) -> Dict[str, Any]:
        cid, err = self._resolve_target_channel_id(args.get("target_channel"), is_admin=True)
        if err is not None or cid is None:
            return err or {"error": "Channel not found."}
        return self._get_channel_storage(cid)

    def _tool_download_and_upload_track(
        self, args: Dict[str, Any], is_admin: bool = False, **_: Any
    ) -> Dict[str, Any]:
        if not self._bot_has_upload_permission():
            return {"error": "The bot account does not have TeamTalk file upload permission."}

        cid, err = self._resolve_target_channel_id(args.get("target_channel"), is_admin=is_admin)
        if err is not None or cid is None:
            return err or {"error": "Channel not found."}

        storage = self._get_channel_storage(cid)
        if storage["quota_bytes"] <= 0 or storage["free_bytes"] <= 0:
            return {
                "error": (
                    f"Insufficient storage space in channel '{storage['channel_path']}': "
                    f"free={storage['free_mb']} MB, used={storage['used_mb']} MB, quota={storage['quota_mb']} MB."
                ),
                "channel": storage["channel_path"],
                "quota_mb": storage["quota_mb"],
                "used_mb": storage["used_mb"],
                "free_mb": storage["free_mb"],
                "file_count": storage["file_count"],
                "files": storage["files"][:10],
            }

        query_or_url = str(args.get("query_or_url") or "").strip()
        if not query_or_url:
            player = getattr(self.cp, "player", None)
            if player is None or getattr(player, "state", State.Stopped) == State.Stopped:
                return {"error": "Nothing is currently playing. Specify a song name or URL to download."}
            tr = player.track
            if not tr:
                return {"error": "No active track found. Specify a song name or URL to download."}
            if getattr(tr, "type", None) == TrackType.Live:
                return {"error": "Live streams cannot be downloaded."}
            extra = getattr(tr, "extra_info", None) or {}
            query_or_url = (
                (extra.get("webpage_url") if isinstance(extra, dict) else "")
                or getattr(tr, "_source_url", "")
                or getattr(tr, "url", "")
            ).strip()
            if not query_or_url:
                return {"error": "Active track has no downloadable source URL."}

        audio_format = str(args.get("audio_format") or "m4a").strip().lower()
        yt_cfg = getattr(getattr(self.cp.config, "services", None), "yt", None)
        cookiefile_path = getattr(yt_cfg, "cookiefile_path", "") if yt_cfg else ""
        config_manager = getattr(self.cp, "config_manager", None)
        raw_config_dir = getattr(config_manager, "config_dir", None)
        config_dir = (
            raw_config_dir if isinstance(raw_config_dir, (str, os.PathLike)) else None
        )

        if is_admin and args.get("auto_delete_after") is not None:
            auto_delete = max(0, int(args["auto_delete_after"]))
        else:
            auto_delete = max(
                0,
                int(getattr(getattr(self.cp.config, "general", None), "delete_uploaded_files_after", 300)),
            )

        with tempfile.TemporaryDirectory() as tmp_dir:
            try:
                dl_info = download_audio_ytdlp(
                    query_or_url=query_or_url,
                    output_dir=tmp_dir,
                    cookiefile_path=cookiefile_path,
                    audio_format=audio_format,
                    max_filesize_bytes=storage["free_bytes"],
                    config_dir=config_dir,
                )
            except InsufficientSpaceError as exc:
                return {
                    "error": str(exc),
                    "channel": storage["channel_path"],
                    "required_mb": round(exc.required_bytes / (1024 * 1024), 2),
                    "free_mb": storage["free_mb"],
                    "used_mb": storage["used_mb"],
                    "quota_mb": storage["quota_mb"],
                    "file_count": storage["file_count"],
                    "files": storage["files"][:10],
                }
            except ValueError as exc:
                return {"error": str(exc)}

            cmd_id = self.cp.ttclient.send_file(cid, dl_info["file_path"])
            if not cmd_id or cmd_id <= 0:
                return {"error": "TeamTalk failed to start file upload."}
            uploaded_file, tt_err = self.cp.ttclient.wait_for_upload_result(
                cmd_id, dl_info["file_name"], timeout=90.0
            )
            if tt_err is not None:
                return {
                    "error": f"TeamTalk upload failed: {getattr(tt_err, 'message', tt_err)}",
                    "channel": storage["channel_path"],
                    "free_mb": storage["free_mb"],
                    "quota_mb": storage["quota_mb"],
                }
            if uploaded_file is None:
                return {"error": "Timed out waiting for TeamTalk file upload confirmation."}

        if auto_delete > 0:
            timer = Timer(
                float(auto_delete),
                self.cp.ttclient.delete_file,
                args=(cid, uploaded_file.id),
            )
            timer.daemon = True
            timer.start()

        remaining_free_bytes = max(0, storage["free_bytes"] - dl_info["size_bytes"])
        return {
            "status": "uploaded",
            "file_id": uploaded_file.id,
            "file_name": uploaded_file.name,
            "title": dl_info["title"],
            "size_mb": round(dl_info["size_bytes"] / (1024 * 1024), 2),
            "format": dl_info["ext"],
            "channel": storage["channel_path"],
            "auto_delete_after_sec": auto_delete,
            "remaining_free_mb": round(remaining_free_bytes / (1024 * 1024), 2),
        }

    def _tool_delete_channel_file(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        cid, err = self._resolve_target_channel_id(args.get("target_channel"), is_admin=True)
        if err is not None or cid is None:
            return err or {"error": "Channel not found."}
        storage = self._get_channel_storage(cid)
        files = storage["files"]
        if not files:
            return {"status": "empty", "channel": storage["channel_path"], "deleted": [], "count": 0}

        delete_all = bool(args.get("delete_all", False))
        older_hours = args.get("older_than_hours")
        file_query = str(args.get("file_query") or "").strip()

        targets: List[Dict[str, Any]] = []
        if older_hours is not None:
            cutoff_ts = time.time() - (float(older_hours) * 3600.0)
            for f in files:
                up_ts = self._parse_upload_time(f.get("upload_time", ""))
                if up_ts is not None and up_ts <= cutoff_ts:
                    if not file_query or file_query.lower() in f["name"].lower() or file_query == str(f["id"]):
                        targets.append(f)
        elif delete_all:
            targets = list(files)
        elif file_query:
            if file_query.isdigit():
                fid = int(file_query)
                targets = [f for f in files if f["id"] == fid]
            if not targets:
                q_low = file_query.lower()
                exact = [f for f in files if f["name"].lower() == q_low]
                targets = exact if exact else [f for f in files if q_low in f["name"].lower()]
        else:
            return {"error": "Provide file_query, older_than_hours, or delete_all=true."}

        if not targets:
            return {"error": "No matching files found to delete.", "channel": storage["channel_path"]}

        deleted: List[Dict[str, Any]] = []
        errors_list: List[str] = []
        freed_bytes = 0
        for f in targets:
            cmd = self.cp.ttclient.delete_file(cid, f["id"])
            res = self.cp.ttclient.wait_for_command_result(cmd, timeout=5.0)
            if res is None:
                errors_list.append(f"Timed out deleting '{f['name']}' (#{f['id']})")
            elif hasattr(res, "command_id"):
                errors_list.append(f"Error deleting '{f['name']}': {res.message}")
            else:
                deleted.append({"id": f["id"], "name": f["name"], "size_mb": f["size_mb"]})
                freed_bytes += f["size_bytes"]

        return {
            "status": "deleted" if deleted else "failed",
            "channel": storage["channel_path"],
            "count": len(deleted),
            "freed_mb": round(freed_bytes / (1024 * 1024), 2),
            "deleted": deleted,
            "errors": errors_list,
        }

    def _tool_update_channel_settings(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        cid, err = self._resolve_target_channel_id(args.get("target_channel"), is_admin=True)
        if err is not None or cid is None:
            return err or {"error": "Channel not found."}

        tt = self.cp.ttclient.tt
        ch = tt.getChannel(cid)
        if args.get("disk_quota_mb") is not None:
            mb = max(0.0, float(args["disk_quota_mb"]))
            ch.nDiskQuota = int(round(mb * 1024 * 1024))
        if args.get("topic") is not None:
            ch.szTopic = self._encode_tt_field(getattr(ch, "szTopic", ""), str(args["topic"]))
        if args.get("max_users") is not None:
            ch.nMaxUsers = max(1, int(args["max_users"]))

        cmd = tt.doUpdateChannel(ch)
        if cmd <= 0:
            return {"error": "TeamTalk failed to enqueue doUpdateChannel."}
        res = self.cp.ttclient.wait_for_command_result(cmd, timeout=5.0)
        if res is None:
            return {"error": "Timed out waiting for channel update confirmation."}
        if hasattr(res, "command_id"):
            return {"error": f"TeamTalk error: {res.message}"}

        save_server = bool(args.get("save_server_config", True))
        config_saved = False
        if save_server:
            try:
                save_cmd = tt.doSaveConfig()
                if save_cmd > 0:
                    sres = self.cp.ttclient.wait_for_command_result(save_cmd, timeout=5.0)
                    config_saved = sres is not None and not hasattr(sres, "command_id")
            except Exception:
                config_saved = False

        updated_storage = self._get_channel_storage(cid)
        return {
            "status": "updated",
            "channel": updated_storage["channel_path"],
            "disk_quota_mb": updated_storage["quota_mb"],
            "free_mb": updated_storage["free_mb"],
            "topic": _decode_tt(getattr(ch, "szTopic", "")),
            "max_users": int(getattr(ch, "nMaxUsers", 0) or 0),
            "config_saved": config_saved,
        }

    def _tool_get_server_and_bot_config(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        tt = self.cp.ttclient.tt
        props = tt.getServerProperties()
        channels_storage = [
            self._get_channel_storage(c["id"]) for c in self._list_channels()
        ]
        cfg = self.cp.config
        return {
            "server_properties": {
                "server_name": _decode_tt(getattr(props, "szServerName", "")),
                "motd": _decode_tt(getattr(props, "szMOTDRaw", "") or getattr(props, "szMOTD", "")),
                "max_users": int(getattr(props, "nMaxUsers", 0) or 0),
                "auto_save": bool(getattr(props, "bAutoSave", False)),
                "user_timeout": int(getattr(props, "nUserTimeout", 0) or 0),
                "server_version": _decode_tt(getattr(props, "szServerVersion", "")),
            },
            "channels_storage": [
                {
                    "id": cs["channel_id"],
                    "path": cs["channel_path"],
                    "quota_mb": cs["quota_mb"],
                    "used_mb": cs["used_mb"],
                    "free_mb": cs["free_mb"],
                    "file_count": cs["file_count"],
                }
                for cs in channels_storage
            ],
            "bot_config": {
                "language": getattr(cfg.general, "language", "en"),
                "send_channel_messages": bool(getattr(cfg.general, "send_channel_messages", True)),
                "delete_uploaded_files_after": int(getattr(cfg.general, "delete_uploaded_files_after", 300)),
                "default_volume": int(getattr(cfg.player, "default_volume", 50)),
                "max_volume": int(getattr(cfg.player, "max_volume", 100)),
                "start_channel": getattr(cfg.teamtalk, "channel", "/"),
                "admins": list(getattr(cfg.teamtalk.users, "admins", [])),
            },
            "ai_settings": self._load_settings(),
        }

    def _tool_update_server_properties(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        tt = self.cp.ttclient.tt
        props = tt.getServerProperties()
        if args.get("server_name") is not None:
            props.szServerName = self._encode_tt_field(
                getattr(props, "szServerName", ""), str(args["server_name"])
            )
        if args.get("motd") is not None:
            val = str(args["motd"])
            if hasattr(props, "szMOTDRaw"):
                props.szMOTDRaw = self._encode_tt_field(getattr(props, "szMOTDRaw", ""), val)
            if hasattr(props, "szMOTD"):
                props.szMOTD = self._encode_tt_field(getattr(props, "szMOTD", ""), val)
        if args.get("max_users") is not None:
            props.nMaxUsers = max(1, int(args["max_users"]))
        if args.get("auto_save") is not None:
            props.bAutoSave = 1 if bool(args["auto_save"]) else 0
        if args.get("user_timeout") is not None:
            props.nUserTimeout = max(10, int(args["user_timeout"]))

        cmd = tt.doUpdateServer(props)
        if cmd <= 0:
            return {"error": "TeamTalk failed to enqueue doUpdateServer."}
        res = self.cp.ttclient.wait_for_command_result(cmd, timeout=5.0)
        if res is None:
            return {"error": "Timed out waiting for server properties update."}
        if hasattr(res, "command_id"):
            return {"error": f"TeamTalk error: {res.message}"}

        config_saved = False
        if bool(args.get("save_server_config", True)):
            try:
                save_cmd = tt.doSaveConfig()
                if save_cmd > 0:
                    sres = self.cp.ttclient.wait_for_command_result(save_cmd, timeout=5.0)
                    config_saved = sres is not None and not hasattr(sres, "command_id")
            except Exception:
                config_saved = False

        return {
            "status": "updated",
            "server_name": _decode_tt(getattr(props, "szServerName", "")),
            "max_users": int(getattr(props, "nMaxUsers", 0) or 0),
            "auto_save": bool(getattr(props, "bAutoSave", False)),
            "user_timeout": int(getattr(props, "nUserTimeout", 0) or 0),
            "config_saved": config_saved,
        }

    def _tool_update_bot_config(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        cfg = self.cp.config
        changed: Dict[str, Any] = {}
        if args.get("delete_uploaded_files_after") is not None:
            sec = max(0, int(args["delete_uploaded_files_after"]))
            cfg.general.delete_uploaded_files_after = sec
            changed["delete_uploaded_files_after"] = sec
        if args.get("send_channel_messages") is not None:
            flag = bool(args["send_channel_messages"])
            cfg.general.send_channel_messages = flag
            changed["send_channel_messages"] = flag
        if args.get("default_volume") is not None:
            dv = max(0, min(100, int(args["default_volume"])))
            cfg.player.default_volume = dv
            changed["default_volume"] = dv
        if args.get("max_volume") is not None:
            mv = max(1, min(100, int(args["max_volume"])))
            cfg.player.max_volume = mv
            changed["max_volume"] = mv
        if args.get("language") is not None:
            lang = str(args["language"]).strip()
            if not lang:
                return {"error": "language cannot be empty."}
            self.cp.translator.set_locale(lang)
            cfg.general.language = lang
            changed["language"] = lang
        if args.get("start_channel") is not None:
            sc = str(args["start_channel"]).strip()
            if sc:
                cfg.teamtalk.channel = int(sc) if sc.isdigit() else sc
                changed["start_channel"] = cfg.teamtalk.channel

        saved = False
        if bool(args.get("save", True)) and changed:
            self.cp.config_manager.save()
            saved = True
        return {"status": "updated" if changed else "unchanged", "changes": changed, "saved": saved}

    def _tool_list_ai_models(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        return self.cp.gemini_client.list_available_models(
            include_all=bool(args.get("include_all", False)),
            force_refresh=bool(args.get("force_refresh", False)),
        )

    def _tool_set_ai_model(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        from bot.modules.gemini import (
            DEFAULT_GEMINI_MODEL,
            DEFAULT_THINKING_LEVEL,
            VALID_THINKING_LEVELS,
            resolve_model_alias,
        )

        requested = str(args.get("model") or "").strip()
        if not requested:
            return {"error": "model is required."}

        catalog = self.cp.gemini_client.list_available_models(include_all=False, force_refresh=False)
        available = catalog.get("models") or []
        available_ids = {str(m.get("id", "")).lower(): str(m.get("id", "")) for m in available}

        resolved = resolve_model_alias(requested, available_models=available)
        validate = bool(args.get("validate", True))
        if validate and catalog.get("source") == "live_api" and available_ids:
            if resolved.lower() not in available_ids:
                suggestions = [
                    m["id"]
                    for m in available
                    if any(
                        tok in m["id"].lower()
                        for tok in ("helium", "hydrogen", "neon", "carbon", "3.5-flash")
                    )
                ][:8]
                return {
                    "error": f"Model '{requested}' (resolved to '{resolved}') is not available for this API key.",
                    "suggestions": suggestions,
                }
            resolved = available_ids[resolved.lower()]

        env = self.cp.gemini_client._load_env()
        previous_model = env.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
        previous_thinking = env.get("GEMINI_THINKING_LEVEL", "").strip().lower() or DEFAULT_THINKING_LEVEL

        updates: Dict[str, str] = {"GEMINI_MODEL": resolved}
        new_thinking = previous_thinking
        if args.get("thinking_level") is not None:
            lvl = str(args["thinking_level"]).strip().lower()
            if lvl not in VALID_THINKING_LEVELS:
                return {
                    "error": f"Invalid thinking_level '{lvl}'. Valid options: {', '.join(VALID_THINKING_LEVELS)}."
                }
            updates["GEMINI_THINKING_LEVEL"] = lvl
            new_thinking = lvl

        self.cp.gemini_client.set_env_values(updates)

        restart_bot = bool(args.get("restart_bot", False))
        if restart_bot:
            timer = Timer(1.5, self._perform_bot_restart)
            timer.daemon = True
            timer.start()

        return {
            "status": "updated_and_restarting" if restart_bot else "updated",
            "previous_model": previous_model,
            "new_model": resolved,
            "thinking_level": new_thinking,
            "env_reloaded_immediately": True,
            "restarting": restart_bot,
            "restart_delay_seconds": 1.5 if restart_bot else None,
        }

    def _perform_bot_restart(self) -> None:
        try:
            self.cp.bot.close()
        except Exception as exc:
            logging.warning("Error during graceful bot close before restart: %s", exc)
        args = sys.argv[:]
        if sys.platform == "win32":
            subprocess.Popen([sys.executable] + args)
            os._exit(0)
        os.execv(sys.executable, [sys.executable] + args)

    def _tool_restart_service(self, args: Dict[str, Any], secrets: List[str], **_: Any) -> Dict[str, Any]:
        target = str(args.get("target") or "bot").strip().lower()
        if target not in ("bot", "tt_server"):
            return {"error": "target must be 'bot' or 'tt_server'."}
        if target == "bot":
            timer = Timer(1.5, self._perform_bot_restart)
            timer.daemon = True
            timer.start()
            return {"status": "restarting", "target": "bot", "delay_seconds": 1.5}

        env = self.cp.gemini_client._load_env() if hasattr(self.cp, "gemini_client") else {}
        restart_cmd = (env.get("TT_SERVER_RESTART_CMD") or os.environ.get("TT_SERVER_RESTART_CMD") or "").strip()
        if not restart_cmd:
            return {
                "status": "unsupported_in_container",
                "message": (
                    "TT_SERVER_RESTART_CMD is not configured. Channel quota and TeamTalk server property "
                    "updates via update_channel_settings / update_server_properties apply live without restarting TeamTalk."
                ),
            }
        try:
            proc = subprocess.run(
                shlex.split(restart_cmd),
                capture_output=True,
                text=True,
                timeout=20,
            )
            return {
                "status": "executed" if proc.returncode == 0 else "failed",
                "target": "tt_server",
                "exit_code": proc.returncode,
                "stdout": _redact_text(proc.stdout or "", secrets)[:1500],
                "stderr": _redact_text(proc.stderr or "", secrets)[:1000],
            }
        except subprocess.TimeoutExpired:
            return {"error": "TT_SERVER_RESTART_CMD timed out after 20 seconds."}

    def _require_scheduler(self) -> Any:
        sched = getattr(self.cp, "task_scheduler", None)
        if sched is None:
            raise RuntimeError("TaskScheduler is not initialized.")
        return sched

    def _tool_schedule_task(
        self, args: Dict[str, Any], user: Optional[User], is_admin: bool = True, **_: Any
    ) -> Dict[str, Any]:
        sched = self._require_scheduler()
        try:
            task = sched.add_task(
                name=str(args.get("name") or ""),
                instruction=str(args.get("instruction") or ""),
                delay_seconds=args.get("delay_seconds"),
                interval_seconds=args.get("interval_seconds"),
                daily_time_utc=args.get("daily_time_utc"),
                run_at_iso=args.get("run_at_iso"),
                notify_scope=str(args.get("notify_scope") or "creator"),
                max_runs=int(args.get("max_runs") or 0),
                creator_user=user,
                creator_is_admin=is_admin,
            )
            return {"status": "scheduled", "task": task}
        except ValueError as exc:
            return {"error": str(exc)}

    def _tool_list_scheduled_tasks(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        sched = self._require_scheduler()
        include_disabled = bool(args.get("include_disabled", True))
        tasks = sched.list_tasks(include_disabled=include_disabled)
        return {"count": len(tasks), "tasks": tasks}

    def _tool_manage_scheduled_task(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        sched = self._require_scheduler()
        task_id = str(args.get("task_id") or "").strip()
        action = str(args.get("action") or "").strip().lower()
        try:
            if action == "cancel":
                return sched.cancel_task(task_id)
            if action == "enable":
                return sched.set_enabled(task_id, True)
            if action == "disable":
                return sched.set_enabled(task_id, False)
            if action == "run_now":
                return sched.run_now(task_id)
            return {"error": "action must be 'cancel', 'enable', 'disable', or 'run_now'."}
        except ValueError as exc:
            return {"error": str(exc)}

    @staticmethod
    def _parse_changelog_top_version(text: str) -> Tuple[str, str]:
        if not text:
            return "", ""
        m = re.search(r"^##\s+\[?([0-9]+\.[0-9]+\.[0-9]+[^\]]*)\]?", text, flags=re.MULTILINE)
        version = m.group(1).strip() if m else ""
        return version, text.strip()

    @staticmethod
    def _semver_tuple(ver: str) -> Tuple[int, ...]:
        nums = re.findall(r"\d+", ver or "")
        return tuple(int(n) for n in nums[:3]) if nums else (0,)

    def _get_local_git_sha(self) -> str:
        git_dir = os.path.join(app_vars.directory, ".git")
        if not os.path.isdir(git_dir):
            return ""
        try:
            proc = subprocess.run(
                ["git", "-C", app_vars.directory, "rev-parse", "--short", "HEAD"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if proc.returncode == 0:
                return (proc.stdout or "").strip()
        except Exception:
            pass
        return ""

    def _tool_get_changelog_and_updates(self, args: Dict[str, Any], **_: Any) -> Dict[str, Any]:
        check_remote = bool(args.get("check_remote", True))
        max_chars = max(300, min(5000, int(args.get("max_chars") or 2500)))

        changelog_path = os.path.join(app_vars.directory, "CHANGELOG.md")
        local_text = ""
        if os.path.isfile(changelog_path):
            with open(changelog_path, "r", encoding="utf-8", errors="replace") as f:
                local_text = f.read()

        local_cl_ver, _ = self._parse_changelog_top_version(local_text)
        local_sha = self._get_local_git_sha()
        env = self.cp.gemini_client._load_env() if hasattr(self.cp, "gemini_client") else {}
        repo = (env.get("RAYOBOT_UPDATE_REPO") or os.environ.get("RAYOBOT_UPDATE_REPO") or "rayo-alcantar/rayobotTT").strip()

        result: Dict[str, Any] = {
            "current_version": app_vars.app_version,
            "local_changelog_version": local_cl_ver or app_vars.app_version,
            "local_commit": local_sha,
            "repo": repo,
            "update_available": None,
            "changelog_excerpt": local_text[:max_chars],
        }

        if not check_remote:
            return result

        remote_cl_ver = ""
        remote_cl_text = ""
        remote_sha = ""
        remote_commit_msg = ""
        remote_commit_date = ""
        remote_errors: List[str] = []

        try:
            r_cl = requests.get(
                f"https://raw.githubusercontent.com/{repo}/master/CHANGELOG.md",
                timeout=6,
                headers={"User-Agent": f"{app_vars.app_name}/{app_vars.app_version}"},
            )
            if r_cl.status_code == 200:
                remote_cl_ver, remote_cl_text = self._parse_changelog_top_version(r_cl.text)
            elif r_cl.status_code != 404:
                remote_errors.append(f"changelog HTTP {r_cl.status_code}")
        except Exception as exc:
            remote_errors.append(f"changelog check failed: {type(exc).__name__}")

        try:
            r_api = requests.get(
                f"https://api.github.com/repos/{repo}/commits/master",
                timeout=6,
                headers={"User-Agent": f"{app_vars.app_name}/{app_vars.app_version}"},
            )
            if r_api.status_code == 200:
                cdata = r_api.json()
                remote_sha = str(cdata.get("sha") or "")[:7]
                commit_obj = cdata.get("commit") or {}
                remote_commit_msg = str(commit_obj.get("message") or "").splitlines()[0][:160]
                remote_commit_date = str(((commit_obj.get("author") or {}).get("date")) or "")
            else:
                remote_errors.append(f"commits HTTP {r_api.status_code}")
        except Exception as exc:
            remote_errors.append(f"commit check failed: {type(exc).__name__}")

        local_ver_t = self._semver_tuple(local_cl_ver or app_vars.app_version)
        remote_ver_t = self._semver_tuple(remote_cl_ver) if remote_cl_ver else ()

        update_available: Optional[bool] = None
        if remote_ver_t:
            if remote_ver_t > local_ver_t:
                update_available = True
            elif remote_ver_t < local_ver_t:
                update_available = False
            elif local_sha and remote_sha:
                update_available = remote_sha != local_sha
            else:
                update_available = False
        elif local_sha and remote_sha:
            update_available = remote_sha != local_sha

        result.update(
            {
                "update_available": update_available,
                "remote_changelog_version": remote_cl_ver,
                "remote_commit": remote_sha,
                "remote_commit_message": remote_commit_msg,
                "remote_commit_date": remote_commit_date,
                "update_instructions": f"git pull --ff-only && docker compose up -d --build (repo: https://github.com/{repo})",
            }
        )
        if remote_cl_text and update_available:
            result["remote_changelog_excerpt"] = remote_cl_text[:max_chars]
        if remote_errors:
            result["remote_errors"] = remote_errors
        return result

    def _tool_self_update_bot(self, args: Dict[str, Any], secrets: List[str], **_: Any) -> Dict[str, Any]:
        env = self.cp.gemini_client._load_env() if hasattr(self.cp, "gemini_client") else {}
        update_cmd = (env.get("RAYOBOT_SELF_UPDATE_CMD") or os.environ.get("RAYOBOT_SELF_UPDATE_CMD") or "").strip()
        if update_cmd:
            try:
                proc = subprocess.run(
                    shlex.split(update_cmd),
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                return {
                    "status": "executed" if proc.returncode == 0 else "failed",
                    "exit_code": proc.returncode,
                    "stdout": _redact_text(proc.stdout or "", secrets)[:1500],
                    "stderr": _redact_text(proc.stderr or "", secrets)[:1000],
                }
            except subprocess.TimeoutExpired:
                return {"error": "RAYOBOT_SELF_UPDATE_CMD timed out after 120 seconds."}

        git_dir = os.path.join(app_vars.directory, ".git")
        if os.path.isdir(git_dir):
            status_proc = subprocess.run(
                ["git", "-C", app_vars.directory, "status", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if (status_proc.stdout or "").strip():
                return {
                    "error": "Working tree has local uncommitted changes; refusing automatic git pull.",
                }
            pull_proc = subprocess.run(
                ["git", "-C", app_vars.directory, "pull", "--ff-only"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            out = _redact_text(pull_proc.stdout or "", secrets).strip()
            err = _redact_text(pull_proc.stderr or "", secrets).strip()
            if pull_proc.returncode != 0:
                return {"status": "failed", "exit_code": pull_proc.returncode, "stderr": err}
            already = "already up to date" in out.lower() or "already up-to-date" in out.lower()
            if not already:
                timer = Timer(1.5, self._perform_bot_restart)
                timer.daemon = True
                timer.start()
            return {
                "status": "up_to_date" if already else "updated_and_restarting",
                "output": out[:1000],
            }

        return {
            "status": "docker_manual_rebuild_required",
            "message": (
                "Running inside a Docker container without RAYOBOT_SELF_UPDATE_CMD configured. "
                "On the host VPS, run: git pull --ff-only && docker compose up -d --build"
            ),
        }
