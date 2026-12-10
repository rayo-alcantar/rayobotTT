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

    def run(self, track: Track, user: User) -> None:
        error_exit = False
        temp_dir = None
        if track.type == TrackType.Default:
            temp_dir = tempfile.TemporaryDirectory()
            file_path = track.download(temp_dir.name)
        else:
            file_path = track.url
        command_id = self.ttclient.send_file(self.ttclient.channel.id, file_path)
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
