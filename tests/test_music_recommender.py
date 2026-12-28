from __future__ import annotations

import json
import os
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from bot import errors
from bot.commands.user_commands import AutoplayCommand, RecommendCommand
from bot.modules.ai_tools import ADMIN_ONLY_TOOLS, AIToolbox, get_tool_declarations
from bot.modules.gemini import build_system_instruction
from bot.modules.music_recommender import MusicRecommender, _extract_json_array, _normalize_key
from bot.player import Player
from bot.player.enums import Mode, State, TrackType
from bot.player.track import Track


def _make_track(name: str, url: str, track_type: TrackType = TrackType.Default) -> Track:
    return Track(service="yt", url=url, name=name, format="m4a", type=track_type)


def _make_cp(tmp_dir: str, language: str = "es"):
    service = MagicMock()
    cache = SimpleNamespace(recents=[], favorites={})
    memory_store = MagicMock()
    memory_store.get_user_profile.return_value = {
        "exists": True,
        "metadata": {"music_taste": "indie rock, synthwave"},
    }
    gemini_client = MagicMock()
    gemini_client._load_env.return_value = {"GEMINI_API_KEY": "test-key", "GEMINI_MODEL": "gemini-4-helium"}
    player = SimpleNamespace(state=State.Stopped, track=Track(), play=MagicMock())
    ttclient = SimpleNamespace(send_message=MagicMock())
    translator = SimpleNamespace(translate=lambda s: s)
    config = SimpleNamespace(
        general=SimpleNamespace(language=language),
        teamtalk=SimpleNamespace(nickname="RayoBotTT", hostname="test"),
    )
    config_manager = SimpleNamespace(config_dir=tmp_dir)

    cp = SimpleNamespace(
        config=config,
        config_manager=config_manager,
        cache=cache,
        cache_manager=MagicMock(),
        module_manager=SimpleNamespace(),
        task_processor=MagicMock(),
        memory_store=memory_store,
        gemini_client=gemini_client,
        service_manager=SimpleNamespace(service=service),
        player=player,
        ttclient=ttclient,
        translator=translator,
    )
    cp.bot = SimpleNamespace(
        config=config,
        config_manager=config_manager,
        cache=cache,
        cache_manager=MagicMock(),
        module_manager=SimpleNamespace(),
        player=player,
        service_manager=cp.service_manager,
        ttclient=ttclient,
        translator=translator,
    )
    cp.ai_toolbox = AIToolbox(cp)
    cp.music_recommender = MusicRecommender(cp)
    return cp


def test_helpers():
    assert _normalize_key("Song Title (Official Video)") == "song title"
    parsed = _extract_json_array("```json\n[{\"title\": \"A\", \"query\": \"A\", \"reason\": \"B\"}]\n```")
    assert len(parsed) == 1
    assert parsed[0]["title"] == "A"


def test_recommend_uses_gemini_and_skips_recents():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_cp(tmp)
        cp.cache.recents = [_make_track("Old Song", "https://yt/old")]
        cp.gemini_client._post_generate.return_value = {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": json.dumps(
                                    [
                                        {
                                            "title": "Daft Punk - Instant Crush",
                                            "query": "Daft Punk Instant Crush",
                                            "reason": "Melancolía bailable ideal para la noche.",
                                        },
                                        {
                                            "title": "Tame Impala - Let It Happen",
                                            "query": "Tame Impala Let It Happen",
                                            "reason": "Ritmo hipnótico para concentrarse.",
                                        },
                                    ]
                                )
                            }
                        ]
                    }
                }
            ]
        }
        cp.service_manager.service.search.side_effect = [
            [_make_track("Old Song", "https://yt/old"), _make_track("Daft Punk - Instant Crush", "https://yt/ic")],
            [_make_track("Tame Impala - Let It Happen", "https://yt/lih")],
        ]

        res = cp.music_recommender.recommend(mood="noche chill", username="alice", limit=2)
        assert res["source"] == "gemini"
        assert len(res["recommendations"]) == 2
        assert res["recommendations"][0]["url"] == "https://yt/ic"
        assert len(res["tracks"]) == 2
        assert "Melancolía" in res["recommendations"][0]["reason"]


def test_recommend_fallback_when_no_api_key():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_cp(tmp)
        cp.gemini_client._load_env.return_value = {}
        cp.service_manager.service.search.return_value = [
            _make_track("Ambient Mix 1", "https://yt/am1"),
            _make_track("Ambient Mix 2", "https://yt/am2"),
        ]

        res = cp.music_recommender.recommend(mood="study", username="alice", limit=2)
        assert res["source"] == "search_fallback"
        assert len(res["recommendations"]) == 2
        assert res["recommendations"][0]["url"] == "https://yt/am1"


def test_autoplay_disabled_by_default_and_related_mode_avoids_repeats():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_cp(tmp)
        seed = _make_track("Artist A - Track 1", "https://yt/1")
        assert cp.music_recommender.get_autoplay_tracks(seed) == []

        cp.ai_toolbox._tool_configure_autoplay({"enabled": True, "mode": "related"})
        cp.service_manager.service.search.return_value = [
            _make_track("Artist A - Track 1", "https://yt/1"),
            _make_track("Artist B - Track 2", "https://yt/2"),
            _make_track("Artist C - Track 3", "https://yt/3"),
        ]

        first = cp.music_recommender.get_autoplay_tracks(seed)
        assert len(first) == 1
        assert first[0].name == "Artist B - Track 2"
        cp.gemini_client._post_generate.assert_not_called()

        second = cp.music_recommender.get_autoplay_tracks(first[0])
        assert len(second) == 1
        assert second[0].name == "Artist C - Track 3"


def test_autoplay_settings_and_admin_tool_declarations():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_cp(tmp)
        assert "configure_autoplay" in ADMIN_ONLY_TOOLS
        assert "recommend_music" not in ADMIN_ONLY_TOOLS

        user_tools = {d["name"] for d in get_tool_declarations(is_admin=False)}
        admin_tools = {d["name"] for d in get_tool_declarations(is_admin=True)}
        assert "recommend_music" in user_tools
        assert "configure_autoplay" not in user_tools
        assert "configure_autoplay" in admin_tools

        bad = cp.ai_toolbox._tool_configure_autoplay({"mode": "invalid"})
        assert "error" in bad

        ok = cp.ai_toolbox._tool_configure_autoplay({"enabled": True, "mode": "related"})
        assert ok["autoplay_enabled"] is True
        assert ok["autoplay_mode"] == "related"
        assert os.path.isfile(cp.ai_toolbox._settings_path)
        reloaded = cp.ai_toolbox._load_settings()
        assert reloaded["autoplay_enabled"] is True
        assert reloaded["autoplay_mode"] == "related"


def test_player_on_end_file_triggers_autoplay_only_when_appropriate():
    player = Player.__new__(Player)
    player.state = State.Playing
    player.mode = Mode.TrackList
    player.track = _make_track("Track 1", "https://yt/1")
    player.track_list = [player.track]
    player.track_index = 0
    player._player = SimpleNamespace(idle_active=True)
    player._prefetch_mode = "default"
    player.prefetcher = MagicMock()
    player.next = MagicMock(side_effect=errors.NoNextTrackError())
    player.stop = MagicMock()
    player.play_by_index = MagicMock()

    next_track = _make_track("Track 2", "https://yt/2")
    player.autoplay_callback = MagicMock(return_value=[next_track])

    player.on_end_file(None)
    player.autoplay_callback.assert_called_once_with(player.track)
    player.play_by_index.assert_called_once_with(1)
    player.stop.assert_not_called()

    # SingleTrack should stop without invoking autoplay
    player.autoplay_callback.reset_mock()
    player.mode = Mode.SingleTrack
    player.on_end_file(None)
    player.autoplay_callback.assert_not_called()
    player.stop.assert_called_once()


def test_commands_rec_and_ap():
    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_cp(tmp)
        cp.service_manager.service.search.return_value = [_make_track("Chill Song", "https://yt/chill")]
        cp.gemini_client._load_env.return_value = {}
        normal_user = SimpleNamespace(username="bob", is_admin=False, type=None)
        admin_user = SimpleNamespace(username="boss", is_admin=True, type=None)

        rec_cmd = RecommendCommand(cp)
        rec_cmd.run_async = lambda fn, *args, **kwargs: fn(*args, **kwargs)
        out = rec_cmd("play lo-fi", normal_user)
        assert "Chill Song" in out
        cp.player.play.assert_called_once()

        ap_cmd = AutoplayCommand(cp)
        assert "OFF" in ap_cmd("", normal_user)
        with pytest.raises(PermissionError):
            ap_cmd("on", normal_user)
        res = ap_cmd("related", admin_user)
        assert "ON" in res and "related" in res


def test_system_instruction_covers_recommender_and_autoplay():
    prompt = build_system_instruction(bot_name="RayoBotTT", server_name="Test")
    assert "recommend_music" in prompt
    assert "configure_autoplay" in prompt
    assert "activa el autoplay" in prompt
    assert "'smart'" in prompt and "'related'" in prompt


def test_recommend_retries_without_thinking_config_on_400():
    from bot.modules.gemini import GeminiError

    with tempfile.TemporaryDirectory() as tmp:
        cp = _make_cp(tmp)
        cp.gemini_client._post_generate.side_effect = [
            GeminiError("Gemini error (400): Thinking level is not supported for this model."),
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        [
                                            {
                                                "title": "Nujabes - Feather",
                                                "query": "Nujabes Feather",
                                                "reason": "Calidez y ritmo suave.",
                                            }
                                        ]
                                    )
                                }
                            ]
                        }
                    }
                ]
            },
        ]
        cp.service_manager.service.search.return_value = [
            _make_track("Nujabes - Feather", "https://yt/feather")
        ]

        res = cp.music_recommender.recommend(mood="chill", username="alice", limit=1)
        assert res["source"] == "gemini"
        assert res["recommendations"][0]["url"] == "https://yt/feather"
        assert cp.gemini_client._post_generate.call_count == 2
        first_payload = cp.gemini_client._post_generate.call_args_list[0][0][2]
        second_payload = cp.gemini_client._post_generate.call_args_list[1][0][2]
        assert first_payload["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}
        assert "thinkingConfig" not in second_payload["generationConfig"]

