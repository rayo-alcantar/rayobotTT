from __future__ import annotations
import os
import tempfile
import threading
import time
from typing import TYPE_CHECKING

from bot.player.track import Track
from bot.player.enums import TrackType
from bot.TeamTalk.structs import ErrorType, User

if TYPE_CHECKING:
    from bot import Bot


class Uploader:
    def __init__(self, bot: Bot):
        self.config = bot.config
        self.ttclient = bot.ttclient
        self.translator = bot.translator

    def __call__(self, track: Track, user: User) -> None:
        thread = threading.Thread(
            target=self.run,
            daemon=True,
            args=(
                track,
                user,
            ),
        )
        thread.start()

    def _check_channel_space(self, channel_id: int, file_size: int = 0) -> tuple[bool, int, int]:
        tt = getattr(self.ttclient, "tt", None)
        if tt is None:
            return True, 0, 0
        try:
            ch = tt.getChannel(channel_id)
            raw_quota = getattr(ch, "nDiskQuota", None)
            if isinstance(raw_quota, bool) or not isinstance(raw_quota, (int, float)):
                return True, 0, 0
            quota = max(0, int(raw_quota))
            raw_files = tt.getChannelFiles(channel_id)
            used = 0
            if isinstance(raw_files, (list, tuple)):
                for item in raw_files:
                    sz = getattr(item, "nFileSize", 0)
                    if isinstance(sz, (int, float)) and not isinstance(sz, bool):
                        used += max(0, int(sz))
            free = max(0, quota - used)
            if quota <= 0 or free <= 0 or (file_size > 0 and file_size > free):
                return False, free, quota
            return True, free, quota
        except Exception:
            return True, 0, 0

    def run(self, track: Track, user: User) -> None:
        error_exit = False
        temp_dir = None
        channel_id = self.ttclient.channel.id
        ok_space, free_bytes, quota_bytes = self._check_channel_space(channel_id)
        if not ok_space:
            self.ttclient.send_message(
                self.translator.translate("Error: {}").format(
                    f"Insufficient channel storage space (free={round(free_bytes / (1024 * 1024), 2)} MB, quota={round(quota_bytes / (1024 * 1024), 2)} MB)"
                ),
                user,
            )
            return
        if track.type == TrackType.Default:
            temp_dir = tempfile.TemporaryDirectory()
            file_path = track.download(temp_dir.name)
        else:
            file_path = track.url
        file_size = os.path.getsize(file_path) if os.path.isfile(file_path) else 0
        ok_after, free_after, quota_after = self._check_channel_space(channel_id, file_size)
        if not ok_after:
            if temp_dir is not None:
                temp_dir.cleanup()
            self.ttclient.send_message(
                self.translator.translate("Error: {}").format(
                    f"File ({round(file_size / (1024 * 1024), 2)} MB) exceeds free channel space ({round(free_after / (1024 * 1024), 2)} MB / {round(quota_after / (1024 * 1024), 2)} MB)"
                ),
                user,
            )
            return
        command_id = self.ttclient.send_file(channel_id, file_path)
        file_name = os.path.basename(file_path)
        file, error = self.ttclient.wait_for_upload_result(
            command_id, file_name, timeout=30.0
        )
        if error and error.type == ErrorType.MaxDiskusageExceeded:
            self.ttclient.send_message(
                self.translator.translate("Error: {}").format(
                    "Max diskusage exceeded"
                ),
                user,
            )
            error_exit = True
        if temp_dir is not None:
            temp_dir.cleanup()
        if error_exit:
            return
        if file is None:
            self.ttclient.send_message(
                self.translator.translate("Error: upload timed out"),
                user,
            )
            return
        if self.config.general.delete_uploaded_files_after > 0:
            timeout = self.config.general.delete_uploaded_files_after
        else:
            return
        time.sleep(timeout)
        self.ttclient.delete_file(file.channel.id, file.id)
