from __future__ import annotations
import asyncio
from collections import OrderedDict
import logging
import os
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from bot import Bot
    from bot.player.track import Track

from py_yt import VideosSearch
from yt_dlp import YoutubeDL
from yt_dlp.downloader import get_suitable_downloader

from bot import errors
from bot.config.models import YtModel
from bot.player.enums import TrackType
from bot.services import Service as _Service

DEFAULT_PLAYER_CLIENTS = ["default"]

_loop = asyncio.new_event_loop()


class YtService(_Service):
    def __init__(self, bot: Bot, config: YtModel):
        self.bot = bot
        self.config = config
        self.name = "yt"
        self.hostnames = []
        self.is_enabled = self.config.enabled
        self.error_message = ""
        self.warning_message = ""
        self.help = ""
        self.hidden = False

        self._last_search = 0.0
        self._search_interval = 1.0
        self._search_results_cache: OrderedDict[str, tuple[float, List[Track]]] = (
            OrderedDict()
        )
        self._track_cache: OrderedDict[str, tuple[float, Track]] = OrderedDict()
        self._cache_timeout = 300
        self._max_search_cache_entries = 50
        self._max_track_cache_entries = 200

    def initialize(self):
        has_cookiefile = bool(self.config.cookiefile_path and os.path.isfile(self.config.cookiefile_path))
        pot_provider_url = (
            os.environ.get("RAYOBOT_YTDLP_POT_PROVIDER_URL")
            or os.environ.get("TTMEDIABOT_YTDLP_POT_PROVIDER_URL")
            or ""
        ).strip()
        player_clients = ["mweb"] if (pot_provider_url and not has_cookiefile) else DEFAULT_PLAYER_CLIENTS
        extractor_args: Dict[str, Dict[str, List[str]]] = {
            "youtube": {
                "player_client": player_clients,
            }
        }
        if pot_provider_url:
            extractor_args["youtubepot-bgutilhttp"] = {
                "base_url": [pot_provider_url.rstrip("/")]
            }
        self._ydl_config = {
            "skip_download": True,
            "format": "m4a/bestaudio/best[protocol!=m3u8_native]/best",
            "socket_timeout": 5,
            "logger": logging.getLogger("root"),
            "extractor_args": extractor_args,
        }

        if has_cookiefile:
            self._ydl_config |= {"cookiefile": self.config.cookiefile_path}

    def download(self, track: "Track", file_path: str) -> None:
        info = track.extra_info
        if not info:
            super().download(track, file_path)
            return
        try:
            with YoutubeDL(self._ydl_config) as ydl:
                dl = get_suitable_downloader(info)(ydl, self._ydl_config)
                dl.download(file_path, info)
        except Exception as exc:
            logging.error("Download error: %s", exc, exc_info=True)
            raise errors.ServiceError("Download failed")

    def get(
        self,
        url: str,
        extra_info: Optional[Dict[str, Any]] = None,
        process: bool = False,
    ) -> List["Track"]:
        from bot.player.track import Track

        input_url = url
        if not (url or extra_info):
            raise errors.InvalidArgumentError()

        cache_key = url
        if not cache_key and extra_info:
            cache_key = (
                extra_info.get("webpage_url")
                or extra_info.get("original_url")
                or extra_info.get("url")
                or extra_info.get("id")
                or ""
            )

        self._prune_caches()
        if cache_key and cache_key in self._track_cache and not process:
            cache_time, track = self._track_cache.pop(cache_key)
            if time.time() - cache_time < self._cache_timeout:
                self._track_cache[cache_key] = (cache_time, track)
                return [track.get_raw()]

        try:
            with YoutubeDL(self._ydl_config) as ydl:
                if process:
                    if extra_info:
                        info = extra_info
                        if (
                            not info.get("_type")
                            and not info.get("ie_key")
                            and not info.get("url")
                        ):
                            target = info.get("webpage_url") or url
                            if not target:
                                raise errors.ServiceError("No URL to process")
                            info = ydl.extract_info(target, process=False)
                    else:
                        info = ydl.extract_info(url, process=False)
                else:
                    info = (
                        extra_info
                        if extra_info
                        else ydl.extract_info(url, process=False)
                    )

                info_type = info.get("_type")
                if info_type == "url" and not info.get("ie_key"):
                    next_url = info.get("url")
                    if next_url and next_url != url:
                        return self.get(next_url, process=process)
                    if not next_url:
                        raise errors.ServiceError()
                elif info_type == "playlist":
                    tracks: List[Track] = []
                    for entry in info["entries"]:
                        data = self.get("", extra_info=entry, process=False)
                        tracks.extend(data)
                    return tracks

                if not process:
                    track_url = (
                        info.get("webpage_url")
                        or info.get("original_url")
                        or info.get("url")
                        or url
                    )
                    track = Track(
                        service=self.name,
                        url=track_url,
                        name=info.get("title", ""),
                        extra_info=info,
                        format=info.get("ext", ""),
                        type=TrackType.Dynamic,
                    )
                    if cache_key:
                        self._remember_track(cache_key, track.get_raw())
                    return [track]

                stream = ydl.process_ie_result(info, download=False)
                stream_url = stream.get("url")
                stream_fmt = stream.get("ext")
                if not stream_url:
                    for candidate in stream.get("formats") or []:
                        candidate_url = candidate.get("url")
                        if candidate_url:
                            stream_url = candidate_url
                            stream_fmt = candidate.get("ext") or candidate.get(
                                "container"
                            )
                            break
                if not stream_url:
                    raise errors.ServiceError("No URL found in stream info")

                title = stream.get("title", "")
                if stream.get("uploader"):
                    title = (
                        f"{title} - {stream['uploader']}"
                        if title
                        else stream["uploader"]
                    )
                track_type = (
                    TrackType.Live if stream.get("is_live") else TrackType.Default
                )

                if "webpage_url" in info:
                    stream["webpage_url"] = info["webpage_url"]
                elif input_url:
                    stream["webpage_url"] = input_url

                track = Track(
                    service=self.name,
                    url=stream_url,
                    name=title,
                    format=stream_fmt or stream.get("ext", "") or "m4a",
                    type=track_type,
                    extra_info=stream,
                )
                if cache_key:
                    self._remember_track(cache_key, track.get_raw())
                return [track]
        except errors.InvalidArgumentError:
            raise
        except errors.ServiceError:
            raise
        except Exception as exc:
            logging.error("Error getting track info: %s", exc, exc_info=True)
            raise errors.ServiceError(f"Failed to get track info: {exc}")

    def search(self, query: str) -> List["Track"]:
        from bot.player.track import Track

        if not query:
            raise errors.InvalidArgumentError()

        current_time = time.time()
        self._prune_caches()
        if query in self._search_results_cache:
            cache_time, results = self._search_results_cache.pop(query)
            if current_time - cache_time < self._cache_timeout:
                self._search_results_cache[query] = (cache_time, results)
                return [track.get_raw() for track in results]

        time_since_last = current_time - self._last_search
        if time_since_last < self._search_interval:
            time.sleep(self._search_interval - time_since_last)

        try:

            async def _do_search():
                vs = VideosSearch(query, limit=40)
                return await vs.next()

            result = _loop.run_until_complete(_do_search())
            entries = result.get("result") or []
            if not entries:
                raise errors.NothingFoundError("")

            tracks: List[Track] = []
            for video in entries:
                if not video:
                    continue
                url = video.get("link")
                if not url:
                    continue
                title = video.get("title", "")
                track = Track(
                    service=self.name,
                    url=url,
                    name=title,
                    type=TrackType.Dynamic,
                    extra_info={"webpage_url": url, "title": title},
                )
                tracks.append(track)
                self._remember_track(url, track.get_raw(), timestamp=current_time)

            self._remember_search_results(
                query, [track.get_raw() for track in tracks], current_time
            )
            self._last_search = time.time()

            if tracks:
                return tracks
            raise errors.NothingFoundError("")

        except errors.NothingFoundError:
            raise
        except Exception as exc:
            logging.error("Search error: %s", exc, exc_info=True)
            raise errors.ServiceError(f"Search failed: {exc}")

    def _prune_caches(self) -> None:
        now = time.time()
        self._prune_cache(self._track_cache, self._max_track_cache_entries, now)
        self._prune_cache(
            self._search_results_cache, self._max_search_cache_entries, now
        )

    def _prune_cache(self, cache: OrderedDict, max_entries: int, now: float) -> None:
        expired_keys = [
            key
            for key, (timestamp, _) in cache.items()
            if now - timestamp >= self._cache_timeout
        ]
        for key in expired_keys:
            cache.pop(key, None)
        while len(cache) > max_entries:
            cache.popitem(last=False)

    def _remember_track(
        self, key: str, track: "Track", timestamp: Optional[float] = None
    ) -> None:
        if not key:
            return
        self._track_cache.pop(key, None)
        self._track_cache[key] = (
            timestamp if timestamp is not None else time.time(),
            track,
        )
        self._prune_caches()

    def _remember_search_results(
        self, query: str, results: List["Track"], timestamp: Optional[float] = None
    ) -> None:
        self._search_results_cache.pop(query, None)
        self._search_results_cache[query] = (
            timestamp if timestamp is not None else time.time(),
            results,
        )
        self._prune_caches()
