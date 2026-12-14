from __future__ import annotations

import logging
import os
import re
import sys
import threading
import time
from queue import Empty, Queue
from typing import TYPE_CHECKING, AnyStr, List, Optional, Union

from bot import app_vars
from bot.sound_devices import SoundDevice, SoundDeviceType

if sys.platform == "win32":
    if sys.version_info.major == 3 and sys.version_info.minor >= 8:
        os.add_dll_directory(app_vars.directory)
        dll_dir = os.path.join(app_vars.directory, "TeamTalk_DLL")
        if os.path.isdir(dll_dir):
            os.add_dll_directory(dll_dir)
    else:
        os.chdir(app_vars.directory)

from bot.TeamTalk.structs import (
    Channel,
    ChannelType,
    Error,
    ErrorType,
    Event,
    EventType,
    File,
    Flags,
    Message,
    MessageType,
    State,
    User,
    UserAccount,
    UserRight,
    UserState,
    UserStatusMode,
    UserType,
    TeamTalkPy,
    _silence_native_stderr,
)
from bot.TeamTalk.thread import TeamTalkThread

re_line_endings = re.compile("[\\r\\n]")

if TYPE_CHECKING:
    from bot import Bot


def _str(data: AnyStr) -> AnyStr:
    if isinstance(data, str):
        if os.supports_bytes_environ:
            return bytes(data, "utf-8")
        return data
    return str(data, "utf-8")


def split(text: str, max_length: int = app_vars.max_message_length) -> List[str]:
    if len(text) <= max_length:
        lines = [text]
    else:
        lines = [""]
        for line in text.split("\n"):
            if len(line) <= max_length:
                if len(lines[-1]) > 0 and len(lines[-1]) + len(line) + 1 <= max_length:
                    lines[-1] += "\n" + line
                elif len(lines) == 1 and len(lines[0]) == 0:
                    lines[0] = line
                else:
                    lines.append(line)
            else:
                words = [""]
                for word in line.split(" "):
                    if len(word) <= max_length:
                        if (
                            len(words[-1]) > 0
                            and len(words[-1]) + len(word) + 1 <= max_length
                        ):
                            words[-1] += " " + word
                        elif len(words) == 1 and len(words[0]) == 0:
                            words[0] = word
                        else:
                            words.append(word)
                    else:
                        chunk = word
                        for _ in range(0, int(len(chunk) / max_length) + 1):
                            words.append(chunk[0:max_length])
                            chunk = chunk[max_length::]
                lines += words
    return lines


class TeamTalk:
    def __init__(self, bot: Bot) -> None:
        self.config = bot.config.teamtalk
        self.translator = bot.translator
        TeamTalkPy.setLicense(
            _str(self.config.license_name), _str(self.config.license_key)
        )
        with _silence_native_stderr():
            self.tt = TeamTalkPy.TeamTalk()
        self.state = State.NOT_CONNECTED
        self.is_voice_transmission_enabled = False
        self.nickname = self.config.nickname
        self.gender = UserStatusMode.__members__[self.config.gender.upper()]
        self.status = self.default_status
        self.errors_queue: Queue[Error] = Queue()
        self.event_success_queue: Queue[Event] = Queue()
        self.message_queue: Queue[Message] = Queue()
        self.myself_event_queue: Queue[Event] = Queue()
        self.uploaded_files_queue: Queue[File] = Queue()
        self.thread = TeamTalkThread(bot, self)
        self.reconnect = False
        self.reconnect_attempt = 0
        self.user_account: UserAccount
        self._text_message_buffer: dict[
            tuple[int, int], List[TeamTalkPy.TextMessage]
        ] = {}
        self._buffer_lock = threading.Lock()
        self._buffer_ttl_seconds = 30.0
        self._buffer_timestamps: dict[tuple[int, int], float] = {}
        self._preferred_input_device_index: Optional[int] = (
            bot.config.sound_devices.input_device
        )
        self._preferred_input_device_id: Optional[int] = None
        self._input_device_initialized = False

    def initialize(self) -> None:
        logging.debug("Initializing TeamTalk")
        self.thread.start()
        self.connect()
        logging.debug("TeamTalk initialized")

    def close(self) -> None:
        logging.debug("Closing teamtalk")
        self.disable_voice_transmission()
        self.close_input_device()
        self.thread.close()
        self.disconnect()
        self.state = State.NOT_CONNECTED
        self.tt.closeTeamTalk()
        self.thread.join(timeout=2.0)
        logging.debug("Teamtalk closed")

    def wait_for_command_success(
        self, command_id: int, timeout: float = 10.0
    ) -> Optional[Event]:
        result = self.wait_for_command_result(command_id, timeout=timeout)
        if isinstance(result, Event):
            return result
        return None

    def wait_for_command_error(
        self, command_id: int, timeout: float = 10.0
    ) -> Optional[Error]:
        result = self.wait_for_command_result(command_id, timeout=timeout)
        if isinstance(result, Error):
            return result
        return None

    def wait_for_uploaded_file(
        self, file_name: str, timeout: float = 30.0
    ) -> Optional[File]:
        return self._wait_for_queue_item(
            self.uploaded_files_queue,
            lambda file: file.name == file_name,
            timeout=timeout,
        )

    def wait_for_command_result(
        self, command_id: int, timeout: float = 10.0
    ) -> Optional[Union[Event, Error]]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            error = self._wait_for_queue_item(
                self.errors_queue,
                lambda item: item.command_id == command_id,
                timeout=0.05,
            )
            if error is not None:
                return error
            success = self._wait_for_queue_item(
                self.event_success_queue,
                lambda item: item.source == command_id,
                timeout=0.05,
            )
            if success is not None:
                return success
        return None

    def wait_for_upload_result(
        self, command_id: int, file_name: str, timeout: float = 30.0
    ) -> tuple[Optional[File], Optional[Error]]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            error = self._wait_for_queue_item(
                self.errors_queue,
                lambda item: item.command_id == command_id,
                timeout=0.05,
            )
            if error is not None:
                return None, error
            file = self._wait_for_queue_item(
                self.uploaded_files_queue,
                lambda item: item.name == file_name,
                timeout=0.1,
            )
            if file is not None:
                return file, None
        return None, None

    def _wait_for_queue_item(self, queue: Queue, matcher, timeout: float):
        deadline = time.monotonic() + timeout
        pending = []
        match = None
        try:
            while time.monotonic() < deadline and match is None:
                remaining = max(0.05, deadline - time.monotonic())
                try:
                    item = queue.get(timeout=min(0.5, remaining))
                except Empty:
                    continue
                if matcher(item):
                    match = item
                else:
                    pending.append(item)
        finally:
            for item in pending:
                queue.put(item)
        return match

    def connect(self) -> None:
        self.state = State.CONNECTING
        self.tt.connect(
            _str(self.config.hostname),
            self.config.tcp_port,
            self.config.udp_port,
            0,
            0,
            self.config.encrypted,
        )

    def disconnect(self) -> None:
        self.tt.disconnect()
        self.state = State.NOT_CONNECTED

    def login(self) -> None:
        self.tt.doLogin(
            _str(self.config.nickname),
            _str(self.config.username),
            _str(self.config.password),
            _str(app_vars.client_name),
        )

    def join(self) -> None:
        if isinstance(self.config.channel, int):
            channel_id = int(self.config.channel)
        else:
            channel_id = self.tt.getChannelIDFromPath(_str(self.config.channel))
            if channel_id == 0:
                channel_id = 1
        self.tt.doJoinChannelByID(channel_id, _str(self.config.channel_password))

    @property
    def default_status(self) -> str:
        if self.config.status:
            return self.config.status
        return self.translator.translate('Send "h" for help')

    def send_message(
        self, text: str, user: Optional[User] = None, type: int = 1
    ) -> None:
        msg_type = {
            1: TeamTalkPy.TextMsgType.MSGTYPE_USER,
            2: TeamTalkPy.TextMsgType.MSGTYPE_CHANNEL,
            3: TeamTalkPy.TextMsgType.MSGTYPE_BROADCAST,
            4: TeamTalkPy.TextMsgType.MSGTYPE_CUSTOM,
        }.get(type, TeamTalkPy.TextMsgType.MSGTYPE_USER)
        to_user_id = 0
        channel_id = 0
        if msg_type == TeamTalkPy.TextMsgType.MSGTYPE_USER:
            if isinstance(user, int):
                to_user_id = user
            elif user:
                to_user_id = user.id
        elif msg_type == TeamTalkPy.TextMsgType.MSGTYPE_CHANNEL:
            channel_id = self.tt.getMyChannelID()
        messages = TeamTalkPy.buildTextMessage(
            text,
            msg_type,
            nToUserID=to_user_id,
            nChannelID=channel_id,
            nFromUserID=self.tt.getMyUserID(),
        )
        for message in messages:
            self.tt.doTextMessage(message)

    def send_file(self, channel: Union[int, str], file_path: str):
        if isinstance(channel, int):
            channel_id = channel
        else:
            channel_id = self.tt.getChannelIDFromPath(_str(channel))
            if channel_id == 0:
                raise ValueError()
        return self.tt.doSendFile(channel_id, _str(file_path))

    def delete_file(self, channel: Union[int, str], file_id: int) -> int:
        if isinstance(channel, int):
            channel_id = channel
        else:
            channel_id = self.tt.getChannelIDFromPath(_str(channel))
            if channel_id == 0 or file_id == 0:
                raise ValueError()
        return self.tt.doDeleteFile(channel_id, file_id)

    def join_channel(self, channel: Union[str, int], password: str) -> int:
        if isinstance(channel, int):
            channel_id = channel
        else:
            channel_id = self.tt.getChannelIDFromPath(_str(channel))
            if channel_id == 0:
                raise ValueError()
        return self.tt.doJoinChannelByID(channel_id, _str(password))

    def change_nickname(self, nickname: str) -> None:
        self.tt.doChangeNickname(_str(nickname))

    def change_status_text(self, text: str) -> None:
        if text:
            self.status = split(text)[0]
        else:
            self.status = split(self.default_status)[0]
        self.tt.doChangeStatus(self.gender.value, _str(self.status))

    def change_gender(self, gender: str) -> None:
        self.gender = UserStatusMode.__members__[gender.upper()]
        self.tt.doChangeStatus(self.gender.value, _str(self.status))

    def get_channel(self, channel_id: int) -> Channel:
        channel = self.tt.getChannel(channel_id)
        return self.get_channel_from_obj(channel)

    def get_channel_from_obj(self, obj: TeamTalkPy.Channel) -> Channel:
        try:
            return Channel(
                obj.nChannelID,
                obj.szName,
                obj.szTopic,
                obj.nMaxUsers,
                ChannelType(obj.uChannelType),
            )
        except ValueError:
            return Channel(0, "", "", 0, ChannelType.Default)

    @property
    def flags(self) -> Flags:
        return Flags(self.tt.getFlags())

    def get_error(self, error_no: int, cmdid: int) -> Error:
        try:
            error_type = ErrorType(error_no)
        except ValueError:
            error_type = ErrorType(0)
        return Error(_str(self.tt.getErrorMessage(error_no)), error_type, cmdid)

    def get_message(self, msg: TeamTalkPy.TextMessage) -> Optional[Message]:
        try:
            self._prune_text_message_buffer()
            key = (msg.nFromUserID, msg.nMsgType)
            if getattr(msg, "bMore", False):
                with self._buffer_lock:
                    self._text_message_buffer.setdefault(key, []).append(msg)
                    self._buffer_timestamps[key] = time.monotonic()
                return None
            with self._buffer_lock:
                buffered = self._text_message_buffer.pop(key, [])
                self._buffer_timestamps.pop(key, None)
            if buffered:
                text = TeamTalkPy.rebuildTextMessage(buffered + [msg])
                base_msg = buffered[-1]
            else:
                text = msg.szMessage
                base_msg = msg
            if isinstance(text, (bytes, bytearray)):
                text = text.decode("utf-8", errors="ignore")
            normalized_text = str(text).replace("\r\n", "\n").replace("\r", "\n")
            return Message(
                normalized_text,
                self.get_user(base_msg.nFromUserID),
                self.get_channel(base_msg.nChannelID),
                MessageType(base_msg.nMsgType),
            )
        except ValueError:
            return Message("", self.get_user(1), self.get_channel(1), MessageType.User)

    def _prune_text_message_buffer(self) -> None:
        now = time.monotonic()
        with self._buffer_lock:
            expired_keys = [
                key
                for key, timestamp in self._buffer_timestamps.items()
                if now - timestamp > self._buffer_ttl_seconds
            ]
            for key in expired_keys:
                self._text_message_buffer.pop(key, None)
                self._buffer_timestamps.pop(key, None)

    def get_file(self, file: TeamTalkPy.RemoteFile) -> File:
        return File(
            file.nFileID,
            _str(file.szFileName),
            self.get_channel(file.nChannelID),
            file.nFileSize,
            _str(file.szUsername),
        )

    @property
    def user(self) -> User:
        user = self.get_user(self.tt.getMyUserID())
        user.user_account = self.user_account
        return user

    @property
    def channel(self) -> Channel:
        return self.get_channel(self.tt.getMyChannelID())

    def get_user(self, id: int) -> User:
        user = self.tt.getUser(id)
        gender = UserStatusMode(user.nStatusMode)
        return User(
            user.nUserID,
            _str(user.szNickname),
            _str(user.szUsername),
            _str(user.szStatusMsg),
            gender,
            UserState(user.uUserState),
            self.get_channel(user.nChannelID),
            _str(user.szClientName),
            user.uVersion,
            self.get_user_account(_str(user.szUsername)),
            UserType(user.uUserType),
            (
                True
                if _str(user.szUsername) in self.config.users.admins
                or user.uUserType == 2
                else False
            ),
            _str(user.szUsername) in self.config.users.banned_users,
        )

    def get_user_account(self, username: str) -> UserAccount:
        return UserAccount(username, "", "", UserType.Null, UserRight.Null, "/")

    def get_user_account_by_tt_obj(self, obj: TeamTalkPy.UserAccount) -> UserAccount:
        return UserAccount(
            _str(obj.szUsername),
            _str(obj.szPassword),
            _str(obj.szNote),
            UserType(obj.uUserType),
            UserRight(obj.uUserRights),
            _str(obj.szInitChannel),
        )

    def get_event(self, obj: TeamTalkPy.TTMessage) -> Event:
        try:
            channel = self.get_channel_from_obj(obj.channel)
        except (UnicodeDecodeError, ValueError, AttributeError):
            channel = Channel(1, "", "", 0, ChannelType.Default)
        try:
            error = self.get_error(obj.clienterrormsg.nErrorNo, obj.nSource)
        except (UnicodeDecodeError, ValueError, AttributeError):
            error = Error("", ErrorType.Success, 1)
        try:
            file = self.get_file(obj.remotefile)
        except (UnicodeDecodeError, ValueError, AttributeError):
            file = File(1, "", channel, 0, "")
        try:
            user_account = self.get_user_account_by_tt_obj(obj.useraccount)
        except (UnicodeDecodeError, ValueError, AttributeError):
            user_account = UserAccount("", "", "", UserType.Null, UserRight.Null, "")
        try:
            user = self.get_user(obj.user.nUserID)
        except (UnicodeDecodeError, ValueError, AttributeError):
            user = User(
                1,
                "",
                "",
                "",
                UserStatusMode.M,
                UserState.Null,
                channel,
                "",
                1,
                user_account,
                UserType.Null,
                False,
                False,
            )
        try:
            message = self.get_message(obj.textmessage)
        except (UnicodeDecodeError, ValueError, AttributeError):
            message = Message("", user, channel, MessageType.NONE)
        try:
            event_type = EventType(obj.nClientEvent)
        except ValueError:
            event_type = EventType.NONE
        if event_type == EventType.USER_TEXT_MESSAGE and message is None:
            return Event(
                EventType.NONE,
                0,
                channel,
                error,
                file,
                Message("", user, channel, MessageType.NONE),
                user,
                user_account,
            )
        return Event(
            event_type,
            obj.nSource,
            channel,
            error,
            file,
            message,
            user,
            user_account,
        )

    def get_input_devices(self) -> List[SoundDevice]:
        devices: List[SoundDevice] = []
        device_list = [i for i in self.tt.getSoundDevices()]
        for device in device_list:
            if sys.platform == "win32":
                if (
                    device.nSoundSystem == TeamTalkPy.SoundSystem.SOUNDSYSTEM_WASAPI
                    and device.nMaxOutputChannels == 0
                ):
                    devices.append(
                        SoundDevice(
                            _str(device.szDeviceName),
                            device.nDeviceID,
                            SoundDeviceType.Input,
                        )
                    )
            else:
                devices.append(
                    SoundDevice(
                        _str(device.szDeviceName),
                        device.nDeviceID,
                        SoundDeviceType.Input,
                    )
                )
        return devices

    def set_input_device(self, id: int) -> None:
        self.configure_input_device(id)
        self.ensure_input_device_ready()

    def configure_input_device(self, id: int) -> None:
        self._preferred_input_device_index = None
        self._preferred_input_device_id = id

    def configure_input_device_index(self, index: int) -> None:
        self._preferred_input_device_index = index
        self._preferred_input_device_id = None

    def _resolve_input_device_id(self) -> Optional[int]:
        if self._preferred_input_device_id is not None:
            return self._preferred_input_device_id
        if self._preferred_input_device_index is None:
            return None
        try:
            device_id = int(self.get_input_devices()[self._preferred_input_device_index].id)
        except IndexError as e:
            error = "Incorrect input device index: " + str(self._preferred_input_device_index)
            logging.error(error)
            raise RuntimeError(error) from e
        self._preferred_input_device_id = device_id
        return device_id

    def ensure_input_device_ready(self) -> None:
        if self._input_device_initialized:
            return
        get_flags = getattr(self.tt, "getFlags", None)
        if callable(get_flags):
            raw_flags = get_flags()
            if (
                isinstance(raw_flags, int)
                and not isinstance(raw_flags, bool)
                and (raw_flags & Flags.SND_INPUT_READY.value)
            ):
                self._input_device_initialized = True
                return
        device_id = self._resolve_input_device_id()
        if device_id is None:
            return
        self._input_device_initialized = bool(self.tt.initSoundInputDevice(device_id))
        if not self._input_device_initialized:
            raise RuntimeError(f"Failed to initialize input device: {device_id}")

    def close_input_device(self) -> None:
        if not self._input_device_initialized:
            return
        close_fn = getattr(self.tt, "closeSoundInputDevice", None)
        if callable(close_fn):
            if close_fn():
                self._input_device_initialized = False
        # TeamTalkPy 5.16+ has no closeSoundInputDevice; keep the initialized flag
        # so subsequent enable_voice_transmission() reuses the already-open device.

    def enable_voice_transmission(self) -> None:
        self.ensure_input_device_ready()
        self.tt.enableVoiceTransmission(True)
        self.is_voice_transmission_enabled = True

    def disable_voice_transmission(self) -> None:
        self.tt.enableVoiceTransmission(False)
        self.is_voice_transmission_enabled = False
        self.close_input_device()
