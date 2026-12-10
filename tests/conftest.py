import os
import sys
import types
from itertools import count
from unittest.mock import MagicMock


PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


class _AutoValues:
    def __init__(self, *, bit_flags: bool = False):
        self._bit_flags = bit_flags
        self._counter = count(0 if bit_flags else 1)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if self._bit_flags:
            value = 1 << next(self._counter)
        else:
            value = next(self._counter)
        setattr(self, name, value)
        return value


def _install_teamtalkpy_mock():
    module = types.ModuleType("TeamTalkPy")

    module.ClientFlags = _AutoValues(bit_flags=True)
    module.ChannelType = _AutoValues(bit_flags=True)
    module.ClientError = _AutoValues()
    module.UserState = _AutoValues(bit_flags=True)
    module.UserRight = _AutoValues(bit_flags=True)
    module.TextMsgType = _AutoValues()
    module.ClientEvent = _AutoValues()
    module.SoundSystem = _AutoValues()

    class FakeTextMessage:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class FakeTTMessage:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class FakeRemoteFile:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class FakeUserAccount:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class FakeChannel:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    module.TextMessage = FakeTextMessage
    module.TTMessage = FakeTTMessage
    module.RemoteFile = FakeRemoteFile
    module.UserAccount = FakeUserAccount
    module.Channel = FakeChannel
    module.TeamTalk = MagicMock
    module.setLicense = lambda *args, **kwargs: None
    module.getVersion = lambda: 0
    module.ttstr = lambda value: "5.15.0.0"
    module.buildTextMessage = lambda *args, **kwargs: [FakeTextMessage(szMessage=args[3] if len(args) > 3 else "")]
    module.rebuildTextMessage = lambda messages: "".join(
        getattr(message, "szMessage", "") for message in messages
    )

    sys.modules["TeamTalkPy"] = module


def _install_mpv_mock():
    module = types.ModuleType("mpv")
    module.MPV = MagicMock
    module.MpvEvent = type("MpvEvent", (), {})
    sys.modules["mpv"] = module


def _install_py_yt_mock():
    module = types.ModuleType("py_yt")

    class FakeVideosSearch:
        def __init__(self, query, limit=40):
            self.query = query
            self.limit = limit

        async def next(self):
            return {"result": []}

    module.VideosSearch = FakeVideosSearch
    sys.modules["py_yt"] = module


def _install_yt_dlp_mock():
    yt_dlp_module = types.ModuleType("yt_dlp")
    downloader_module = types.ModuleType("yt_dlp.downloader")

    class FakeYoutubeDL:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def extract_info(self, *args, **kwargs):
            return {}

        def process_ie_result(self, info, download=False):
            return info

    def _get_suitable_downloader(info):
        def _factory(ydl, config):
            return types.SimpleNamespace(download=lambda file_path, info_obj: None)

        return _factory

    yt_dlp_module.YoutubeDL = FakeYoutubeDL
    downloader_module.get_suitable_downloader = _get_suitable_downloader
    sys.modules["yt_dlp"] = yt_dlp_module
    sys.modules["yt_dlp.downloader"] = downloader_module


def _install_requests_mock():
    module = types.ModuleType("requests")
    module.Session = MagicMock
    module.get = MagicMock
    module.exceptions = types.SimpleNamespace(ConnectionError=Exception)
    sys.modules.setdefault("requests", module)


def _install_vk_mock():
    module = types.ModuleType("vk_api")
    module.VkApi = MagicMock
    module.exceptions = types.SimpleNamespace(
        ApiHttpError=Exception,
        ApiError=Exception,
    )
    sys.modules["vk_api"] = module


def _install_yandex_music_mock():
    module = types.ModuleType("yandex_music")
    exceptions_module = types.ModuleType("yandex_music.exceptions")
    module.Client = MagicMock
    exceptions_module.UnauthorizedError = Exception
    exceptions_module.NetworkError = Exception
    sys.modules["yandex_music"] = module
    sys.modules["yandex_music.exceptions"] = exceptions_module


def _install_pyshorteners_mock():
    module = types.ModuleType("pyshorteners")

    class FakeShortener:
        available_shorteners = ["tinyurl"]

        def __init__(self, **kwargs):
            self.tinyurl = types.SimpleNamespace(short=lambda url: url)

    module.Shortener = FakeShortener
    sys.modules["pyshorteners"] = module


def _install_portalocker_mock_if_needed():
    try:
        import portalocker  # noqa: F401
    except ImportError:
        module = types.ModuleType("portalocker")

        class LockException(Exception):
            pass

        class FakeLock:
            def __init__(self, *args, **kwargs):
                self.acquired = False

            def acquire(self):
                self.acquired = True

            def release(self):
                self.acquired = False

        module.LOCK_EX = 1
        module.LOCK_NB = 2
        module.Lock = FakeLock
        module.exceptions = types.SimpleNamespace(LockException=LockException)
        sys.modules["portalocker"] = module


_install_teamtalkpy_mock()
_install_mpv_mock()
_install_py_yt_mock()
_install_yt_dlp_mock()
_install_requests_mock()
_install_vk_mock()
_install_yandex_music_mock()
_install_pyshorteners_mock()
_install_portalocker_mock_if_needed()
