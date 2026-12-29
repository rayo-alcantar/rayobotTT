import os
import tempfile
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from bot.TeamTalk.structs import Channel, File, UserRight, UserStatusMode, UserType
from bot.commands import CommandProcessor, admin_commands, user_commands
from bot.modules.ai_tools import ADMIN_ONLY_TOOLS, AIToolbox, get_tool_declarations
from bot.modules.gemini import GeminiClient
from bot.modules.media_downloader import (
    InsufficientSpaceError,
    build_ytdlp_download_options,
    download_audio_ytdlp,
)
from bot.modules.memory import MemoryStore
from bot.modules.task_scheduler import TaskScheduler
from bot.player.enums import State, TrackType


def _make_full_cp(tmp_dir):
    cp = object.__new__(CommandProcessor)
    cp.config_manager = SimpleNamespace(config_dir=tmp_dir, save=MagicMock())
    cp.config = SimpleNamespace(
        logger=SimpleNamespace(file_name="RayoBotTT.log"),
        teamtalk=SimpleNamespace(
            nickname="BotHost",
            hostname="tt.example.com",
            username="bothost",
            channel="/",
            users=SimpleNamespace(admins=["admin1"]),
        ),
        general=SimpleNamespace(
            language="en",
            send_channel_messages=False,
            delete_uploaded_files_after=300,
        ),
        player=SimpleNamespace(default_volume=50, max_volume=100),
        services=SimpleNamespace(yt=SimpleNamespace(cookiefile_path="")),
    )
    cp.bot = MagicMock()
    cp.cache = MagicMock()
    cp.cache_manager = MagicMock()
    cp.module_manager = MagicMock()
    cp.service_manager = MagicMock()
    cp.translator = SimpleNamespace(translate=lambda s: s, set_locale=MagicMock())
    cp.memory_store = MemoryStore(tmp_dir)
    cp.memory_store.ensure_initialized(bot_name="BotHost", server_name="Test Server", language="en")
    cp.gemini_client = GeminiClient(
        tmp_dir,
        default_bot_name="BotHost",
        default_server_name="Test Server",
        memory_store=cp.memory_store,
    )
    cp.ttclient = MagicMock()
    cp.ttclient.tt = MagicMock()
    cp.ttclient.tt.getMyUserID.return_value = 99
    cp.ttclient.tt.getMyChannelID.return_value = 1
    cp.ttclient.tt.getChannelPath.side_effect = lambda cid: "/" if cid == 1 else f"/Ch{cid}/"
    cp.ttclient.tt.getServerChannels.return_value = [
        SimpleNamespace(
            nChannelID=1,
            nParentID=0,
            szName="Root",
            szTopic="",
            bPassword=False,
            nMaxUsers=100,
            nDiskQuota=100 * 1024 * 1024,
        ),
        SimpleNamespace(
            nChannelID=7,
            nParentID=1,
            szName="Music",
            szTopic="Tunes",
            bPassword=False,
            nMaxUsers=20,
            nDiskQuota=50 * 1024 * 1024,
        ),
    ]
    cp.ttclient.tt.getServerUsers.return_value = [
        SimpleNamespace(
            nUserID=10,
            szUsername="admin1",
            szNickname="AdminOne",
            nChannelID=1,
            nStatusMode=0,
            uUserType=2,
            szStatusMsg="",
        )
    ]
    cp.ttclient.user = SimpleNamespace(
        user_account=SimpleNamespace(type=UserType.Admin, rights=UserRight.Null)
    )
    cp.ttclient.channel = SimpleNamespace(id=1)
    cp.player = MagicMock(state=State.Stopped, track=None, track_index=-1)
    cp.task_processor = MagicMock()
    cp._executor = MagicMock()
    cp._executor.submit.side_effect = lambda fn, *a, **kw: fn(*a, **kw)
    cp.ai_toolbox = AIToolbox(cp)
    cp.task_scheduler = TaskScheduler(cp, poll_interval=0.1)
    return cp


def test_media_downloader_options_live_rejection_and_space_guards():
    with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as cfg_dir:
        with patch.dict(os.environ, {"RAYOBOT_YTDLP_POT_PROVIDER_URL": "http://127.0.0.1:4416/"}):
            opts = build_ytdlp_download_options(tmp, audio_format="m4a", config_dir=cfg_dir)
            assert opts["extractor_args"]["youtube"]["player_client"] == ["mweb", "web_embedded"]
            assert opts["extractor_args"]["youtubepot-bgutilhttp"]["base_url"] == ["http://127.0.0.1:4416"]

            cookie_file = os.path.join(cfg_dir, "cookie.txt")
            with open(cookie_file, "w", encoding="utf-8") as f:
                f.write("# Netscape HTTP Cookie File\n")
            opts_auto = build_ytdlp_download_options(tmp, audio_format="m4a", config_dir=cfg_dir)
            assert opts_auto["cookiefile"] == cookie_file
            assert opts_auto["extractor_args"]["youtube"]["player_client"] == ["default"]

            opts_rel = build_ytdlp_download_options(
                tmp, cookiefile_path="cookie.txt", audio_format="m4a", config_dir=cfg_dir
            )
            assert opts_rel["cookiefile"] == cookie_file

        # Without PO-token env var and without cookies, downloader still uses cookie-less clients
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RAYOBOT_YTDLP_POT_PROVIDER_URL", None)
            os.environ.pop("TTMEDIABOT_YTDLP_POT_PROVIDER_URL", None)
            opts_no_pot = build_ytdlp_download_options(
                tmp, cookiefile_path="none", audio_format="m4a", config_dir=cfg_dir
            )
            assert opts_no_pot["extractor_args"]["youtube"]["player_client"] == ["mweb", "web_embedded"]
            assert "youtubepot-bgutilhttp" not in opts_no_pot["extractor_args"]

        class _LiveYdl:
            def __init__(self, o):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, target, download=False):
                assert target == "ytsearch1:live radio"
                return {"entries": [{"title": "Live Stream", "is_live": True}]}

        with patch("bot.modules.media_downloader.YoutubeDL", _LiveYdl):
            try:
                download_audio_ytdlp("live radio", tmp)
            except ValueError as exc:
                assert "Live streams" in str(exc)
            else:
                raise AssertionError("Expected ValueError for live stream")

        # Pre-download size rejection
        class _TooBigProbeYdl:
            def __init__(self, o):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, target, download=False):
                assert download is False
                return {
                    "title": "Long Mix",
                    "webpage_url": "https://youtube.com/watch?v=abc",
                    "filesize_approx": 15 * 1024 * 1024,
                }

        with patch("bot.modules.media_downloader.YoutubeDL", _TooBigProbeYdl):
            try:
                download_audio_ytdlp("https://youtube.com/watch?v=abc", tmp, max_filesize_bytes=5 * 1024 * 1024)
            except InsufficientSpaceError as exc:
                assert exc.required_bytes == 15 * 1024 * 1024
                assert exc.available_bytes == 5 * 1024 * 1024
            else:
                raise AssertionError("Expected InsufficientSpaceError on pre-download probe")

        # Post-download size rejection removes file from disk
        class _PostSizeYdl:
            def __init__(self, o):
                self.o = o

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def extract_info(self, target, download=False):
                if not download:
                    return {"title": "Big Song", "webpage_url": "https://youtube.com/watch?v=xyz"}
                out_path = os.path.join(tmp, "Big Song.m4a")
                with open(out_path, "wb") as f:
                    f.write(b"x" * 2048)
                return {"title": "Big Song", "requested_downloads": [{"filepath": out_path}]}

        with patch("bot.modules.media_downloader.YoutubeDL", _PostSizeYdl):
            try:
                download_audio_ytdlp("Big Song", tmp, max_filesize_bytes=1024)
            except InsufficientSpaceError:
                assert os.listdir(tmp) == []
            else:
                raise AssertionError("Expected InsufficientSpaceError after download")


def test_download_and_upload_track_space_checks_current_and_requested():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_full_cp(tmp)
        admin = SimpleNamespace(id=10, username="admin1", nickname="AdminOne")
        regular = SimpleNamespace(id=11, username="guest", nickname="Guest")

        # 1) Zero quota rejects BEFORE calling download_audio_ytdlp
        cp.ttclient.tt.getChannel.return_value = SimpleNamespace(
            nChannelID=1, szName="Root", nDiskQuota=0
        )
        cp.ttclient.tt.getChannelFiles.return_value = []
        with patch("bot.modules.ai_tools.download_audio_ytdlp") as mock_dl:
            res_zero = cp.ai_toolbox.execute(
                "download_and_upload_track", {"query_or_url": "test song"}, user=regular, is_admin=False
            )
            assert "Insufficient storage space" in res_zero.get("error", "")
            mock_dl.assert_not_called()

        # 2) Non-admin cannot target a different channel
        res_other_ch = cp.ai_toolbox.execute(
            "download_and_upload_track",
            {"query_or_url": "test song", "target_channel": "7"},
            user=regular,
            is_admin=False,
        )
        assert "Permission denied" in res_other_ch.get("error", "")

        # 3) Sufficient space + currently playing track (no query) uploads & keeps when auto_delete_after=0
        cp.ttclient.tt.getChannel.return_value = SimpleNamespace(
            nChannelID=1, szName="Root", nDiskQuota=20 * 1024 * 1024
        )
        cp.ttclient.tt.getChannelFiles.return_value = [
            SimpleNamespace(nFileID=5, szFileName="old.m4a", nFileSize=2 * 1024 * 1024, szUsername="bot", szUploadTime="")
        ]
        cp.player.state = State.Playing
        cp.player.track = SimpleNamespace(
            type=TrackType.Default,
            url="https://stream.example/audio",
            _source_url="https://youtube.com/watch?v=nowplaying",
            extra_info={"webpage_url": "https://youtube.com/watch?v=nowplaying"},
        )
        cp.ttclient.send_file.return_value = 77
        cp.ttclient.wait_for_upload_result.return_value = (
            File(42, "Current Hit.m4a", Channel(1, "Root", "", 0, 0), 3 * 1024 * 1024, "bothost"),
            None,
        )

        def _fake_dl(query_or_url, output_dir, **kwargs):
            assert query_or_url == "https://youtube.com/watch?v=nowplaying"
            assert kwargs["max_filesize_bytes"] == 18 * 1024 * 1024
            fp = os.path.join(output_dir, "Current Hit.m4a")
            with open(fp, "wb") as f:
                f.write(b"audio" * 100)
            return {
                "file_path": fp,
                "file_name": "Current Hit.m4a",
                "title": "Current Hit",
                "size_bytes": 3 * 1024 * 1024,
                "ext": "m4a",
                "url": query_or_url,
            }

        with patch("bot.modules.ai_tools.download_audio_ytdlp", side_effect=_fake_dl), patch(
            "bot.modules.ai_tools.Timer"
        ) as mock_timer:
            res_ok = cp.ai_toolbox.execute(
                "download_and_upload_track", {"auto_delete_after": 0}, user=admin, is_admin=True
            )
            assert res_ok["status"] == "uploaded"
            assert res_ok["file_id"] == 42
            assert res_ok["remaining_free_mb"] == 15.0
            mock_timer.assert_not_called()


def test_file_management_channel_quota_config_and_restart_tools():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_full_cp(tmp)
        admin = SimpleNamespace(id=10, username="admin1", nickname="AdminOne")
        regular = SimpleNamespace(id=11, username="guest", nickname="Guest")

        # RBAC check for all new admin tools
        user_decls = {d["name"] for d in get_tool_declarations(is_admin=False)}
        admin_decls = {d["name"] for d in get_tool_declarations(is_admin=True)}
        assert user_decls.isdisjoint(ADMIN_ONLY_TOOLS)
        assert ADMIN_ONLY_TOOLS.issubset(admin_decls)

        for admin_tool in (
            "delete_channel_file",
            "update_channel_settings",
            "get_server_and_bot_config",
            "update_server_properties",
            "update_bot_config",
            "restart_service",
            "schedule_task",
            "list_scheduled_tasks",
            "manage_scheduled_task",
        ):
            res_denied = cp.ai_toolbox.execute(admin_tool, {}, user=regular, is_admin=False)
            assert "Permission denied" in res_denied.get("error", "")

        # Update channel disk quota live
        ch_obj = SimpleNamespace(
            nChannelID=1,
            szName="Root",
            szTopic=b"" if os.supports_bytes_environ else "",
            nMaxUsers=100,
            nDiskQuota=0,
        )
        cp.ttclient.tt.getChannel.return_value = ch_obj
        cp.ttclient.tt.getChannelFiles.return_value = [
            SimpleNamespace(nFileID=9, szFileName="song_a.m4a", nFileSize=1024 * 1024, szUsername="admin1", szUploadTime="2026-12-10 10:00:00"),
            SimpleNamespace(nFileID=10, szFileName="song_b.m4a", nFileSize=2 * 1024 * 1024, szUsername="admin1", szUploadTime="2026-12-13 10:00:00"),
        ]
        cp.ttclient.tt.doUpdateChannel.return_value = 12
        cp.ttclient.tt.doSaveConfig.return_value = 13
        cp.ttclient.delete_file.return_value = 14
        cp.ttclient.wait_for_command_result.return_value = SimpleNamespace(source=12)

        res_quota = cp.ai_toolbox.execute(
            "update_channel_settings",
            {"disk_quota_mb": 500, "topic": "Downloads open"},
            user=admin,
            is_admin=True,
        )
        assert res_quota["status"] == "updated"
        assert ch_obj.nDiskQuota == 500 * 1024 * 1024
        assert res_quota["config_saved"] is True

        # Delete file by substring
        res_del = cp.ai_toolbox.execute(
            "delete_channel_file", {"file_query": "song_a"}, user=admin, is_admin=True
        )
        assert res_del["status"] == "deleted"
        assert res_del["count"] == 1
        cp.ttclient.delete_file.assert_called_once_with(1, 9)

        # Update server properties & bot config
        props_obj = SimpleNamespace(
            szServerName="OldName",
            szMOTDRaw="OldMOTD",
            szMOTD="OldMOTD",
            nMaxUsers=500,
            bAutoSave=1,
            nUserTimeout=200,
            szServerVersion="5.16",
        )
        cp.ttclient.tt.getServerProperties.return_value = props_obj
        cp.ttclient.tt.doUpdateServer.return_value = 15
        res_srv = cp.ai_toolbox.execute(
            "update_server_properties",
            {"server_name": "Updated Server", "max_users": 250},
            user=admin,
            is_admin=True,
        )
        assert res_srv["status"] == "updated"
        assert props_obj.nMaxUsers == 250

        res_cfg = cp.ai_toolbox.execute(
            "update_bot_config",
            {"delete_uploaded_files_after": 0, "default_volume": 65},
            user=admin,
            is_admin=True,
        )
        assert res_cfg["status"] == "updated"
        assert cp.config.general.delete_uploaded_files_after == 0
        assert cp.config.player.default_volume == 65
        cp.config_manager.save.assert_called_once()

        # Restart service (tt_server without env returns graceful unsupported_in_container; bot schedules Timer)
        res_tt_restart = cp.ai_toolbox.execute("restart_service", {"target": "tt_server"}, user=admin, is_admin=True)
        assert res_tt_restart["status"] == "unsupported_in_container"
        with patch("bot.modules.ai_tools.Timer") as mock_timer:
            res_bot_restart = cp.ai_toolbox.execute("restart_service", {"target": "bot"}, user=admin, is_admin=True)
            assert res_bot_restart["status"] == "restarting"
            mock_timer.assert_called_once()

        # Classic DownloadCommand works when UserType.Admin even with UserRight.Null
        dl_cmd = user_commands.DownloadCommand(cp)
        assert dl_cmd("", admin) == "Nothing is playing"


def test_task_scheduler_persistence_execution_and_admin_command():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_full_cp(tmp)
        admin = SimpleNamespace(id=10, username="admin1", nickname="AdminOne")

        # Schedule a one-shot task and an interval task via tool
        t1 = cp.ai_toolbox.execute(
            "schedule_task",
            {
                "name": "Move to Music",
                "instruction": "Move me to Music channel",
                "delay_seconds": 120,
                "notify_scope": "creator",
            },
            user=admin,
            is_admin=True,
        )
        assert t1["status"] == "scheduled"
        t1_id = t1["task"]["id"]

        t2 = cp.ai_toolbox.execute(
            "schedule_task",
            {
                "name": "Daily Downloads Audit",
                "instruction": "Check channel files and announce summary",
                "interval_seconds": 86400,
                "daily_time_utc": None,
                "notify_scope": "channel",
            },
            user=admin,
            is_admin=True,
        )
        assert t2["status"] == "scheduled"
        t2_id = t2["task"]["id"]

        # Persistence check: reload TaskScheduler from disk
        reloaded = TaskScheduler(cp, poll_interval=0.1)
        listed = reloaded.list_tasks()
        assert {item["id"] for item in listed} == {t1_id, t2_id}

        # Advance time to fire t1 (once -> disables after firing)
        with patch.object(cp.gemini_client, "ask_scheduled", return_value="Moved cleanly!") as mock_ask:
            fired = reloaded.tick(now_ts=time.time() + 130)
            assert fired == [t1_id]
            mock_ask.assert_called_once()
            cp.ttclient.send_message.assert_called_once_with("[Move to Music] Moved cleanly!", user=10, type=1)

        after_t1 = {item["id"]: item for item in reloaded.list_tasks()}
        assert after_t1[t1_id]["enabled"] is False
        assert after_t1[t1_id]["run_count"] == 1
        assert after_t1[t1_id]["last_status"] == "ok"

        # Advance time to fire t2 (interval -> stays enabled and shifts next run +86400s)
        cp.ttclient.send_message.reset_mock()
        prev_run_t2 = after_t1[t2_id]["run_at_ts"]
        with patch.object(cp.gemini_client, "ask_scheduled", return_value="2 files using 3 MB"):
            fired2 = reloaded.tick(now_ts=prev_run_t2 + 5)
            assert fired2 == [t2_id]
            cp.ttclient.send_message.assert_called_once_with("[Daily Downloads Audit] 2 files using 3 MB", type=2)

        after_t2 = {item["id"]: item for item in reloaded.list_tasks()}
        assert after_t2[t2_id]["enabled"] is True
        assert after_t2[t2_id]["run_at_ts"] >= prev_run_t2 + 86400

        # Admin 'sched' command lists, toggles, and cancels tasks
        cp.task_scheduler = reloaded
        sched_cmd = admin_commands.ScheduledTasksCommand(cp)
        list_out = sched_cmd("list", admin)
        assert t1_id in list_out and t2_id in list_out
        assert "disabled" in sched_cmd(f"off {t2_id}", admin)
        assert "enabled" in sched_cmd(f"on {t2_id}", admin)
        assert "cancelled" in sched_cmd(f"del {t1_id}", admin)
        assert len(reloaded.list_tasks()) == 1


def test_changelog_update_checker_and_self_update_rbac():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_full_cp(tmp)
        admin = SimpleNamespace(id=10, username="admin1", nickname="AdminOne")
        regular = SimpleNamespace(id=11, username="guest", nickname="Guest")

        # Local changelog read without remote network call
        res_local = cp.ai_toolbox.execute(
            "get_changelog_and_updates", {"check_remote": False}, user=regular, is_admin=False
        )
        assert res_local["current_version"] == "1.4.1"
        assert res_local["local_changelog_version"] == "1.4.1"
        assert "1.4.1" in res_local["changelog_excerpt"]

        # Mock remote check: newer 1.5.0 available vs up-to-date 1.4.1
        def _fake_get_newer(url, **kwargs):
            if "CHANGELOG.md" in url:
                return SimpleNamespace(status_code=200, text="## [1.5.0] - 2026-12-30\n- New features\n")
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "sha": "abcdef1234567",
                    "commit": {"message": "feat: release 1.5.0", "author": {"date": "2026-12-30T00:00:00Z"}},
                },
            )

        with patch("bot.modules.ai_tools.requests.get", side_effect=_fake_get_newer):
            res_newer = cp.ai_toolbox.execute(
                "get_changelog_and_updates", {"check_remote": True}, user=regular, is_admin=False
            )
            assert res_newer["update_available"] is True
            assert res_newer["remote_changelog_version"] == "1.5.0"
            assert res_newer["remote_commit"] == "abcdef1"

        def _fake_get_same(url, **kwargs):
            if "CHANGELOG.md" in url:
                return SimpleNamespace(status_code=200, text="## [1.4.1] - 2026-12-29\n- Current\n")
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "sha": cp.ai_toolbox._get_local_git_sha() or "0000000",
                    "commit": {"message": "current", "author": {"date": "2026-12-13T00:00:00Z"}},
                },
            )

        with patch("bot.modules.ai_tools.requests.get", side_effect=_fake_get_same):
            res_same = cp.ai_toolbox.execute(
                "get_changelog_and_updates", {"check_remote": True}, user=regular, is_admin=False
            )
            assert res_same["update_available"] is False

        # self_update_bot RBAC and Docker non-git fallback
        assert "Permission denied" in cp.ai_toolbox.execute(
            "self_update_bot", {}, user=regular, is_admin=False
        ).get("error", "")

        with patch("bot.modules.ai_tools.os.path.isdir", return_value=False):
            res_docker = cp.ai_toolbox.execute("self_update_bot", {}, user=admin, is_admin=True)
            assert res_docker["status"] == "docker_manual_rebuild_required"
