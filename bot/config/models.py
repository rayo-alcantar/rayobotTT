from typing import Any, Dict, List, Union

from pydantic import BaseModel, Field


class GeneralModel(BaseModel):
    language: str = "en"
    send_channel_messages: bool = True
    cache_file_name: str = "RayoBotTTCache.dat"
    blocked_commands: List[str] = Field(default_factory=list)
    delete_uploaded_files_after: int = 300
    time_format: str = r"%H:%M"
    start_commands: List[str] = Field(default_factory=list)

class SoundDevicesModel(BaseModel):
    output_device: int = 0
    input_device: int = 0


class PlayerModel(BaseModel):
    default_volume: int = 50
    max_volume: int = 100
    volume_fading: bool = True
    volume_fading_interval: float = 0.025
    seek_step: float = 5.0
    player_options: Dict[str, Any] = Field(default_factory=dict)

class TeamTalkUserModel(BaseModel):
    admins: List[str] = Field(default_factory=lambda: ["admin"])
    banned_users: List[str] = Field(default_factory=list)


class EventHandlingModel(BaseModel):
    load_event_handlers: bool = False
    event_handlers_file_name: str = "event_handlers.py"


class TeamTalkModel(BaseModel):
    hostname: str = "localhost"
    tcp_port: int = 10333
    udp_port: int = 10333
    encrypted: bool = False
    nickname: str = "RayoBotTT"
    status: str = ""
    gender: str = "n"
    username: str = ""
    password: str = ""
    channel: Union[int, str] = "/"
    channel_password: str = ""
    license_name: str = ""
    license_key: str = ""
    reconnection_attempts: int = -1
    reconnection_timeout: int = 10
    users: TeamTalkUserModel = Field(default_factory=TeamTalkUserModel)
    event_handling: EventHandlingModel = Field(default_factory=EventHandlingModel)


class VkModel(BaseModel):
    enabled: bool = False
    token: str = ""


class YtModel(BaseModel):
    enabled: bool = False
    cookiefile_path: str = ""


class YamModel(BaseModel):
    enabled: bool = False
    token: str = ""


class ServicesModel(BaseModel):
    default_service: str = "yt"
    vk: VkModel = Field(default_factory=VkModel)
    yam: YamModel = Field(default_factory=YamModel)
    yt: YtModel = Field(default_factory=YtModel)


class LoggerModel(BaseModel):
    log: bool = True
    level: str = "INFO"
    format: str = "%(levelname)s [%(asctime)s]: %(message)s in %(threadName)s file: %(filename)s line %(lineno)d function %(funcName)s"
    mode: Union[int, str] = "FILE"
    file_name: str = "RayoBotTT.log"
    max_file_size: int = 0
    backup_count: int = 0


class ShorteningModel(BaseModel):
    shorten_links: bool = False
    service: str = "clckru"
    service_params: Dict[str, Any] = Field(default_factory=dict)


class ConfigModel(BaseModel):
    config_version: int = 1
    general: GeneralModel = Field(default_factory=GeneralModel)
    sound_devices: SoundDevicesModel = Field(default_factory=SoundDevicesModel)
    player: PlayerModel = Field(default_factory=PlayerModel)
    teamtalk: TeamTalkModel = Field(default_factory=TeamTalkModel)
    services: ServicesModel = Field(default_factory=ServicesModel)
    logger: LoggerModel = Field(default_factory=LoggerModel)
    shortening: ShorteningModel = Field(default_factory=ShorteningModel)
