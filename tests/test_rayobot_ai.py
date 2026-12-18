import logging
import os
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from bot.TeamTalk.structs import UserType
from bot.commands import CommandProcessor, admin_commands, user_commands
from bot.modules.ai_tools import (
    ADMIN_ONLY_TOOLS,
    AIToolbox,
    build_welcome_messages,
    get_tool_declarations,
)
from bot.modules.gemini import GeminiClient, build_system_instruction
from bot.services.yt import YtService, resolve_youtube_cookiefile


def test_resolve_command_keeps_classic_and_routes_natural_language():
    cp = object.__new__(CommandProcessor)
    cp.commands_dict = {
        "h": user_commands.HelpCommand,
        "a": user_commands.AboutCommand,
        "p": user_commands.PlayPauseCommand,
        "s": user_commands.StopCommand,
        "g": user_commands.GeminiCommand,
    }
    cp.admin_commands_dict = {"q": admin_commands.QuitCommand}
    user = SimpleNamespace(is_admin=False, type=UserType.Default, username="alice", nickname="Alice", id=2)
    admin = SimpleNamespace(is_admin=True, type=UserType.Admin, username="boss", nickname="Boss", id=1)

    assert cp.resolve_command("p never gonna give you up", user) == (
        "p",
        user_commands.PlayPauseCommand,
        "never gonna give you up",
    )
    assert cp.resolve_command("a", user) == ("a", user_commands.AboutCommand, "")
    assert cp.resolve_command("a ver ponme una cancion", user) == (
        "g",
        user_commands.GeminiCommand,
        "a ver ponme una cancion",
    )
    assert cp.resolve_command("who is online right now?", user) == (
        "g",
        user_commands.GeminiCommand,
        "who is online right now?",
    )
    assert cp.resolve_command("g hello", user) == ("g", user_commands.GeminiCommand, "hello")
    assert cp.resolve_command("bórrala y bájala en mp3", user) == (
        "g",
        user_commands.GeminiCommand,
        "bórrala y bájala en mp3",
    )
    assert cp.resolve_command("súbele el volumen", user) == (
        "g",
        user_commands.GeminiCommand,
        "súbele el volumen",
    )
    assert cp.resolve_command("pónmela otra vez", user) == (
        "g",
        user_commands.GeminiCommand,
        "pónmela otra vez",
    )
    assert cp.resolve_command("q traes de nuevo", admin) == (
        "g",
        user_commands.GeminiCommand,
        "q traes de nuevo",
    )
    assert cp.resolve_command("s claro que si", user) == (
        "g",
        user_commands.GeminiCommand,
        "s claro que si",
    )
    assert cp.resolve_command("q", admin) == ("q", admin_commands.QuitCommand, "")
    assert cp.resolve_command("s", user) == ("s", user_commands.StopCommand, "")


def test_ai_tools_rbac_and_admin_enforcement():
    user_decls = {d["name"]: d for d in get_tool_declarations(is_admin=False)}
    admin_decls = {d["name"]: d for d in get_tool_declarations(is_admin=True)}

    assert user_decls.keys().isdisjoint(ADMIN_ONLY_TOOLS)
    assert ADMIN_ONLY_TOOLS.issubset(admin_decls.keys())
    assert "broadcast" in admin_decls["send_message_to_server"]["parameters"]["properties"]["scope"]["enum"]

    with tempfile.TemporaryDirectory() as tmp:
        cp = SimpleNamespace(
            config_manager=SimpleNamespace(config_dir=tmp),
            config=SimpleNamespace(
                logger=SimpleNamespace(file_name="RayoBotTT.log"),
                teamtalk=SimpleNamespace(nickname="RayoBotTT", hostname="tt.example.com", username="bot"),
                general=SimpleNamespace(language="en"),
            ),
            gemini_client=GeminiClient(tmp),
            ttclient=MagicMock(),
        )
        toolbox = AIToolbox(cp)
        user = SimpleNamespace(id=10, username="guest", nickname="Guest")

        for tool_name in ("run_python", "configure_welcome_greetings", "move_user", "get_bot_logs"):
            res = toolbox.execute(tool_name, {}, user=user, is_admin=False)
            assert "Permission denied" in res.get("error", "")


def test_run_python_sandbox_strips_env_and_redacts_secrets():
    with tempfile.TemporaryDirectory() as tmp:
        cp = SimpleNamespace(
            config_manager=SimpleNamespace(config_dir=tmp),
            config=SimpleNamespace(
                logger=SimpleNamespace(file_name="RayoBotTT.log"),
                teamtalk=SimpleNamespace(nickname="RayoBotTT", hostname="tt.example.com", username="bot"),
                general=SimpleNamespace(language="en"),
            ),
            gemini_client=GeminiClient(tmp),
            ttclient=MagicMock(),
        )
        toolbox = AIToolbox(cp)
        admin = SimpleNamespace(id=1, username="admin", nickname="Admin")

        fake_secret = "AIza" + "DummySecretToken1234567890"
        with patch.dict(os.environ, {"GEMINI_API_KEY": fake_secret}):
            res = toolbox.execute(
                "run_python",
                {"code": f"import os; print(2**10, 'GEMINI_API_KEY' in os.environ, '{fake_secret}')"},
                user=admin,
                is_admin=True,
                redact_secrets=[fake_secret],
            )
        assert res["exit_code"] == 0
        assert "1024 False ***REDACTED***" in res["stdout"]
        assert fake_secret not in res["stdout"]


def test_build_welcome_messages_roles_genders_and_languages():
    for lang, expected_admin_m, expected_admin_f, expected_user_f in [
        ("es", "jefe", "jefa", "Bienvenida"),
        ("en", "boss", "boss", "Welcome"),
    ]:
        bm, dm = build_welcome_messages("Alex", True, "male", "RayoBotTT", "TestSrv", lang)
        assert expected_admin_m in dm and "TestSrv" in bm
        bm_f, dm_f = build_welcome_messages("Sam", True, "female", "RayoBotTT", "TestSrv", lang)
        assert expected_admin_f in dm_f and "TestSrv" in bm_f
        bm_n, dm_n = build_welcome_messages("Pat", True, "neutral", "RayoBotTT", "TestSrv", lang)
        assert "RayoBotTT" in dm_n and "TestSrv" in bm_n
        bm_uf, dm_uf = build_welcome_messages("Mia", False, "female", "RayoBotTT", "TestSrv", lang)
        assert expected_user_f in bm_uf and "RayoBotTT" in dm_uf


def test_configure_welcome_greetings_persists_in_ai_settings():
    with tempfile.TemporaryDirectory() as tmp:
        cp = SimpleNamespace(
            config_manager=SimpleNamespace(config_dir=tmp),
            config=SimpleNamespace(
                logger=SimpleNamespace(file_name="RayoBotTT.log"),
                teamtalk=SimpleNamespace(nickname="RayoBotTT", hostname="tt.example.com", username="bot"),
                general=SimpleNamespace(language="en"),
            ),
            gemini_client=GeminiClient(tmp),
            ttclient=MagicMock(),
        )
        toolbox = AIToolbox(cp)
        admin = SimpleNamespace(id=1, username="admin", nickname="Admin")

        res_off = toolbox.execute(
            "configure_welcome_greetings",
            {"enabled": False, "send_broadcast": False},
            user=admin,
            is_admin=True,
        )
        assert res_off["welcome_enabled"] is False
        assert res_off["welcome_broadcast"] is False
        assert os.path.isfile(os.path.join(tmp, "ai_settings.json"))

        reloaded = AIToolbox(cp).execute("configure_welcome_greetings", {}, user=admin, is_admin=True)
        assert reloaded["welcome_enabled"] is False
        assert reloaded["welcome_broadcast"] is False


def test_yt_service_uses_mweb_with_pot_provider_and_no_cookies():
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as empty_dir:
        cookie_file = os.path.join(tmp, "cookies.txt")
        with open(cookie_file, "w", encoding="utf-8") as f:
            f.write("# Netscape HTTP Cookie File\n")

        bot = MagicMock()
        bot.config_manager = SimpleNamespace(config_dir=empty_dir)
        with patch.dict(os.environ, {"RAYOBOT_YTDLP_POT_PROVIDER_URL": "http://127.0.0.1:4416/"}):
            svc_nocookie = YtService(bot, SimpleNamespace(enabled=True, cookiefile_path=""))
            svc_nocookie.initialize()
            assert svc_nocookie._ydl_config["extractor_args"]["youtube"]["player_client"] == ["mweb", "web_embedded"]
            assert svc_nocookie._ydl_config["extractor_args"]["youtubepot-bgutilhttp"]["base_url"] == ["http://127.0.0.1:4416"]
            assert "cookiefile" not in svc_nocookie._ydl_config

            svc_cookie = YtService(bot, SimpleNamespace(enabled=True, cookiefile_path=cookie_file))
            svc_cookie.initialize()
            assert svc_cookie._ydl_config["extractor_args"]["youtube"]["player_client"] == ["default"]
            assert svc_cookie._ydl_config["cookiefile"] == cookie_file


def test_yt_cookie_resolution_autodetect_relative_optout_and_warnings(caplog):
    with tempfile.TemporaryDirectory() as tmp:
        bot = MagicMock()
        bot.config_manager = SimpleNamespace(config_dir=tmp)

        cookie_txt = os.path.join(tmp, "cookie.txt")
        with open(cookie_txt, "w", encoding="utf-8") as f:
            f.write("# Netscape HTTP Cookie File\n")

        with patch.dict(os.environ, {"RAYOBOT_YTDLP_POT_PROVIDER_URL": "http://127.0.0.1:4416/"}):
            # Auto-detects cookie.txt when cookiefile_path is empty
            svc_auto_cookie = YtService(bot, SimpleNamespace(enabled=True, cookiefile_path=""))
            svc_auto_cookie.initialize()
            assert svc_auto_cookie._ydl_config["cookiefile"] == cookie_txt
            assert svc_auto_cookie._ydl_config["extractor_args"]["youtube"]["player_client"] == ["default"]

            # cookies.txt takes priority over cookie.txt
            cookies_txt = os.path.join(tmp, "cookies.txt")
            with open(cookies_txt, "w", encoding="utf-8") as f:
                f.write("# Netscape HTTP Cookie File\n")
            assert resolve_youtube_cookiefile("", config_dir=tmp) == cookies_txt

            # Relative cookiefile_path resolves against config_dir
            svc_rel = YtService(bot, SimpleNamespace(enabled=True, cookiefile_path="cookie.txt"))
            svc_rel.initialize()
            assert svc_rel._ydl_config["cookiefile"] == cookie_txt
            assert svc_rel._ydl_config["extractor_args"]["youtube"]["player_client"] == ["default"]

            # Explicit "none" opts out of auto-detection and keeps cookie-less PO-token mode
            svc_optout = YtService(bot, SimpleNamespace(enabled=True, cookiefile_path="none"))
            svc_optout.initialize()
            assert "cookiefile" not in svc_optout._ydl_config
            assert svc_optout._ydl_config["extractor_args"]["youtube"]["player_client"] == ["mweb", "web_embedded"]

            # Missing or empty configured cookie file logs warning and falls back cleanly
            empty_cookie = os.path.join(tmp, "empty.txt")
            with open(empty_cookie, "w", encoding="utf-8"):
                pass

            with caplog.at_level(logging.WARNING):
                assert resolve_youtube_cookiefile("missing.txt", config_dir=tmp) is None
                assert resolve_youtube_cookiefile(empty_cookie, config_dir=tmp) is None
            assert "was not found" in caplog.text
            assert "is empty" in caplog.text


def test_dockerignore_excludes_runtime_data_and_secrets_while_keeping_templates():
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    dockerignore_path = os.path.join(repo_root, ".dockerignore")
    with open(dockerignore_path, "r", encoding="utf-8") as f:
        lines = [ln.strip() for ln in f.read().splitlines() if ln.strip()]

    for required in ("data/", "memory/", ".env", "config.json", "cookies.txt", "cookie.txt", "!.env.example", "!config_default.json"):
        assert required in lines


def test_gemini_client_env_instruction_and_redaction():
    with tempfile.TemporaryDirectory() as tmp:
        env_path = os.path.join(tmp, ".env")
        fake_key = "AIza" + "FakeKey12345678901234567890"
        with open(env_path, "w", encoding="utf-8") as f:
            f.write(f"GEMINI_API_KEY={fake_key}\nBOT_NAME=Nova\nBOT_SERVER_NAME=MyServer\n")

        client = GeminiClient(tmp)
        env = client._load_env()
        assert env["BOT_NAME"] == "Nova"
        assert env["BOT_SERVER_NAME"] == "MyServer"

        instr = build_system_instruction("Nova", "MyServer", "Be brief.")
        assert "Nova" in instr and "MyServer" in instr and "Be brief." in instr

        redacted = client._redact(f"leaked {fake_key} here", fake_key)
        assert "AIza" not in redacted and "***REDACTED***" in redacted
