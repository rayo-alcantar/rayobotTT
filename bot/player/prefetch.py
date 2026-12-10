from __future__ import annotations

import time
from contextlib import suppress
from queue import Empty, Queue
from threading import Event, Lock, Thread
from typing import List, Optional, Tuple

from bot.player.enums import TrackType
from bot.player.track import Track


class Prefetcher:
    def __init__(self) -> None:
        self._queue: Queue[Tuple[Optional[int], Optional[Track]]] = Queue()
        self._lock = Lock()
        self._stop_event = Event()
        self._generation = 0
        self._queued_track_ids: set[int] = set()
        self._inflight_track_ids: set[int] = set()
        self._threads: List[Thread] = []
        max_workers = 1
        for i in range(max_workers):
            thread = Thread(target=self._run, daemon=True, name=f"PrefetchWorker-{i+1}")
            thread.start()
            self._threads.append(thread)

    def schedule(self, tracks: List[Track], start_index: int, mode: str) -> None:
        limit = self._prefetch_limit(len(tracks), mode)
        start = min(max(start_index + 1, 0), len(tracks))
        end = min(start + limit, len(tracks))
        for i in range(start, end):
            self._enqueue(tracks[i])

    def top_up(self, tracks: List[Track], current_index: int, mode: str) -> None:
        limit = self._prefetch_limit(len(tracks), mode)
        start = current_index + 1
        end = min(start + max(3, limit // 2), len(tracks))
        for i in range(start, end):
            self._enqueue(tracks[i])

    def clear(self) -> None:
        with self._lock:
            self._generation += 1
            self._queued_track_ids.clear()
        while True:
            try:
                self._queue.get_nowait()
                self._queue.task_done()
            except Empty:
                break

    def _enqueue(self, track: Track) -> None:
        if (
            self._stop_event.is_set()
            or track.type != TrackType.Dynamic
            or getattr(track, "_is_fetched", False)
        ):
            return
        with self._lock:
            generation = self._generation
            track_id = id(track)
            if (
                track_id in self._queued_track_ids
                or track_id in self._inflight_track_ids
            ):
                return
            self._queued_track_ids.add(track_id)
        self._queue.put((generation, track))

    def _prefetch_limit(self, total: int, mode: str) -> int:
        if total <= 0:
            return 0
        return min(max(2, (total + 3) // 4), 5)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            generation, track = self._queue.get()
            track_id: Optional[int] = None
            try:
                if generation is None or track is None:
                    continue
                with self._lock:
                    track_id = id(track)
                    self._queued_track_ids.discard(track_id)
                    self._inflight_track_ids.add(track_id)
                    if generation != self._generation:
                        continue
                with suppress(Exception):
                    _ = track.url
                with self._lock:
                    if generation != self._generation:
                        track._is_fetched = False
            finally:
                if track_id is not None:
                    with self._lock:
                        self._inflight_track_ids.discard(track_id)
                self._queue.task_done()
            if not self._stop_event.is_set():
                time.sleep(0.3)

    def close(self) -> None:
        self._stop_event.set()
        for _ in self._threads:
            self._queue.put((None, None))
        for thread in self._threads:
            thread.join(timeout=1.0)
