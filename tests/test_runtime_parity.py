import importlib
import os
import shutil
import sys
import tempfile
import time
from queue import Queue
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from bot import Bot
from bot.TeamTalk import TeamTalk
from bot.TeamTalk.structs import Channel, Event, EventType, File
from bot.cache import CacheManager
from bot.commands.admin_commands import JoinChannelCommand
from bot.commands.task_processor import TaskProcessor
from bot.modules.uploader import Uploader
from bot.player.enums import TrackType
from bot.player.prefetch import Prefetcher
from bot.player import Player
from bot.player.track import Track
from bot.services.yt import YtService
from bot.sound_devices import SoundDevice, SoundDeviceManager, SoundDeviceType


def test_task_processor_close_stops_thread():
    processor = TaskProcessor(MagicMock())
    processor.start()

    processor.close()
    processor.join(timeout=1.0)

    assert not processor.is_alive()


def test_teamtalk_wait_for_command_result_prefers_success_without_long_delay():
    teamtalk = object.__new__(TeamTalk)
    teamtalk.event_success_queue = Queue()
    teamtalk.errors_queue = Queue()
    teamtalk.uploaded_files_queue = Queue()

    success = Event(
        EventType.SUCCESS,
        42,
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
        MagicMock(),
    )
    teamtalk.event_success_queue.put(success)

    result = teamtalk.wait_for_command_result(42, timeout=0.5)

    assert result is success


def test_teamtalk_wait_for_upload_result_returns_matching_file():
    teamtalk = object.__new__(TeamTalk)
    teamtalk.event_success_queue = Queue()
    teamtalk.errors_queue = Queue()
    teamtalk.uploaded_files_queue = Queue()

    uploaded = File(1, "song.mp3", MagicMock(), 123, "bot")
    teamtalk.uploaded_files_queue.put(uploaded)

    file_obj, error = teamtalk.wait_for_upload_result(7, "song.mp3", timeout=0.5)

    assert file_obj is uploaded
    assert error is None


def test_teamtalk_configure_input_device_is_lazy_until_voice_enabled():
    teamtalk = object.__new__(TeamTalk)
    teamtalk.tt = MagicMock()
    teamtalk._preferred_input_device_index = None
    teamtalk._preferred_input_device_id = None
    teamtalk._input_device_initialized = False
    teamtalk.is_voice_transmission_enabled = False

    TeamTalk.configure_input_device(teamtalk, 7)

    assert teamtalk._preferred_input_device_id == 7
    teamtalk.tt.initSoundInputDevice.assert_not_called()

    teamtalk.tt.initSoundInputDevice.return_value = True
    TeamTalk.enable_voice_transmission(teamtalk)

    teamtalk.tt.initSoundInputDevice.assert_called_once_with(7)
    teamtalk.tt.enableVoiceTransmission.assert_called_once_with(True)
    assert teamtalk._input_device_initialized is True
    assert teamtalk.is_voice_transmission_enabled is True


def test_teamtalk_configure_input_device_index_resolves_on_first_voice_enable():
    teamtalk = object.__new__(TeamTalk)
    teamtalk.tt = MagicMock()
    teamtalk._preferred_input_device_index = None
    teamtalk._preferred_input_device_id = None
    teamtalk._input_device_initialized = False
    teamtalk.is_voice_transmission_enabled = False
    teamtalk.get_input_devices = MagicMock(
        return_value=[SoundDevice("Mic", 7, SoundDeviceType.Input)]
    )

    TeamTalk.configure_input_device_index(teamtalk, 0)

    teamtalk.get_input_devices.assert_not_called()
    teamtalk.tt.initSoundInputDevice.return_value = True

    TeamTalk.enable_voice_transmission(teamtalk)

    teamtalk.get_input_devices.assert_called_once_with()
    teamtalk.tt.initSoundInputDevice.assert_called_once_with(7)
    teamtalk.tt.enableVoiceTransmission.assert_called_once_with(True)
    assert teamtalk._preferred_input_device_id == 7


def test_teamtalk_disable_voice_transmission_closes_initialized_input_device():
    teamtalk = object.__new__(TeamTalk)
    teamtalk.tt = MagicMock()
    teamtalk._preferred_input_device_id = 7
    teamtalk._input_device_initialized = True
    teamtalk.is_voice_transmission_enabled = True
    teamtalk.tt.closeSoundInputDevice.return_value = True

    TeamTalk.disable_voice_transmission(teamtalk)

    teamtalk.tt.enableVoiceTransmission.assert_called_once_with(False)
    teamtalk.tt.closeSoundInputDevice.assert_called_once_with()
    assert teamtalk._input_device_initialized is False
    assert teamtalk.is_voice_transmission_enabled is False


def test_uploader_uses_wait_for_upload_result():
    bot = SimpleNamespace(
        config=SimpleNamespace(general=SimpleNamespace(delete_uploaded_files_after=0)),
        ttclient=MagicMock(),
        translator=SimpleNamespace(translate=lambda text: text),
    )
    bot.ttclient.channel = SimpleNamespace(id=7)
    bot.ttclient.send_file.return_value = 55
    uploaded = File(1, "song.mp3", Channel(7, "chan", "", 0, 0), 123, "bot")
    bot.ttclient.wait_for_upload_result.return_value = (uploaded, None)

    uploader = Uploader(bot)
    track = Track(service="yt", url=r"C:\music\song.mp3", type=TrackType.Live)

    uploader.run(track, SimpleNamespace())

    bot.ttclient.wait_for_upload_result.assert_called_once_with(
        55, "song.mp3", timeout=30.0
    )


def test_join_channel_command_uses_wait_helper():
    processor = SimpleNamespace(
        bot=MagicMock(),
        cache=MagicMock(),
        cache_manager=MagicMock(),
        config=SimpleNamespace(
            teamtalk=SimpleNamespace(channel="Lobby", channel_password="secret")
        ),
        config_manager=MagicMock(),
        module_manager=MagicMock(),
        player=MagicMock(),
        service_manager=MagicMock(),
        task_processor=MagicMock(),
        ttclient=MagicMock(),
        translator=SimpleNamespace(translate=lambda text: text),
        split_arg=lambda arg: [part.strip() for part in arg.split("|")],
    )
    processor.ttclient.join_channel.return_value = 99
    processor.ttclient.wait_for_command_result.return_value = None

    command = JoinChannelCommand(processor)
    result = command("Lobby | secret", MagicMock())

    processor.ttclient.wait_for_command_result.assert_called_once_with(99, timeout=10.0)
    assert result == "Timed out while joining channel"


def test_prefetcher_close_stops_worker_threads():
    prefetcher = Prefetcher()

    prefetcher.close()

    assert all(not thread.is_alive() for thread in prefetcher._threads)


def test_prefetcher_schedule_skips_current_track_but_keeps_prefetch_count():
    prefetcher = Prefetcher()
    try:
        captured = []
        prefetcher._enqueue = captured.append
        tracks = [
            Track(service="yt", url=f"https://example.com/{i}", type=TrackType.Dynamic)
            for i in range(10)
        ]

        prefetcher.schedule(tracks, start_index=2, mode="default")

        assert captured == tracks[3:6]
    finally:
        prefetcher.close()


def test_prefetcher_avoids_duplicate_enqueue_for_same_track():
    prefetcher = Prefetcher()
    try:
        track = Track(service="yt", url="https://example.com/1", type=TrackType.Dynamic)

        prefetcher._enqueue(track)
        prefetcher._enqueue(track)

        assert prefetcher._queue.qsize() == 1
    finally:
        prefetcher.close()


def test_player_mpv_backend_is_created_lazily():
    bot = SimpleNamespace(
        config=SimpleNamespace(
            player=SimpleNamespace(player_options={}, default_volume=50),
            sound_devices=SimpleNamespace(output_device=0),
        ),
        cache=SimpleNamespace(recents=[]),
        cache_manager=MagicMock(),
    )

    fake_mpv_module = SimpleNamespace(MPV=MagicMock())
    with patch("bot.player._load_mpv", return_value=fake_mpv_module):
        player = Player(bot)

        assert fake_mpv_module.MPV.call_count == 0

        fake_player = MagicMock()
        fake_player.audio_device_list = []
        fake_mpv_module.MPV.return_value = fake_player

        player.run()
        assert fake_mpv_module.MPV.call_count == 0

        assert player.get_output_devices() == []
        assert fake_mpv_module.MPV.call_count == 1


def test_player_uses_env_audio_backend_when_config_does_not_override_it():
    bot = SimpleNamespace(
        config=SimpleNamespace(
            player=SimpleNamespace(player_options={}, default_volume=50),
            sound_devices=SimpleNamespace(output_device=0),
        ),
        cache=SimpleNamespace(recents=[]),
        cache_manager=MagicMock(),
    )

    with patch.dict(os.environ, {"TTMEDIABOT_MPV_AO": "pulse"}):
        player = Player(bot)

    assert player._mpv_options["ao"] == "pulse"


def test_sound_device_manager_initialize_does_not_enumerate_devices_at_startup():
    bot = SimpleNamespace(
        config=SimpleNamespace(sound_devices=SimpleNamespace(output_device=1, input_device=2)),
        player=MagicMock(),
        ttclient=MagicMock(),
    )

    manager = SoundDeviceManager(bot)

    bot.player.get_output_devices.assert_not_called()
    bot.ttclient.get_input_devices.assert_not_called()

    manager.initialize()

    bot.player.configure_output_device_index.assert_called_once_with(1)
    bot.ttclient.configure_input_device_index.assert_called_once_with(2)
    bot.player.get_output_devices.assert_not_called()
    bot.ttclient.get_input_devices.assert_not_called()


def test_yt_service_prunes_expired_and_oversized_caches():
    bot = MagicMock()
    config = SimpleNamespace(enabled=True, cookiefile_path="")
    service = YtService(bot, config)
    service._cache_timeout = 1
    service._max_track_cache_entries = 2
    service._max_search_cache_entries = 1

    service._remember_track("old", Track(url="https://old"), timestamp=0)
    service._remember_track("a", Track(url="https://a"), timestamp=10)
    service._remember_track("b", Track(url="https://b"), timestamp=11)
    service._remember_track("c", Track(url="https://c"), timestamp=12)
    service._remember_search_results("first", [Track(url="https://1")], timestamp=10)
    service._remember_search_results("second", [Track(url="https://2")], timestamp=11)

    with patch("bot.services.yt.time.time", return_value=12):
        service._prune_caches()

    assert "old" not in service._track_cache
    assert len(service._track_cache) <= 2
    assert list(service._search_results_cache.keys()) == []


def test_player_resolve_track_url_uses_track_fetch_state_without_refetch():
    player = object.__new__(Player)
    track = Track(
        service="yt",
        url="https://stream.example/audio",
        name="Resolved",
        extra_info={"webpage_url": "https://youtube.example/watch?v=1"},
        type=TrackType.Default,
    )

    resolved = Player._resolve_track_url(player, track)

    assert resolved == "https://stream.example/audio"


def test_cache_manager_round_trip_preserves_ttmediabot_defaults():
    temp_dir = tempfile.mkdtemp()
    cache_path = os.path.join(temp_dir, "TTMediaBotCache.dat")
    try:
        manager = CacheManager(cache_path)
        assert os.path.exists(cache_path)
        assert not os.path.exists(cache_path + ".lock")
        manager.cache.recents.append(
            Track(service="yt", url="https://recent", name="Recent")
        )
        manager.cache.favorites["alice"] = [
            Track(service="yam", url="https://favorite", name="Favorite")
        ]
        manager.save()
        manager.close()

        reloaded = CacheManager(cache_path)

        assert reloaded.cache.recents[0].url == "https://recent"
        assert reloaded.cache.favorites["alice"][0].url == "https://favorite"
        assert not os.path.exists(cache_path + ".lock")

        reloaded.close()
        reloaded.close()
    finally:
        for _ in range(10):
            try:
                shutil.rmtree(temp_dir)
                break
            except PermissionError:
                time.sleep(0.1)


def test_cache_manager_uses_single_cache_file_without_sidecar_lock():
    temp_dir = tempfile.mkdtemp()
    cache_path = os.path.join(temp_dir, "TTMediaBotCache.dat")
    manager = None
    try:
        manager = CacheManager(cache_path)

        assert os.path.exists(cache_path)
        assert not os.path.exists(cache_path + ".lock")

        try:
            CacheManager(cache_path)
        except PermissionError:
            pass
        else:
            raise AssertionError(
                "Opening the same cache twice should still raise PermissionError"
            )
    finally:
        if manager is not None:
            manager.close()
        for _ in range(10):
            try:
                shutil.rmtree(temp_dir)
                break
            except PermissionError:
                time.sleep(0.1)


def test_bot_close_shuts_down_runtime_components_in_order():
    bot = object.__new__(Bot)
    bot._close = False
    calls = []

    def record(name):
        def _inner(*args, **kwargs):
            calls.append(name)

        return _inner

    bot.command_processor = MagicMock(close=MagicMock(side_effect=record("command_processor.close")))
    bot.tt_player_connector = MagicMock(
        close=MagicMock(side_effect=record("tt_player_connector.close")),
        join=MagicMock(side_effect=record("tt_player_connector.join")),
    )
    bot.player = MagicMock(close=MagicMock(side_effect=record("player.close")))
    bot.ttclient = MagicMock(close=MagicMock(side_effect=record("ttclient.close")))
    bot.config_manager = MagicMock(close=MagicMock(side_effect=record("config_manager.close")))
    bot.cache_manager = MagicMock(close=MagicMock(side_effect=record("cache_manager.close")))

    Bot.close(bot)

    assert bot._close is True
    assert calls == [
        "command_processor.close",
        "tt_player_connector.close",
        "player.close",
        "ttclient.close",
        "tt_player_connector.join",
        "config_manager.close",
        "cache_manager.close",
    ]


def test_rayobot_build_sound_device_manager_avoids_cache_manager():
    original_argv = sys.argv[:]
    try:
        sys.argv = ["RayoBotTT.py"]
        rayobot = importlib.import_module("RayoBotTT")
        with patch.object(
            rayobot.bot_cache,
            "CacheManager",
            side_effect=AssertionError("CacheManager should not be used for --devices"),
        ):
            manager = rayobot.build_sound_device_manager()

        assert isinstance(manager, SoundDeviceManager)
    finally:
        sys.argv = original_argv
