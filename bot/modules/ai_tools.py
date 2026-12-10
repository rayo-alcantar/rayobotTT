from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from threading import Lock
import time
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING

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

_DEFAULT_SETTINGS = {
    "welcome_enabled": True,
    "welcome_broadcast": True,
    "welcome_direct": True,
}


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


def build_welcome_messages(
    nickname: str,
    is_admin: bool,
    gender: str,
    bot_name: str = "RayoBotTT",
    server_name: str = "the server",
    language: str = "en",
) -> Tuple[str, str]:
    """Return (broadcast_msg, direct_msg) tailored to role, gender, and language."""
    nick = nickname.strip() or "friend"
    bot_label = bot_name.strip() or "RayoBotTT"
    srv_label = server_name.strip() or "the server"
    lang = (language or "en").strip().lower()

    if lang.startswith("es"):
        if is_admin:
            if gender == "female":
                return (
                    f"¡Atención! Ya llegó la jefa {nick}. ¡Bienvenida a {srv_label}!",
                    f"¡Hola jefa {nick}! Qué gusto verla por acá. Soy {bot_label}, a la orden para música o administración del servidor.",
                )
            if gender == "neutral":
                return (
                    f"¡Atención! Ya llegó {nick} (admin). ¡Bienvenide a {srv_label}!",
                    f"¡Hola {nick}! Qué gusto tenerte por acá. Soy {bot_label}, a la orden para música o administración del servidor.",
                )
            return (
                f"¡Atención! Ya llegó el jefe {nick}. ¡Bienvenido a {srv_label}!",
                f"¡Hola jefe {nick}! Qué gusto verlo por acá. Soy {bot_label}, a la orden para música o administración del servidor.",
            )

        if gender == "female":
            return (
                f"¡Bienvenida a {srv_label}, {nick}! Cualquier canción o duda, aquí está {bot_label}.",
                f"¡Hola {nick}, bienvenida! Soy {bot_label}, solo escríbeme qué canción quieres escuchar o pregúntame lo que necesites.",
            )
        if gender == "neutral":
            return (
                f"¡Bienvenide a {srv_label}, {nick}! Cualquier canción o duda, aquí está {bot_label}.",
                f"¡Hola {nick}, bienvenide! Soy {bot_label}, solo escríbeme qué canción quieres escuchar o pregúntame lo que necesites.",
            )
        return (
            f"¡Bienvenido a {srv_label}, {nick}! Cualquier canción o duda, aquí está {bot_label}.",
            f"¡Hola {nick}, bienvenido! Soy {bot_label}, solo escríbeme qué canción quieres escuchar o pregúntame lo que necesites.",
        )

    if is_admin:
        if gender == "female":
            return (
                f"Heads up everyone, admin {nick} has arrived! Welcome to {srv_label}!",
                f"Hello boss {nick}! Welcome back. I am {bot_label}, ready for music or server administration.",
            )
        if gender == "neutral":
            return (
                f"Heads up everyone, admin {nick} has arrived! Welcome to {srv_label}!",
                f"Hello {nick}! Great to have you here. I am {bot_label}, ready for music or server administration.",
            )
        return (
            f"Heads up everyone, admin {nick} has arrived! Welcome to {srv_label}!",
            f"Hello boss {nick}! Welcome back. I am {bot_label}, ready for music or server administration.",
        )

    return (
        f"Welcome to {srv_label}, {nick}! Ask {bot_label} anytime for music or help.",
        f"Hello {nick}, welcome! I am {bot_label} — tell me what song you want to play or ask me anything.",
    )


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
            "description": "List all TeamTalk channels and currently connected users (nicknames, usernames, gender, channels, status messages, admin flag).",
            "parameters": {"type": "object", "properties": {}},
        },
    ]

    if is_admin:
        decls.extend(
            [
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
                    "description": "Admin only: Check or toggle automatic welcome greetings (broadcast and/or private greeting tailored by admin/user role and gender) when a user logs into the server.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "enabled": {"type": "boolean", "description": "Enable or disable automatic welcome greetings."},
                            "send_broadcast": {"type": "boolean", "description": "Whether to send a server-wide broadcast greeting."},
                            "send_direct": {"type": "boolean", "description": "Whether to send a private greeting to the entering user."},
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
                    "description": "Admin only: Inspect host uptime, CPU load, memory, disk usage, yt-dlp version, active Gemini model, welcome greeting state, and user count.",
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
    """Executes Gemini function calls and welcome events safely against the bot instance."""

    def __init__(self, command_processor: CommandProcessor) -> None:
        self.cp = command_processor
        self._settings_lock = Lock()
        self._settings_path = os.path.join(
            self.cp.config_manager.config_dir, "ai_settings.json"
        )

    def _load_settings(self) -> Dict[str, bool]:
        with self._settings_lock:
            settings = dict(_DEFAULT_SETTINGS)
            if os.path.isfile(self._settings_path):
                try:
                    with open(self._settings_path, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        for k in _DEFAULT_SETTINGS:
                            if k in loaded:
                                settings[k] = bool(loaded[k])
                except Exception as exc:
                    logging.warning("Failed to read ai_settings.json: %s", exc)
            return settings

    def _save_settings(self, settings: Dict[str, bool]) -> None:
        with self._settings_lock:
            tmp_path = self._settings_path + ".tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(settings, f, indent=2)
                f.write("\n")
            os.chmod(tmp_path, 0o600)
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
        """Greet a newly logged-in user if welcome greetings are enabled."""
        try:
            settings = self._load_settings()
            if not settings.get("welcome_enabled", True):
                return
            if not user or not user.nickname:
                return
            my_id = int(self.cp.ttclient.tt.getMyUserID())
            bot_uname = (self.cp.config.teamtalk.username or "").strip().lower()
            if user.id == my_id or (bot_uname and user.username.strip().lower() == bot_uname):
                return

            time.sleep(1.0)
            is_admin = bool(user.is_admin or user.type == UserType.Admin)
            gender = _detect_gender(user.gender)
            bot_name, server_name = self._get_bot_and_server_names()
            language = getattr(getattr(self.cp.config, "general", None), "language", "en")
            broadcast_msg, direct_msg = build_welcome_messages(
                user.nickname,
                is_admin=is_admin,
                gender=gender,
                bot_name=bot_name,
                server_name=server_name,
                language=language,
            )
            if settings.get("welcome_broadcast", True):
                self.cp.ttclient.send_message(broadcast_msg, type=3)
            if settings.get("welcome_direct", True):
                self.cp.ttclient.send_message(direct_msg, user=user.id, type=1)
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
                    "gender": _detect_gender(int(u.nStatusMode)),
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
        return {
            "bot_user_id": int(self.cp.ttclient.tt.getMyUserID()),
            "bot_channel_id": int(self.cp.ttclient.tt.getMyChannelID()),
            "welcome_greetings": self._load_settings(),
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
            "welcome_greetings": self._load_settings(),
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
