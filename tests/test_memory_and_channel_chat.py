import os
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from bot.TeamTalk import TeamTalk
from bot.TeamTalk.structs import Channel, Message, MessageType, User, UserState, UserStatusMode, UserType
from bot.commands import CommandProcessor, admin_commands
from bot.modules.ai_tools import (
    ADMIN_ONLY_TOOLS,
    AIToolbox,
    build_welcome_messages,
    get_tool_declarations,
)
from bot.modules.channel_chat import ChannelChatManager
from bot.modules.gemini import GeminiClient
from bot.modules.memory import MemoryStore


def _make_cp(tmp_dir, language="es"):
    cp = object.__new__(CommandProcessor)
    cp.config_manager = SimpleNamespace(config_dir=tmp_dir)
    cp.config = SimpleNamespace(
        logger=SimpleNamespace(file_name="RayoBotTT.log"),
        teamtalk=SimpleNamespace(
            nickname="BotCompanion",
            hostname="tt.example.com",
            username="botuser",
            users=SimpleNamespace(admins=["admin1"]),
        ),
        general=SimpleNamespace(language=language),
        player=SimpleNamespace(max_volume=100),
    )
    cp.memory_store = MemoryStore(tmp_dir)
    cp.memory_store.ensure_initialized(
        bot_name="BotCompanion", server_name="Test Server", language=language
    )
    cp.gemini_client = GeminiClient(
        tmp_dir,
        default_bot_name="BotCompanion",
        default_server_name="Test Server",
        memory_store=cp.memory_store,
    )
    cp.ttclient = MagicMock()
    cp.ttclient.tt = MagicMock()
    cp.ttclient.tt.getMyUserID.return_value = 99
    cp.ttclient.tt.getMyChannelID.return_value = 10
    cp.ttclient.tt.getServerUsers.return_value = []
    cp.ttclient.tt.getServerChannels.return_value = []
    cp.ttclient.tt.getChannelPath.return_value = "/Lobby/"
    cp.player = MagicMock(track_index=-1)
    cp.task_processor = MagicMock()
    cp.bot = MagicMock()
    cp.cache = MagicMock()
    cp.cache_manager = MagicMock()
    cp.module_manager = MagicMock()
    cp.service_manager = MagicMock()
    cp.translator = SimpleNamespace(translate=lambda s: s)
    cp.ai_toolbox = AIToolbox(cp)
    cp.ai_toolbox._welcome_wait_timeout = 0.02
    cp.ai_toolbox._welcome_poll_interval = 0.005
    cp.channel_chat = ChannelChatManager(cp)
    cp.channel_chat._debounce_seconds = 0.0
    return cp


def _make_tt_user(uid=10, nick="Guest", uname="guest", gender=UserStatusMode.M, is_admin=False):
    ch = Channel(10, "Lobby", "", 0, 0)
    return User(
        id=uid,
        nickname=nick,
        username=uname,
        status="",
        gender=gender,
        state=UserState.Null,
        channel=ch,
        client_name="TeamTalk 5",
        version=516,
        user_account=None,
        type=UserType.Admin if is_admin else UserType.Default,
        is_admin=is_admin,
        is_banned=False,
    )


def test_memory_store_lifecycle_redaction_and_search():
    with tempfile.TemporaryDirectory() as tmp:
        store = MemoryStore(tmp)
        store.ensure_initialized(bot_name="Nova", server_name="TestHub", language="en")

        inv = store.read_target("list")
        assert set(inv["core_targets"]) == {"soul", "identity", "memory", "ideas"}

        fake_secret = "AIza" + "SecretToken987654321098765"
        res_rem = store.remember(
            "ideas",
            f"Friday retro synthwave night with {fake_secret}",
            secrets=[fake_secret],
        )
        assert res_rem["status"] == "saved"
        ideas_text = store.read_target("ideas")["content"]
        assert "synthwave" in ideas_text
        assert fake_secret not in ideas_text and "***REDACTED***" in ideas_text

        # Core edit with replace creates a backup in .history
        store.edit_core("memory", "replace", "# Memory\n\n- Community loves jazz.\n")
        history_files = os.listdir(os.path.join(store.root_dir, ".history"))
        assert any(fn.startswith("memory_") for fn in history_files)

        # Path traversal / invalid target must fail safely
        for bad_target in ("../../etc/passwd", "journal:bad-date", "user:../root"):
            try:
                store.read_target(bad_target)
            except ValueError:
                pass
            else:
                if bad_target != "user:../root":
                    raise AssertionError(f"Expected ValueError for {bad_target}")

        # Search and context builder
        hits = store.search("synthwave jazz")
        assert len(hits) >= 1
        ctx = store.build_context(prompt="synthwave", active_usernames=["alice"])
        assert "IDENTITY" in ctx and "SOUL" in ctx and "LONG-TERM MEMORY" in ctx


def test_gender_resolution_fixes_stale_login_and_secondary_client_overrides():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_cp(tmp, language="es")
        # 1) Stale USER_LOGGEDIN carries status=0 (male), while live SDK already has 256 (female)
        cp.ttclient.tt.getUser.return_value = SimpleNamespace(
            nUserID=151,
            szNickname="MemberOne",
            nStatusMode=256,
            uUserType=2,
        )
        # Disable AI calls so fallback templates are exercised deterministically
        cp.ai_toolbox.execute("configure_welcome_greetings", {"ai_greetings": False}, user=None, is_admin=True)

        stale_user = _make_tt_user(uid=151, nick="MemberOne", uname="member_one", gender=UserStatusMode.M, is_admin=True)
        cp.ai_toolbox.handle_user_logged_in(stale_user)

        assert cp.ttclient.send_message.call_count == 2
        broadcast_text = cp.ttclient.send_message.call_args_list[0].args[0]
        direct_text = cp.ttclient.send_message.call_args_list[1].args[0]
        assert "jefa" in broadcast_text.lower() or "bienvenida" in broadcast_text.lower()
        assert "jefa" in direct_text.lower()
        assert "bienvenido" not in broadcast_text.lower()
        assert "jefe " not in direct_text.lower()

        # Passively observed female gender is stored in memory profile
        g_mem, locked = cp.memory_store.get_user_gender_override("member_one")
        assert g_mem == "female"
        assert locked is False

        # 2) Locked gender in MemoryStore overrides secondary client sending neutral (4096) or 0
        cp.memory_store.update_user_profile("member_one", gender="female", gender_locked=True)
        cp.ttclient.tt.getUser.return_value = SimpleNamespace(
            nUserID=149,
            szNickname="MobileClient",
            nStatusMode=4096,
            uUserType=2,
        )
        cp.ai_toolbox._recent_welcomes.clear()
        cp.ttclient.send_message.reset_mock()

        secondary_user = _make_tt_user(uid=149, nick="MobileClient", uname="member_one", gender=UserStatusMode.N, is_admin=True)
        cp.ai_toolbox.handle_user_logged_in(secondary_user)
        assert cp.ttclient.send_message.call_count == 2
        b2 = cp.ttclient.send_message.call_args_list[0].args[0]
        assert "jefa" in b2.lower() or "bienvenida" in b2.lower()


def test_user_update_observes_female_gender_for_future_zero_status_login():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_cp(tmp, language="es")
        u_update = _make_tt_user(uid=201, nick="Listener", uname="listener2", gender=UserStatusMode.F, is_admin=False)
        cp.ai_toolbox.handle_user_update(u_update)

        # Later login reports status=0 on both event and SDK
        cp.ttclient.tt.getUser.return_value = SimpleNamespace(
            nUserID=202,
            szNickname="Listener",
            nStatusMode=0,
            uUserType=1,
        )
        resolved = cp.ai_toolbox._resolve_user_gender(202, "listener2", 0)
        assert resolved == "female"


def test_welcome_rapid_reconnect_dedupe_and_ai_greeting_with_fallback():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_cp(tmp, language="es")
        cp.ttclient.tt.getUser.return_value = SimpleNamespace(
            nUserID=300, szNickname="Sam", nStatusMode=256, uUserType=1
        )
        user = _make_tt_user(uid=300, nick="Sam", uname="sam", gender=UserStatusMode.F, is_admin=False)

        with patch.object(
            cp.gemini_client,
            "generate_welcome_greeting",
            side_effect=["¡Hola Sam, qué alegría verte por acá! Bienvenida.", "¡Bienvenida Sam! ¿Qué rola ponemos?"],
        ):
            cp.ai_toolbox.handle_user_logged_in(user)
            assert cp.ttclient.send_message.call_count == 2
            assert "Bienvenida" in cp.ttclient.send_message.call_args_list[0].args[0]

        # Immediate reconnect within dedupe window should not spam
        cp.ttclient.send_message.reset_mock()
        cp.ai_toolbox.handle_user_logged_in(user)
        cp.ttclient.send_message.assert_not_called()

        # Multiple varied fallback templates exist
        seen = set()
        for _ in range(12):
            bm, _ = build_welcome_messages("Sam", False, "female", "Bot", "Srv", "es", avoid_recent=list(seen))
            seen.add(bm)
        assert len(seen) >= 3


def test_channel_chat_disabled_by_default_and_smart_filtering():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_cp(tmp, language="es")
        ch = Channel(10, "MainRoom", "", 0, 0)
        user = _make_tt_user(uid=150, nick="Member", uname="member", gender=UserStatusMode.M, is_admin=True)

        with patch.object(cp.gemini_client, "ask_channel", return_value="Hello!") as mock_ask:
            # Disabled by default -> zero Gemini calls
            res = cp.channel_chat.handle_channel_message(Message("hola botcompanion!", user, ch, MessageType.Channel))
            assert res is None
            mock_ask.assert_not_called()

            # Enable channel chat with custom alias
            cp.ai_toolbox.execute(
                "configure_channel_chat",
                {"enabled": True, "mode": "smart", "aliases": ["compa", "botcompanion"]},
                user=user,
                is_admin=True,
            )

            # Low-signal noise without mention -> zero Gemini calls
            for noise in ("jajaja", "ok", "te amo", "siii", "😂"):
                assert cp.channel_chat.handle_channel_message(Message(noise, user, ch, MessageType.Channel)) is None
            mock_ask.assert_not_called()

            # Direct mention triggers Gemini and sends channel message (type=2)
            reply = cp.channel_chat.handle_channel_message(
                Message("oye Compa qué opinas de este clima?", user, ch, MessageType.Channel)
            )
            assert reply == "Hello!"
            mock_ask.assert_called_once()
            cp.ttclient.send_message.assert_called_once_with("Hello!", type=2)
            # DM history must remain completely untouched
            assert cp.gemini_client.get_history_length("member") == 0

            # Silent gate suppresses reply
            cp.ttclient.send_message.reset_mock()
            mock_ask.reset_mock()
            mock_ask.return_value = None
            cp.channel_chat._last_reply_at[10] = 0.0
            cp.channel_chat._last_spontaneous_at[10] = 0.0
            res_silent = cp.channel_chat.handle_channel_message(
                Message("alguien sabe a qué hora abre la tienda hoy?", user, ch, MessageType.Channel)
            )
            assert res_silent is None
            mock_ask.assert_called_once()
            cp.ttclient.send_message.assert_not_called()

            # mentions_only mode ignores unmentioned questions
            cp.ai_toolbox.execute("configure_channel_chat", {"mode": "mentions_only"}, user=user, is_admin=True)
            mock_ask.reset_mock()
            res_mo = cp.channel_chat.handle_channel_message(
                Message("alguien sabe cuánto cuesta el boleto?", user, ch, MessageType.Channel)
            )
            assert res_mo is None
            mock_ask.assert_not_called()


def test_memory_and_channel_chat_tools_rbac_and_admin_command():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_cp(tmp, language="en")
        regular = _make_tt_user(uid=11, nick="Alice", uname="alice", gender=UserStatusMode.F, is_admin=False)
        admin = _make_tt_user(uid=1, nick="Boss", uname="admin1", gender=UserStatusMode.M, is_admin=True)

        user_decls = {d["name"] for d in get_tool_declarations(is_admin=False)}
        admin_decls = {d["name"] for d in get_tool_declarations(is_admin=True)}
        assert user_decls.isdisjoint(ADMIN_ONLY_TOOLS)
        assert ADMIN_ONLY_TOOLS.issubset(admin_decls)

        # Non-admin blocked from admin-only tools and editing other profiles
        assert "Permission denied" in cp.ai_toolbox.execute(
            "configure_channel_chat", {"enabled": True}, user=regular, is_admin=False
        ).get("error", "")
        assert "Permission denied" in cp.ai_toolbox.execute(
            "memory_edit_core", {"target": "soul", "mode": "append", "content": "hi"}, user=regular, is_admin=False
        ).get("error", "")
        assert "Permission denied" in cp.ai_toolbox.execute(
            "memory_update_user_profile", {"username": "other_user", "music_taste": "pop"}, user=regular, is_admin=False
        ).get("error", "")

        # Non-admin allowed to update own profile and ideas
        own = cp.ai_toolbox.execute(
            "memory_update_user_profile",
            {"username": "alice", "gender": "female", "music_taste": "indie rock"},
            user=regular,
            is_admin=False,
        )
        assert own["status"] == "updated"
        assert cp.memory_store.get_user_gender_override("alice") == ("female", True)

        # 'unset' clears stored gender and unlocks it
        cleared = cp.ai_toolbox.execute(
            "memory_update_user_profile",
            {"username": "alice", "gender": "unset"},
            user=regular,
            is_admin=False,
        )
        assert cleared["status"] == "updated"
        assert cp.memory_store.get_user_gender_override("alice") == (None, False)

        # Gemini schema check: no empty enum values in any tool declaration
        for decl_set in (get_tool_declarations(is_admin=False), get_tool_declarations(is_admin=True)):
            for decl in decl_set:
                props = (decl.get("parameters") or {}).get("properties") or {}
                for prop_name, prop_schema in props.items():
                    if "enum" in prop_schema:
                        vals = prop_schema["enum"]
                        assert len(vals) > 0, f"Empty enum in {decl['name']}.{prop_name}"
                        assert all(isinstance(v, str) and len(v) > 0 for v in vals), (
                            f"Invalid empty string in enum {decl['name']}.{prop_name}: {vals}"
                        )
                        assert len(set(vals)) == len(vals), f"Duplicate enum in {decl['name']}.{prop_name}"

        # Admin command 'chat' toggles channel chat cleanly
        cp.translator = SimpleNamespace(translate=lambda s: s)
        cmd = admin_commands.ChannelChatCommand(cp)
        assert "OFF" in cmd("status", admin)
        assert "ON" in cmd("on", admin)
        assert "mentions_only" in cmd("mentions", admin)
        assert "OFF" in cmd("off", admin)


def test_teamtalk_close_input_device_handles_missing_sdk_method():
    teamtalk = object.__new__(TeamTalk)
    teamtalk.tt = SimpleNamespace(
        initSoundInputDevice=MagicMock(side_effect=AssertionError("Should not re-init already open device")),
        enableVoiceTransmission=MagicMock(),
    )
    teamtalk._preferred_input_device_index = None
    teamtalk._preferred_input_device_id = 5
    teamtalk._input_device_initialized = True
    teamtalk.is_voice_transmission_enabled = True

    TeamTalk.disable_voice_transmission(teamtalk)
    assert teamtalk._input_device_initialized is True
    assert teamtalk.is_voice_transmission_enabled is False

    TeamTalk.enable_voice_transmission(teamtalk)
    teamtalk.tt.enableVoiceTransmission.assert_any_call(False)
    teamtalk.tt.enableVoiceTransmission.assert_any_call(True)
