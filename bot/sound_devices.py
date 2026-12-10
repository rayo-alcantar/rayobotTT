from __future__ import annotations
from enum import Enum
import logging
from typing import TYPE_CHECKING, List, Optional, Union

if TYPE_CHECKING:
    from bot import Bot


class SoundDevice:
    def __init__(self, name: str, id: Union[int, str], type: SoundDeviceType) -> None:
        self.name = name
        self.id = id
        self.type = type


class SoundDeviceType(Enum):
    Output = 0
    Input = 1


class SoundDeviceManager:
    def __init__(self, bot: Bot) -> None:
        self.config = bot.config
        self.output_device_index = self.config.sound_devices.output_device
        self.input_device_index = self.config.sound_devices.input_device
        self.player = bot.player
        self.ttclient = bot.ttclient
        self._output_devices: Optional[List[SoundDevice]] = None
        self._input_devices: Optional[List[SoundDevice]] = None

    @property
    def output_devices(self) -> List[SoundDevice]:
        if self._output_devices is None:
            self._output_devices = self.player.get_output_devices()
        return self._output_devices

    @property
    def input_devices(self) -> List[SoundDevice]:
        if self._input_devices is None:
            self._input_devices = self.ttclient.get_input_devices()
        return self._input_devices

    def initialize(self) -> None:
        logging.debug("Initializing sound devices")
        self.player.configure_output_device_index(self.output_device_index)
        self.ttclient.configure_input_device_index(self.input_device_index)
        logging.debug("Sound devices initialized")
