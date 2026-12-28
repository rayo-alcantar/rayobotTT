from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
import re
from typing import Any, List, TYPE_CHECKING, Tuple

from bot import app_vars, errors
from bot.TeamTalk.structs import Message, User, UserType
from bot.commands import admin_commands, user_commands
from bot.commands.task_processor import TaskProcessor
from bot.modules.gemini import GeminiClient
from bot.modules.ai_tools import AIToolbox
from bot.modules.channel_chat import ChannelChatManager
from bot.modules.memory import MemoryStore
from bot.modules.music_recommender import MusicRecommender
from bot.modules.task_scheduler import TaskScheduler

re_command = re.compile(r"[^\W\d_]+")
re_arg_split = re.compile(r"(?<!\\)\|")
ZERO_ARG_COMMANDS = {
    "a",
    "q",
    "s",
    "n",
    "b",
    "l",
    "rs",
    "va",
    "cm",
    "eh",
    "sc",
    "gcid",
    "gl",
    "dl",
}

if TYPE_CHECKING:
    from bot import Bot


class CommandProcessor:
    def __init__(self, bot: Bot):
        self.task_processor = TaskProcessor(self)
        self._executor = ThreadPoolExecutor(
            max_workers=4,
            thread_name_prefix="CmdWorker",
        )
        self.bot = bot
        self.config = bot.config
        self.config_manager = bot.config_manager
        self.cache = bot.cache
        self.cache_manager = bot.cache_manager
        self.module_manager = bot.module_manager
        self.player = bot.player
        self.service_manager = bot.service_manager
        self.ttclient = bot.ttclient
        self.translator = bot.translator
        self.locked = False
        bot_name = self.config.teamtalk.nickname or app_vars.app_name
        server_name = self.config.teamtalk.hostname or "the server"
        self.memory_store = MemoryStore(self.config_manager.config_dir)
        self.memory_store.ensure_initialized(
            bot_name=bot_name,
            server_name=server_name,
            language=self.config.general.language,
        )
        self.gemini_client = GeminiClient(
            self.config_manager.config_dir,
            default_bot_name=bot_name,
            default_server_name=server_name,
            memory_store=self.memory_store,
        )
        self.ai_toolbox = AIToolbox(self)
        self.music_recommender = MusicRecommender(self)
        self.player.autoplay_callback = self.music_recommender.get_autoplay_tracks
        self.channel_chat = ChannelChatManager(self)
        self.task_scheduler = TaskScheduler(self)
        self.commands_dict = {
            "h": user_commands.HelpCommand,
            "a": user_commands.AboutCommand,
            "p": user_commands.PlayPauseCommand,
            "u": user_commands.PlayUrlCommand,
            "sv": user_commands.ServiceCommand,
            "s": user_commands.StopCommand,
            "b": user_commands.PreviousTrackCommand,
            "n": user_commands.NextTrackCommand,
            "c": user_commands.SelectTrackCommand,
            "sb": user_commands.SeekBackCommand,
            "sf": user_commands.SeekForwardCommand,
            "v": user_commands.VolumeCommand,
            "sp": user_commands.SpeedCommand,
            "f": user_commands.FavoritesCommand,
            "m": user_commands.ModeCommand,
            "gl": user_commands.GetLinkCommand,
            "dl": user_commands.DownloadCommand,
            "r": user_commands.RecentsCommand,
            "rec": user_commands.RecommendCommand,
            "ap": user_commands.AutoplayCommand,
            "g": user_commands.GeminiCommand,
        }
        self.admin_commands_dict = {
            "cg": admin_commands.ChangeGenderCommand,
            "cl": admin_commands.ChangeLanguageCommand,
            "cn": admin_commands.ChangeNicknameCommand,
            "cs": admin_commands.ChangeStatusCommand,
            "cc": admin_commands.ClearCacheCommand,
            "cm": admin_commands.ChannelMessagesCommand,
            "jc": admin_commands.JoinChannelCommand,
            "bc": admin_commands.BlockCommandCommand,
            # "ts": TaskSchedulerCommand,
            "l": admin_commands.LockCommand,
            "ua": admin_commands.AdminUsersCommand,
            "ub": admin_commands.BannedUsersCommand,
            "eh": admin_commands.EventHandlingCommand,
            "sc": admin_commands.SaveConfigCommand,
            "va": admin_commands.VoiceTransmissionCommand,
            "rs": admin_commands.RestartCommand,
            "q": admin_commands.QuitCommand,
            "gcid": admin_commands.GetChannelIDCommand,
            "chat": admin_commands.ChannelChatCommand,
            "sched": admin_commands.ScheduledTasksCommand,
        }

    def run(self):
        self.task_processor.start()
        self.task_scheduler.start()

    def close(self) -> None:
        self.task_scheduler.close()
        self.task_scheduler.join(timeout=1.5)
        self.task_processor.close()
        self.task_processor.join(timeout=1.0)
        self._executor.shutdown(wait=False, cancel_futures=True)

    def __call__(self, message: Message) -> None:
        self._executor.submit(self._run, message)

    def handle_channel_message(self, message: Message) -> None:
        """Schedule selective channel chat evaluation on the worker pool."""
        self._executor.submit(self.channel_chat.handle_channel_message, message)

    def resolve_command(self, text: str, user: User) -> Tuple[str, Any, str]:
        stripped = text.strip()
        try:
            command_name, arg = self.parse_command(stripped)
            command_class = self.get_command(command_name, user)
            if command_name in ZERO_ARG_COMMANDS and arg.strip():
                return "g", user_commands.GeminiCommand, stripped
            return command_name, command_class, arg
        except (errors.ParseCommandError, errors.UnknownCommandError):
            return "g", user_commands.GeminiCommand, stripped

    def _run(self, message: Message) -> None:
        command_name = ""
        try:
            text = (message.text or "").strip()
            if not text:
                return
            command_name, command_class, arg = self.resolve_command(text, message.user)
            if self.check_access(message.user, command_name):
                command = command_class(self)
                result = command(arg, message.user)
                if result:
                    self.ttclient.send_message(result, message.user)
        except errors.InvalidArgumentError:
            self.ttclient.send_message(
                self.help(command_name, message.user),
                message.user,
            )
        except errors.AccessDeniedError as e:
            self.ttclient.send_message(str(e), message.user)
        except Exception as e:
            logging.error("", exc_info=True)
            self.ttclient.send_message(
                self.translator.translate("Error: {}").format(str(e)),
                message.user,
            )

    def check_access(self, user: User, command: str) -> bool:
        if (
            not user.is_admin and user.type != UserType.Admin
        ) or app_vars.app_name in user.client_name:
            if app_vars.app_name in user.client_name:
                raise errors.AccessDeniedError("")
            elif user.is_banned:
                raise errors.AccessDeniedError(
                    self.translator.translate("You are banned"),
                )
            elif user.channel.id != self.ttclient.channel.id:
                raise errors.AccessDeniedError(
                    self.translator.translate("You are not in bot's channel"),
                )
            elif self.locked:
                raise errors.AccessDeniedError(
                    self.translator.translate("Bot is locked"),
                )
            elif command in self.config.general.blocked_commands:
                raise errors.AccessDeniedError(
                    self.translator.translate("This command is blocked"),
                )
            else:
                return True
        else:
            return True

    def get_command(self, command: str, user: User) -> Any:
        if command in self.commands_dict:
            return self.commands_dict[command]
        elif (
            user.is_admin or user.type == UserType.Admin
        ) and command in self.admin_commands_dict:
            return self.admin_commands_dict[command]
        else:
            raise errors.UnknownCommandError()

    def help(self, arg: str, user: User) -> str:
        if arg:
            if arg in self.commands_dict:
                return "{} {}".format(arg, self.commands_dict[arg](self).help)
            elif user.is_admin and arg in self.admin_commands_dict:
                return "{} {}".format(arg, self.admin_commands_dict[arg](self).help)
            else:
                return self.translator.translate("Unknown command")
        else:
            help_strings: List[str] = []
            for i in list(self.commands_dict):
                help_strings.append(self.help(i, user))
            if user.is_admin:
                for i in list(self.admin_commands_dict):
                    help_strings.append(self.help(i, user))
            return "\n".join(help_strings)

    def parse_command(self, text: str) -> Tuple[str, str]:
        text = text.strip()
        try:
            command = re.findall(re_command, text.split(" ")[0].lower())[0]
        except IndexError:
            raise errors.ParseCommandError()
        arg = " ".join(text.split(" ")[1::])
        return command, arg

    def split_arg(self, arg: str) -> List[str]:
        args = re.split(re_arg_split, arg)
        for i, arg in enumerate(args):
            args[i] = args[i].strip().replace("\\|", "|")
        return args
