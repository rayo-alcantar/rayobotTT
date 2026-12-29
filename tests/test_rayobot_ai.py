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
from bot.modules.gemini import (
    GeminiClient,
    GeminiError,
    build_system_instruction,
    build_thinking_config,
    resolve_model_alias,
)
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

        # Even without RAYOBOT_YTDLP_POT_PROVIDER_URL, cookie-less mode must NOT fall back to "default"
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RAYOBOT_YTDLP_POT_PROVIDER_URL", None)
            os.environ.pop("TTMEDIABOT_YTDLP_POT_PROVIDER_URL", None)
            svc_no_pot = YtService(bot, SimpleNamespace(enabled=True, cookiefile_path=""))
            svc_no_pot.initialize()
            assert svc_no_pot._ydl_config["extractor_args"]["youtube"]["player_client"] == ["mweb", "web_embedded"]
            assert "youtubepot-bgutilhttp" not in svc_no_pot._ydl_config
            assert "cookiefile" not in svc_no_pot._ydl_config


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


def test_resolve_model_alias_and_thinking_config():
    available = [
        {"id": "gemini-4-hydrogen", "display_name": "Gemini 4 Hydrogen"},
        {"id": "gemini-4-helium", "display_name": "Gemini 4 Helium"},
        {"id": "gemini-helium", "display_name": "Gemini Helium"},
        {"id": "gemini-4-neon", "display_name": "Gemini 4 Neon"},
        {"id": "gemini-4-carbon", "display_name": "Gemini 4 Carbon"},
        {"id": "gemini-3.5-flash", "display_name": "Gemini 3.5 Flash"},
        {"id": "gemini-3.5-flash-lite", "display_name": "Gemini 3.5 Flash Lite"},
    ]

    assert resolve_model_alias("helium", available) == "gemini-4-helium"
    assert resolve_model_alias("helio", available) == "gemini-4-helium"
    assert resolve_model_alias("gemini-helium", available) == "gemini-helium"
    assert resolve_model_alias("4 helium", available) == "gemini-4-helium"
    assert resolve_model_alias("hidrógeno", available) == "gemini-4-hydrogen"
    assert resolve_model_alias("neón", available) == "gemini-4-neon"
    assert resolve_model_alias("carbón", available) == "gemini-4-carbon"
    assert resolve_model_alias("3.5", available) == "gemini-3.5-flash"
    assert resolve_model_alias("3.5 flash", available) == "gemini-3.5-flash"
    assert resolve_model_alias("3.5 flash lite", available) == "gemini-3.5-flash-lite"
    assert resolve_model_alias("Gemini 3.5 Flash Lite", available) == "gemini-3.5-flash-lite"
    assert resolve_model_alias("models/gemini-3.5-flash", available) == "gemini-3.5-flash"

    assert build_thinking_config("minimal") == {"thinkingLevel": "minimal"}
    assert build_thinking_config("low") == {"thinkingLevel": "low"}
    assert build_thinking_config("xhigh") == {"thinkingLevel": "xhigh"}
    assert build_thinking_config("off") is None
    assert build_thinking_config("none") is None


def test_list_ai_models_and_set_ai_model_admin_tools():
    user_decls = {d["name"]: d for d in get_tool_declarations(is_admin=False)}
    admin_decls = {d["name"]: d for d in get_tool_declarations(is_admin=True)}
    assert "list_ai_models" not in user_decls
    assert "set_ai_model" not in user_decls
    assert "list_ai_models" in admin_decls
    assert "set_ai_model" in admin_decls

    with tempfile.TemporaryDirectory() as tmp:
        env_path = os.path.join(tmp, ".env")
        with open(env_path, "w", encoding="utf-8") as f:
            f.write(
                "# keep this comment\n"
                "GEMINI_API_KEY=test-key-123456\n"
                "GEMINI_MODEL=gemini-4-hydrogen\n"
                "GEMINI_THINKING_LEVEL=low\n"
                "BOT_NAME=Tester\n"
            )

        client = GeminiClient(tmp)
        cp = SimpleNamespace(
            config_manager=SimpleNamespace(config_dir=tmp),
            config=SimpleNamespace(
                logger=SimpleNamespace(file_name="RayoBotTT.log"),
                teamtalk=SimpleNamespace(nickname="RayoBotTT", hostname="tt.example.com", username="bot"),
                general=SimpleNamespace(language="en"),
            ),
            gemini_client=client,
            ttclient=MagicMock(),
            bot=MagicMock(),
        )
        toolbox = AIToolbox(cp)
        user = SimpleNamespace(id=20, username="guest", nickname="Guest")
        admin = SimpleNamespace(id=1, username="boss", nickname="Boss")

        # Non-admin denied
        assert "Permission denied" in toolbox.execute("list_ai_models", {}, user=user, is_admin=False)["error"]
        assert "Permission denied" in toolbox.execute("set_ai_model", {"model": "helium"}, user=user, is_admin=False)["error"]

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "models": [
                {"name": "models/gemini-4-hydrogen", "displayName": "Gemini 4 Hydrogen", "supportedGenerationMethods": ["generateContent"], "thinking": True},
                {"name": "models/gemini-4-helium", "displayName": "Gemini 4 Helium", "supportedGenerationMethods": ["generateContent"], "thinking": True},
                {"name": "models/gemini-3.5-flash", "displayName": "Gemini 3.5 Flash", "supportedGenerationMethods": ["generateContent"], "thinking": True},
                {"name": "models/gemini-3.5-flash-lite", "displayName": "Gemini 3.5 Flash Lite", "supportedGenerationMethods": ["generateContent"], "thinking": True},
                {"name": "models/gemini-3.8-flash-tts", "displayName": "TTS", "supportedGenerationMethods": ["generateContent"], "thinking": False},
                {"name": "models/gemini-nano-banana-3", "displayName": "Image", "supportedGenerationMethods": ["generateContent"], "thinking": True},
            ]
        }

        with patch("bot.modules.gemini.requests.get", return_value=mock_resp):
            listed = toolbox.execute("list_ai_models", {"force_refresh": True}, user=admin, is_admin=True)
            assert listed["source"] == "live_api"
            ids = [m["id"] for m in listed["models"]]
            assert "gemini-4-helium" in ids
            assert "gemini-3.5-flash" in ids
            assert "gemini-3.5-flash-lite" in ids
            assert "gemini-3.8-flash-tts" not in ids
            assert "gemini-nano-banana-3" not in ids

            # Invalid model rejected with suggestions
            bad = toolbox.execute("set_ai_model", {"model": "nonexistent-xyz"}, user=admin, is_admin=True)
            assert "error" in bad
            assert "suggestions" in bad

            # Switch using alias without restart
            res = toolbox.execute(
                "set_ai_model",
                {"model": "helium", "thinking_level": "medium"},
                user=admin,
                is_admin=True,
            )
            assert res["status"] == "updated"
            assert res["previous_model"] == "gemini-4-hydrogen"
            assert res["new_model"] == "gemini-4-helium"
            assert res["thinking_level"] == "medium"
            assert res["restarting"] is False

            with open(env_path, "r", encoding="utf-8") as f:
                content = f.read()
            assert "# keep this comment" in content
            assert "GEMINI_API_KEY=test-key-123456" in content
            assert "GEMINI_MODEL=gemini-4-helium" in content
            assert "GEMINI_THINKING_LEVEL=medium" in content
            assert "BOT_NAME=Tester" in content

            # Switch using 3.5 alias with restart requested
            with patch("bot.modules.ai_tools.Timer") as mock_timer:
                res2 = toolbox.execute(
                    "set_ai_model",
                    {"model": "3.5 flash lite", "restart_bot": True},
                    user=admin,
                    is_admin=True,
                )
                assert res2["status"] == "updated_and_restarting"
                assert res2["new_model"] == "gemini-3.5-flash-lite"
                assert res2["restarting"] is True
                mock_timer.assert_called_once()

        # Verify thinkingConfig retry fallback when a model rejects it
        with patch.object(
            client,
            "_post_generate",
            side_effect=[
                GeminiError("Gemini error (400): thinkingLevel is not supported for this model"),
                {"candidates": [{"content": {"parts": [{"text": "fallback ok"}]}}]},
            ],
        ) as mock_post:
            answer, _ = client._run_agentic_loop(
                env=client._load_env(),
                system_instruction="sys",
                working_contents=[{"role": "user", "parts": [{"text": "hi"}]}],
                user=None,
                is_admin=False,
                toolbox=None,
            )
            assert answer == "fallback ok"
            assert mock_post.call_count == 2
            second_payload = mock_post.call_args_list[1][0][2]
            assert "thinkingConfig" not in (second_payload.get("generationConfig") or {})
