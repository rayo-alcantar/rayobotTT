from __future__ import annotations

import logging
import os
import sys
import time
from importlib.machinery import SourceFileLoader
from threading import Event, Thread
from types import ModuleType
from typing import TYPE_CHECKING, Any, Callable, Optional, Tuple

from bot.TeamTalk.structs import Event as TTEvent
from bot.TeamTalk.structs import EventType, Flags, MessageType, State

if TYPE_CHECKING:
    from bot import Bot
    from bot.TeamTalk import TeamTalk


class TeamTalkThread(Thread):
    def __init__(self, bot: Bot, ttclient: TeamTalk):
        Thread.__init__(self, daemon=True)
        self.name = "TeamTalkThread"
        self.bot = bot
        self.config = ttclient.config
        self.ttclient = ttclient
        self._stop_event = Event()
        self._connected_at: float = 0.0

    def run(self) -> None:
        if self.config.event_handling.load_event_handlers:
            self.event_handlers = self.import_event_handlers()
        while not self._stop_event.is_set():
            event = self.ttclient.get_event(self.ttclient.tt.getMessage())
            if event.event_type == EventType.NONE:
                if self._stop_event.is_set():
                    break
                continue
            elif (
                event.event_type == EventType.ERROR
                and self.ttclient.state == State.CONNECTED
            ):
                self.ttclient.errors_queue.put(event.error)
            elif (
                event.event_type == EventType.SUCCESS
                and self.ttclient.state == State.CONNECTED
            ):
                self.ttclient.event_success_queue.put(event)
            elif (
                event.event_type == EventType.USER_TEXT_MESSAGE
                and event.message.type == MessageType.User
            ):
                self.ttclient.message_queue.put(event.message)
            elif (
                event.event_type == EventType.USER_TEXT_MESSAGE
                and event.message.type == MessageType.Channel
                and self.ttclient.state == State.CONNECTED
            ):
                try:
                    self.bot.command_processor.handle_channel_message(event.message)
                except Exception as exc:
                    logging.error("Failed to dispatch channel chat message: %s", exc)
            elif (
                event.event_type == EventType.USER_UPDATE
                and self.ttclient.state == State.CONNECTED
            ):
                try:
                    self.bot.command_processor.ai_toolbox.handle_user_update(event.user)
                except Exception as exc:
                    logging.debug("Failed to process user update: %s", exc)
            elif (
                event.event_type == EventType.FILE_NEW
                and event.file.username == self.config.username
                and event.file.channel.id == self.ttclient.channel.id
            ):
                self.ttclient.uploaded_files_queue.put(event.file)
            elif (
                event.event_type == EventType.CON_FAILED
                or event.event_type == EventType.CON_CRYPT_ERROR
                or event.event_type == EventType.CON_LOST
                or event.event_type == EventType.MYSELF_KICKED
            ):
                if event.event_type == EventType.CON_FAILED:
                    logging.warning("Connection failed")
                elif event.event_type == EventType.CON_CRYPT_ERROR:
                    logging.warning("Connection failed due to encryption error")
                elif event.event_type == EventType.CON_LOST:
                    logging.warning("Server lost")
                else:
                    logging.warning("Kicked")
                self.ttclient.disconnect()
                if (
                    self.ttclient.reconnect
                    and self.ttclient.reconnect_attempt
                    < self.config.reconnection_attempts
                    or self.config.reconnection_attempts < 0
                ):
                    self.ttclient.disconnect()
                    if self._stop_event.wait(self.config.reconnection_timeout):
                        break
                    self.ttclient.connect()
                    self.ttclient.reconnect_attempt += 1
                else:
                    logging.error("Connection error")
                    sys.exit(1)
            elif event.event_type == EventType.CON_SUCCESS:
                self.ttclient.reconnect_attempt = 0
                self.ttclient.login()
            elif event.event_type == EventType.ERROR:
                if self.ttclient.flags & Flags.AUTHORIZED == Flags(0):
                    logging.warning("Login failed")
                    if (
                        self.ttclient.reconnect
                        and self.ttclient.reconnect_attempt
                        < self.config.reconnection_attempts
                        or self.config.reconnection_attempts < 0
                    ):
                        if self._stop_event.wait(self.config.reconnection_timeout):
                            break
                        self.ttclient.login()
                    else:
                        logging.error("Login error")
                        sys.exit(1)
                else:
                    logging.warning("Failed to join channel")
                    if (
                        self.ttclient.reconnect
                        and self.ttclient.reconnect_attempt
                        < self.config.reconnection_attempts
                        or self.config.reconnection_attempts < 0
                    ):
                        if self._stop_event.wait(self.config.reconnection_timeout):
                            break
                        self.ttclient.join()
                    else:
                        logging.error("Error joining channel")
                        sys.exit(1)
            elif event.event_type == EventType.MYSELF_LOGGEDIN:
                self.ttclient.user_account = event.user_account
                self.ttclient.reconnect_attempt = 0
                self.ttclient.join()
            elif (
                event.event_type == EventType.SUCCESS
                and self.ttclient.state == State.CONNECTING
            ):
                self.ttclient.reconnect_attempt = 0
                self.ttclient.reconnect = True
                self.ttclient.state = State.CONNECTED
                self._connected_at = time.monotonic()
                self.ttclient.change_status_text(self.ttclient.status)
            if (
                event.event_type == EventType.USER_LOGGEDIN
                and self.ttclient.state == State.CONNECTED
                and self._connected_at > 0
                and (time.monotonic() - self._connected_at) >= 5.0
            ):
                try:
                    self.bot.command_processor._executor.submit(
                        self.bot.command_processor.ai_toolbox.handle_user_logged_in,
                        event.user,
                    )
                except Exception as exc:
                    logging.error("Failed to schedule welcome greeting: %s", exc)
            if self.config.event_handling.load_event_handlers:
                self.run_event_handler(event)

    def close(self) -> None:
        self._stop_event.set()

    def get_function_name_by_event_type(self, event_type: EventType) -> str:
        return f"on_{event_type.name.lower()}"

    def import_event_handlers(self) -> ModuleType:
        try:
            if (
                os.path.isfile(self.config.event_handling.event_handlers_file_name)
                and os.path.splitext(
                    self.config.event_handling.event_handlers_file_name
                )[1]
                == ".py"
            ):
                module = SourceFileLoader(
                    os.path.splitext(
                        self.config.event_handling.event_handlers_file_name
                    )[0],
                    self.config.event_handling.event_handlers_file_name,
                ).load_module()
            elif os.path.isdir(
                self.config.event_handling.event_handlers_file_name
            ) and "__init__.py" in os.listdir(
                self.config.event_handling.event_handlers_file_name
            ):
                module = SourceFileLoader(
                    self.config.event_handling.event_handlers_file_name,
                    self.config.event_handling.event_handlers_file_name
                    + "/__init__.py",
                ).load_module()
            else:
                logging.error(
                    "Incorrect path to event handlers. An empty module will be used"
                )
                module = ModuleType("event_handlers")
        except Exception as e:
            logging.error(
                "Can't load specified event handlers. Error: %s. An empty module will be used.",
                e,
            )
            module = ModuleType("event_handlers")
        return module

    def parse_event(self, event: TTEvent) -> Tuple[Any, ...]:
        if event.event_type in (
            EventType.USER_UPDATE,
            EventType.USER_JOINED,
            EventType.USER_LOGGEDIN,
            EventType.USER_LOGGEDOUT,
        ):
            return (event.user,)
        elif event.event_type == EventType.USER_LEFT:
            return (event.source, event.user)
        elif event.event_type == EventType.USER_TEXT_MESSAGE:
            return (event.message,)
        elif event.event_type in (
            EventType.CHANNEL_NEW,
            EventType.CHANNEL_UPDATE,
            EventType.CHANNEL_REMOVE,
        ):
            return (event.channel,)
        elif event.event_type in (EventType.FILE_NEW, EventType.FILE_REMOVE):
            return (event.file,)
        else:
            return (1, 2)

    def run_event_handler(self, event: TTEvent) -> None:
        try:
            event_handler: Optional[Callable[..., None]] = getattr(
                self.event_handlers,
                self.get_function_name_by_event_type(event.event_type),
                None,
            )
            if not event_handler:
                return
            try:
                event_handler(*self.parse_event(event), self.bot)
            except Exception as e:
                logging.error("Error in event handling %s", e)
        except AttributeError:
            self.event_handlers = self.import_event_handlers()
            self.run_event_handler(event)
