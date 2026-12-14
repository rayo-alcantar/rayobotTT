from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional

from yt_dlp import YoutubeDL

from bot import utils


class InsufficientSpaceError(Exception):
    """Raised when a track exceeds available TeamTalk channel disk quota."""

    def __init__(self, required_bytes: int, available_bytes: int, title: str = "") -> None:
        self.required_bytes = int(required_bytes)
        self.available_bytes = int(available_bytes)
        self.title = title
        req_mb = round(self.required_bytes / (1024 * 1024), 2)
        avail_mb = round(self.available_bytes / (1024 * 1024), 2)
        label = f"'{title}' " if title else ""
        super().__init__(
            f"Track {label}requires ~{req_mb} MB, but only {avail_mb} MB is free in the channel."
        )


def build_ytdlp_download_options(
    output_dir: str,
    cookiefile_path: str = "",
    audio_format: str = "m4a",
) -> Dict[str, Any]:
    """Build yt-dlp options matching RayoBotTT's cookie-less PO Token setup."""
    fmt = (audio_format or "m4a").strip().lower()
    has_cookiefile = bool(cookiefile_path and os.path.isfile(cookiefile_path))
    pot_provider_url = (
        os.environ.get("RAYOBOT_YTDLP_POT_PROVIDER_URL")
        or os.environ.get("TTMEDIABOT_YTDLP_POT_PROVIDER_URL")
        or ""
    ).strip()
    player_clients = ["mweb"] if (pot_provider_url and not has_cookiefile) else ["default"]
    extractor_args: Dict[str, Dict[str, List[str]]] = {
        "youtube": {
            "player_client": player_clients,
        }
    }
    if pot_provider_url:
        extractor_args["youtubepot-bgutilhttp"] = {
            "base_url": [pot_provider_url.rstrip("/")]
        }

    ydl_format = (
        "bestaudio[ext=m4a]/bestaudio/best[protocol!=m3u8_native]/best"
        if fmt == "m4a"
        else "bestaudio/best[protocol!=m3u8_native]/best"
    )
    opts: Dict[str, Any] = {
        "format": ydl_format,
        "outtmpl": os.path.join(output_dir, "%(title).120s.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 15,
        "restrictfilenames": False,
        "logger": logging.getLogger("root"),
        "extractor_args": extractor_args,
    }
    if fmt == "mp3":
        opts["postprocessors"] = [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }
        ]
    if has_cookiefile:
        opts["cookiefile"] = cookiefile_path
    return opts


def _unwrap_info(info: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not info:
        raise ValueError("No media information found.")
    entries = info.get("entries")
    if entries is not None:
        entry_list = [e for e in entries if e]
        if not entry_list:
            raise ValueError("No matching results found.")
        return entry_list[0]
    return info


def _estimate_size_bytes(info: Dict[str, Any]) -> int:
    for key in ("filesize", "filesize_approx"):
        val = info.get(key)
        if val:
            try:
                return int(val)
            except (TypeError, ValueError):
                pass
    req_fmts = info.get("requested_formats") or []
    total = 0
    for f in req_fmts:
        if isinstance(f, dict):
            val = f.get("filesize") or f.get("filesize_approx") or 0
            try:
                total += int(val)
            except (TypeError, ValueError):
                pass
    return total


def _resolve_downloaded_file(
    output_dir: str,
    downloaded_info: Dict[str, Any],
    preferred_stem: str,
    requested_format: str,
) -> str:
    req_downloads = downloaded_info.get("requested_downloads") or []
    for item in req_downloads:
        if isinstance(item, dict):
            fp = item.get("filepath")
            if fp and os.path.isfile(fp):
                return fp

    if requested_format == "mp3":
        mp3_candidate = os.path.join(output_dir, f"{preferred_stem}.mp3")
        if os.path.isfile(mp3_candidate):
            return mp3_candidate

    candidates = [
        os.path.join(output_dir, fn)
        for fn in os.listdir(output_dir)
        if os.path.isfile(os.path.join(output_dir, fn))
        and not fn.endswith((".part", ".ytdl"))
    ]
    if not candidates:
        raise FileNotFoundError("Downloaded audio file was not created on disk.")
    candidates.sort(key=lambda p: os.path.getsize(p), reverse=True)
    return candidates[0]


def download_audio_ytdlp(
    query_or_url: str,
    output_dir: str,
    cookiefile_path: str = "",
    audio_format: str = "m4a",
    max_filesize_bytes: Optional[int] = None,
) -> Dict[str, Any]:
    """Probe and download an audio track via yt-dlp with optional size enforcement."""
    raw_query = (query_or_url or "").strip()
    if not raw_query:
        raise ValueError("Missing song query or URL.")

    fmt = (audio_format or "m4a").strip().lower()
    if fmt not in ("m4a", "mp3", "best"):
        raise ValueError("audio_format must be 'm4a', 'mp3', or 'best'.")

    os.makedirs(output_dir, exist_ok=True)
    is_url = raw_query.lower().startswith(("http://", "https://"))
    target = raw_query if is_url else f"ytsearch1:{raw_query}"

    probe_opts = build_ytdlp_download_options(
        output_dir=output_dir,
        cookiefile_path=cookiefile_path,
        audio_format=fmt,
    )
    with YoutubeDL(probe_opts) as ydl:
        raw_info = ydl.extract_info(target, download=False)
    info = _unwrap_info(raw_info)

    if info.get("is_live"):
        raise ValueError("Live streams cannot be downloaded.")

    title = str(info.get("title") or "track").strip() or "track"
    source_url = str(
        info.get("webpage_url") or info.get("original_url") or (raw_query if is_url else "")
    ).strip()

    est_bytes = _estimate_size_bytes(info)
    if max_filesize_bytes is not None and est_bytes > 0 and est_bytes > max_filesize_bytes:
        raise InsufficientSpaceError(
            required_bytes=est_bytes,
            available_bytes=max_filesize_bytes,
            title=title,
        )

    safe_stem = utils.clean_file_name(title)[:120].strip() or "track"
    dl_opts = build_ytdlp_download_options(
        output_dir=output_dir,
        cookiefile_path=cookiefile_path,
        audio_format=fmt,
    )
    dl_opts["outtmpl"] = os.path.join(output_dir, f"{safe_stem}.%(ext)s")

    dl_target = source_url or target
    with YoutubeDL(dl_opts) as ydl:
        downloaded_raw = ydl.extract_info(dl_target, download=True)
    downloaded_info = _unwrap_info(downloaded_raw)

    final_path = _resolve_downloaded_file(output_dir, downloaded_info, safe_stem, fmt)
    size_bytes = os.path.getsize(final_path)

    if max_filesize_bytes is not None and size_bytes > max_filesize_bytes:
        try:
            os.remove(final_path)
        except OSError:
            pass
        raise InsufficientSpaceError(
            required_bytes=size_bytes,
            available_bytes=max_filesize_bytes,
            title=title,
        )

    ext = os.path.splitext(final_path)[1].lstrip(".").lower()
    return {
        "file_path": final_path,
        "file_name": os.path.basename(final_path),
        "title": title,
        "size_bytes": size_bytes,
        "ext": ext,
        "url": source_url,
    }
