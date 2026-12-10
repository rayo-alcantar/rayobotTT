from __future__ import annotations

import json
import os
import pickle
import sqlite3
import threading
from collections import deque
from typing import Any, Deque, Dict, List, Optional, TYPE_CHECKING

from bot import app_vars
from bot.migrators import cache_migrator

if TYPE_CHECKING:
    from bot.player.track import Track


cache_data_type = Dict[str, Any]


class Cache:
    def __init__(self, cache_data: cache_data_type):
        self.cache_version = (
            cache_data["cache_version"]
            if "cache_version" in cache_data
            else CacheManager.version
        )
        self.recents: Deque[Track] = (
            cache_data["recents"]
            if "recents" in cache_data
            else deque(maxlen=app_vars.recents_max_lenth)
        )
        self.favorites: Dict[str, List[Track]] = (
            cache_data["favorites"] if "favorites" in cache_data else {}
        )

    @property
    def data(self):
        return {
            "cache_version": self.cache_version,
            "recents": self.recents,
            "favorites": self.favorites,
        }


class CacheManager:
    version = 1

    def __init__(self, file_name: str) -> None:
        self.file_name = os.path.abspath(file_name)
        self._closed = False
        self._db_lock = threading.RLock()
        self._conn: Optional[sqlite3.Connection] = None
        self._ensure_db_or_migrate()
        self.cache = self._load_cache()

    def _ensure_db_or_migrate(self) -> None:
        if os.path.isfile(self.file_name) and not self._is_sqlite(self.file_name):
            legacy_cache = self._load_pickle(self.file_name)
            legacy_cache = cache_migrator.migrate(self, legacy_cache)
            backup_path = self.file_name + ".bak"
            try:
                os.replace(self.file_name, backup_path)
            except OSError:
                backup_path = None
            self._open_db()
            self._init_db()
            self._write_cache(Cache(legacy_cache))
        else:
            self._open_db()
            self._init_db()

    def _open_db(self) -> None:
        if self._conn is not None:
            return
        try:
            conn = sqlite3.connect(
                self.file_name,
                timeout=0,
                check_same_thread=False,
            )
            conn.execute("PRAGMA locking_mode=EXCLUSIVE")
            conn.execute("SELECT name FROM sqlite_master LIMIT 1").fetchone()
        except sqlite3.OperationalError as exc:
            raise self._to_permission_error(exc)
        self._conn = conn

    def _to_permission_error(self, exc: sqlite3.OperationalError) -> PermissionError:
        message = str(exc).lower()
        if "locked" in message or "busy" in message:
            return PermissionError()
        raise exc

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("Cache database connection is not initialized")
        return self._conn

    def _is_sqlite(self, path: str) -> bool:
        try:
            with open(path, "rb") as f:
                header = f.read(16)
            return header == b"SQLite format 3\0"
        except FileNotFoundError:
            return False

    def _init_db(self) -> None:
        with self._db_lock:
            conn = self._connection()
            conn.execute(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS recents (position INTEGER, payload TEXT)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS favorites (username TEXT, position INTEGER, payload TEXT)"
            )
            conn.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES('cache_version', ?)",
                (str(self.version),),
            )
            conn.commit()

    def close(self) -> None:
        if self._closed:
            return
        with self._db_lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
        self._closed = True

    def save(self) -> None:
        self._write_cache(self.cache)

    def _dump(self, data: cache_data_type) -> None:
        with open(self.file_name, "wb") as f:
            pickle.dump(data, f)

    def _load_pickle(self, path: str) -> cache_data_type:
        with open(path, "rb") as f:
            return pickle.load(f)

    def _load_cache(self) -> Cache:
        with self._db_lock:
            conn = self._connection()
            meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            cache_version = int(meta.get("cache_version", str(self.version)))
            recents: Deque[Track] = deque(maxlen=app_vars.recents_max_lenth)
            for payload, in conn.execute(
                "SELECT payload FROM recents ORDER BY position ASC"
            ):
                track = self._track_from_payload(payload)
                if track:
                    recents.append(track)
            favorites: Dict[str, List[Track]] = {}
            for username, payload in conn.execute(
                "SELECT username, payload FROM favorites ORDER BY position ASC"
            ):
                track = self._track_from_payload(payload)
                if not track:
                    continue
                favorites.setdefault(username, []).append(track)
            return Cache(
                {
                    "cache_version": cache_version,
                    "recents": recents,
                    "favorites": favorites,
                }
            )

    def _write_cache(self, cache: Cache) -> None:
        with self._db_lock:
            conn = self._connection()
            conn.execute("DELETE FROM recents")
            conn.execute("DELETE FROM favorites")
            conn.execute(
                "UPDATE meta SET value=? WHERE key='cache_version'",
                (str(cache.cache_version),),
            )
            for idx, track in enumerate(cache.recents):
                payload = self._track_to_payload(track)
                conn.execute(
                    "INSERT INTO recents(position, payload) VALUES(?, ?)",
                    (idx, payload),
                )
            for username, tracks in cache.favorites.items():
                for idx, track in enumerate(tracks):
                    payload = self._track_to_payload(track)
                    conn.execute(
                        "INSERT INTO favorites(username, position, payload) VALUES(?, ?, ?)",
                        (username, idx, payload),
                    )
            conn.commit()

    def _track_to_payload(self, track: Track) -> str:
        extra_info = self._sanitize_extra_info(track)
        url = track.__dict__.get("_source_url") or track.__dict__.get("_url", getattr(track, "url", ""))
        name = track.__dict__.get("_name", getattr(track, "name", ""))
        data = {
            "service": getattr(track, "service", ""),
            "url": url,
            "name": name,
            "format": getattr(track, "format", ""),
            "type": getattr(track, "type", None).name if getattr(track, "type", None) else None,
            "extra_info": extra_info,
        }
        return json.dumps(data, ensure_ascii=False)

    def _sanitize_extra_info(self, track: Track) -> Optional[Dict[str, Any]]:
        info = getattr(track, "extra_info", None)
        service = getattr(track, "service", "")
        if not info or not isinstance(info, dict):
            return None
        if service == "yam" and "track_id" in info:
            return {"track_id": info.get("track_id")}
        if service == "vk":
            return {
                "owner_id": info.get("owner_id"),
                "audio_id": info.get("audio_id"),
                "access_key": info.get("access_key"),
            }
        return None

    def _track_from_payload(self, payload: str) -> Optional[Track]:
        try:
            from bot.player.enums import TrackType
            from bot.player.track import Track

            data = json.loads(payload)
            service = data.get("service", "")
            url = data.get("url", "")
            name = data.get("name", "")
            fmt = data.get("format", "")
            extra_info = data.get("extra_info")
            t = data.get("type")
            track_type = TrackType[t] if t in TrackType.__members__ else TrackType.Default
            if not service and not url and not extra_info:
                return None
            return Track(
                service=service,
                url=url,
                name=name,
                format=fmt,
                extra_info=extra_info,
                type=track_type,
            )
        except Exception:
            return None


class NoopCacheManager:
    def __init__(self) -> None:
        self.cache = Cache({})

    def save(self) -> None:
        return

    def close(self) -> None:
        return
