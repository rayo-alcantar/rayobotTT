from __future__ import annotations
from contextlib import contextmanager
import html
import logging
import os
import sys
import time
from typing import Any, Dict, Callable, List, Optional, TYPE_CHECKING
import random

from bot import errors
from bot.player.enums import Mode, State, TrackType
from bot.player.track import Track
from bot.sound_devices import SoundDevice, SoundDeviceType

from bot.player.prefetch import Prefetcher


if TYPE_CHECKING:
    from bot import Bot
    import mpv


def _load_mpv():
    import mpv

    return mpv


def _should_silence_native_audio_stderr() -> bool:
    value = (
        os.environ.get("RAYOBOT_SUPPRESS_NATIVE_AUDIO_STDERR")
        or os.environ.get("TTMEDIABOT_SUPPRESS_NATIVE_AUDIO_STDERR")
        or ""
    )
    return os.name != "nt" and value.strip().lower() not in {"", "0", "false", "no"}


@contextmanager
def _silence_native_audio_stderr():
    if not _should_silence_native_audio_stderr():
        yield
        return
    saved_stderr = os.dup(2)
    devnull = os.open(os.devnull, os.O_WRONLY)
    try:
        try:
            sys.stderr.flush()
        except Exception:
            pass
        os.dup2(devnull, 2)
        yield
    finally:
        os.dup2(saved_stderr, 2)
        os.close(saved_stderr)
        os.close(devnull)


class Player:
    def __init__(self, bot: Bot):
        self.config = bot.config.player
        self.cache = bot.cache
        self.cache_manager = bot.cache_manager
        self._mpv_options = {
            "demuxer_lavf_o": "http_persistent=false",
            "demuxer_max_back_bytes": 1048576,
            "demuxer_max_bytes": 2097152,
            "video": False,
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/111.0.0.0 Safari/537.36",
            "ytdl": False,
        }
        forced_audio_backend = (
            os.environ.get("RAYOBOT_MPV_AO")
            or os.environ.get("TTMEDIABOT_MPV_AO")
        )
        if forced_audio_backend and "ao" not in self.config.player_options:
            self._mpv_options["ao"] = forced_audio_backend
        self._mpv_options.update(self.config.player_options)
        self._log_level = 5
        self._player = None
        self._run_requested = False
        self._callbacks_registered = False
        self._output_device_index = bot.config.sound_devices.output_device
        self._output_device_configured = False
        self.track_list: List[Track] = []
        self.track: Track = Track()
        self.track_index: int = -1
        self.state = State.Stopped
        self.mode = Mode.TrackList
        self.volume = self.config.default_volume
        self.prefetcher = Prefetcher()
        self._prefetch_mode = "default"
        self.autoplay_callback: Optional[Callable[[Track], List[Track]]] = None

    def initialize(self) -> None:
        logging.debug("Initializing player")
        logging.debug("Player initialized")

    def run(self) -> None:
        self._run_requested = True
        if self._player is not None and not self._callbacks_registered:
            self._register_callbacks()

    def close(self) -> None:
        logging.debug("Closing player")
        self.prefetcher.close()
        if self.state != State.Stopped:
            self.stop()
        if self._player is not None:
            self._player.terminate()
        logging.debug("Player closed")

    def play(
        self,
        tracks: Optional[List[Track]] = None,
        start_track_index: Optional[int] = None,
        prefetch_mode: str = "default",
    ) -> None:
        if tracks is not None:
            self.track_list = tracks
            self._prefetch_mode = prefetch_mode
            self.prefetcher.clear()
            if not start_track_index and self.mode == Mode.Random:
                self.shuffle(True)
                self.track_index = self._index_list[0]
                self.track = self.track_list[self.track_index]
            else:
                self.track_index = start_track_index if start_track_index else 0
                self.track = tracks[self.track_index]
            url = self._resolve_track_url(self.track)
            self._play(url)
            self.prefetcher.schedule(
                self.track_list, self.track_index, self._prefetch_mode
            )
        else:
            self._ensure_player_ready().pause = False
        self._ensure_player_ready().volume = self.volume
        self.state = State.Playing

    def pause(self) -> None:
        self.state = State.Paused
        self._ensure_player_ready().pause = True

    def stop(self) -> None:
        self.state = State.Stopped
        if self._player is not None:
            self._player.stop()
        self.track_list = []
        self.track = Track()
        self.track_index = -1
        self.prefetcher.clear()

    def _play(self, arg: str, save_to_recents: bool = True) -> None:
        player = self._ensure_player_ready()
        self.ensure_output_device_ready()
        if save_to_recents:
            try:
                current = self.track_list[self.track_index].get_raw()
                last = self.cache.recents[-1]
                last_url = last.__dict__.get("_source_url") or last.__dict__.get("_url", getattr(last, "url", None))
                last_name = last.__dict__.get("_name", getattr(last, "name", None))
                current_url = current.__dict__.get("_source_url") or current.__dict__.get("_url", getattr(current, "url", None))
                current_name = current.__dict__.get("_name", getattr(current, "name", None))
                if not (
                    getattr(last, "service", None) == getattr(current, "service", None)
                    and last_url == current_url
                    and last_name == current_name
                ):
                    self.cache.recents.append(current)
            except Exception:
                    self.cache.recents.append(self.track_list[self.track_index].get_raw())
            self.cache_manager.save()
        player.pause = False
        with _silence_native_audio_stderr():
            player.play(arg)

    def next(self) -> None:
        track_index = self.track_index
        if len(self.track_list) > 0:
            if self.mode == Mode.Random:
                try:
                    track_index = self._index_list[
                        self._index_list.index(self.track_index) + 1
                    ]
                except IndexError:
                    track_index = 0
            else:
                track_index += 1
        else:
            track_index = 0
        try:
            self.play_by_index(track_index)
        except errors.IncorrectTrackIndexError:
            if self.mode == Mode.RepeatTrackList:
                self.play_by_index(0)
            else:
                raise errors.NoNextTrackError()

    def previous(self) -> None:
        track_index = self.track_index
        if len(self.track_list) > 0:
            if self.mode == Mode.Random:
                try:
                    track_index = self._index_list[
                        self._index_list.index(self.track_index) - 1
                    ]
                except IndexError:
                    track_index = len(self.track_list) - 1
            else:
                if track_index == 0 and self.mode != Mode.RepeatTrackList:
                    raise errors.NoPreviousTrackError
                else:
                    track_index -= 1
        else:
            track_index = 0
        try:
            self.play_by_index(track_index)
        except errors.IncorrectTrackIndexError:
            if self.mode == Mode.RepeatTrackList:
                self.play_by_index(len(self.track_list) - 1)
            else:
                raise errors.NoPreviousTrackError

    def play_by_index(self, index: int) -> None:
        if index < len(self.track_list) and index >= (0 - len(self.track_list)):
            self.track = self.track_list[index]
            self.track_index = self.track_list.index(self.track)
            url = self._resolve_track_url(self.track)
            self._play(url)
            self.prefetcher.top_up(
                self.track_list, self.track_index, self._prefetch_mode
            )
            self.state = State.Playing
        else:
            raise errors.IncorrectTrackIndexError()

    def play_first_playable(
        self, tracks: List[Track], start_track_index: int = 0, prefetch_mode: str = "default"
    ) -> None:
        if not tracks:
            raise errors.NothingFoundError()
        self.track_list = tracks
        self._prefetch_mode = prefetch_mode
        self.prefetcher.clear()
        for idx in range(start_track_index, len(tracks)):
            try:
                self.play_by_index(idx)
                self.prefetcher.schedule(
                    self.track_list, self.track_index, self._prefetch_mode
                )
                return
            except errors.ServiceError:
                continue
        raise errors.NothingFoundError()

    def _resolve_track_url(self, track: Track) -> str:
        try:
            return track.url
        except Exception:
            raise errors.ServiceError()

    def set_volume(self, volume: int) -> None:
        volume = volume if volume <= self.config.max_volume else self.config.max_volume
        self.volume = volume
        if self._player is None:
            return
        if self.config.volume_fading:
            n = 1 if self._player.volume < volume else -1
            for i in range(int(self._player.volume), volume, n):
                self._player.volume = i
                time.sleep(self.config.volume_fading_interval)
        else:
            self._player.volume = volume

    def get_speed(self) -> float:
        return self._ensure_player_ready().speed

    def set_speed(self, arg: float) -> None:
        if arg < 0.25 or arg > 4:
            raise ValueError()
        self._ensure_player_ready().speed = arg

    def seek_back(self, step: Optional[float] = None) -> None:
        step = step if step else self.config.seek_step
        if step <= 0:
            raise ValueError()
        try:
            self._ensure_player_ready().seek(-step, reference="relative")
        except SystemError:
            self.stop()

    def seek_forward(self, step: Optional[float] = None) -> None:
        step = step if step else self.config.seek_step
        if step <= 0:
            raise ValueError()
        try:
            self._ensure_player_ready().seek(step, reference="relative")
        except SystemError:
            self.stop()

    def get_duration(self) -> float:
        return self._ensure_player_ready().duration

    """def get_position(self) -> float:
        return self._player.time_pos

    def set_position(self, arg: float) -> None:
        if arg < 0:
            raise errors.IncorrectPositionError()
        self._player.seek(arg, reference="absolute")"""

    def get_output_devices(self) -> List[SoundDevice]:
        devices: List[SoundDevice] = []
        with _silence_native_audio_stderr():
            audio_device_list = list(self._ensure_player_ready().audio_device_list)
        for device in audio_device_list:
            devices.append(
                SoundDevice(
                    device["description"], device["name"], SoundDeviceType.Output
                )
            )
        return devices

    def configure_output_device_index(self, index: int) -> None:
        self._output_device_index = index
        self._output_device_configured = False

    def ensure_output_device_ready(self) -> None:
        if self._output_device_configured:
            return
        try:
            device_id = str(self.get_output_devices()[self._output_device_index].id)
        except IndexError as e:
            error = "Incorrect output device index: " + str(self._output_device_index)
            logging.error(error)
            raise RuntimeError(error) from e
        self.set_output_device(device_id)
        self._output_device_configured = True

    def set_output_device(self, id: str) -> None:
        with _silence_native_audio_stderr():
            self._ensure_player_ready().audio_device = id
        self._output_device_configured = True

    def shuffle(self, enable: bool) -> None:
        if enable:
            self._index_list = [i for i in range(0, len(self.track_list))]
            random.shuffle(self._index_list)
        else:
            del self._index_list

    def register_event_callback(
        self, callback_name: str, callback_func: Callable[[mpv.MpvEvent], None]
    ) -> None:
        self._ensure_player_ready().event_callback(callback_name)(callback_func)

    def log_handler(self, level: str, component: str, message: str) -> None:
        logging.log(self._log_level, "{}: {}: {}".format(level, component, message))

    def _build_player(self):
        mpv = _load_mpv()
        mpv_options = dict(self._mpv_options)
        with _silence_native_audio_stderr():
            try:
                return mpv.MPV(**mpv_options, log_handler=self.log_handler)
            except AttributeError:
                mpv_options.pop("demuxer_max_back_bytes", None)
                return mpv.MPV(**mpv_options, log_handler=self.log_handler)

    def _ensure_player_ready(self):
        if self._player is None:
            self._player = self._build_player()
        if self._run_requested and not self._callbacks_registered:
            self._register_callbacks()
        return self._player

    def _register_callbacks(self) -> None:
        if self._callbacks_registered:
            return
        logging.debug("Registering player callbacks")
        self._player.event_callback("end-file")(self.on_end_file)
        self._player.observe_property("metadata", self.on_metadata_update)
        self._player.observe_property("media-title", self.on_metadata_update)
        self._callbacks_registered = True
        logging.debug("Player callbacks registered")

    def _parse_metadata(self, metadata: Dict[str, Any]) -> str:
        stream_names = ["icy-name"]
        stream_name = None
        title = None
        artist = None
        for i in metadata:
            if i in stream_names:
                stream_name = html.unescape(metadata[i])
            if "title" in i:
                title = html.unescape(metadata[i])
            if "artist" in i:
                artist = html.unescape(metadata[i])
        chunks: List[str] = []
        chunks.append(artist) if artist else ...
        chunks.append(title) if title else ...
        chunks.append(stream_name) if stream_name else ...
        return " - ".join(chunks)

    def _try_autoplay(self) -> bool:
        callback = getattr(self, "autoplay_callback", None)
        if callback is None:
            return False
        current = self.track
        if current is None or current.type == TrackType.Direct:
            return False
        try:
            next_tracks = callback(current) or []
        except Exception as exc:
            logging.warning("Autoplay callback failed: %s", exc)
            return False
        if not next_tracks:
            return False
        self.track_list.extend(next_tracks)
        try:
            self.play_by_index(len(self.track_list) - len(next_tracks))
            self.prefetcher.schedule(
                self.track_list, self.track_index, self._prefetch_mode
            )
            return True
        except Exception as exc:
            logging.warning("Autoplay failed to start next track: %s", exc)
            return False

    def on_end_file(self, event: mpv.MpvEvent) -> None:
        if self.state == State.Playing and self._player.idle_active:
            if self.mode == Mode.SingleTrack or self.track.type == TrackType.Direct:
                self.stop()
            elif self.mode == Mode.RepeatTrack:
                self.play_by_index(self.track_index)
            else:
                try:
                    self.next()
                except errors.NoNextTrackError:
                    if not self._try_autoplay():
                        self.stop()

    def on_metadata_update(self, name: str, value: Any) -> None:
        if self.state == State.Playing and (
            self.track.type == TrackType.Direct or self.track.type == TrackType.Local
        ):
            metadata = self._player.metadata
            try:
                new_name = self._parse_metadata(metadata)
                if not new_name:
                    new_name = html.unescape(self._player.media_title)
            except TypeError:
                new_name = html.unescape(self._player.media_title)
            if self.track.name != new_name and new_name:
                self.track.name = new_name
