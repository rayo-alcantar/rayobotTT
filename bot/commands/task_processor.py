from __future__ import annotations
import logging
from queue import Empty, Queue
from threading import Event, Thread
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from bot.commands import CommandProcessor


class Task:
    def __init__(
        self, command_id: int, function: Callable[..., None], args: Any, kwargs: Any
    ) -> None:
        self.command_id = command_id
        self.function = function
        self.args = args
        self.kwargs = kwargs


class TaskProcessor(Thread):
    def __init__(self, command_processor: CommandProcessor) -> None:
        super().__init__(daemon=True)
        self.command_processor = command_processor
        self.task_queue: Queue[Task] = Queue()
        self._stop_event = Event()

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                task = self.task_queue.get(timeout=0.2)
            except Empty:
                continue
            try:
                if task.function is None:
                    continue
                task.function(*task.args, **task.kwargs)
            except Exception as e:
                logging.error(f"Task processor error: {e}", exc_info=True)
            finally:
                self.task_queue.task_done()

    def close(self) -> None:
        self._stop_event.set()
        self.task_queue.put(Task(-1, None, (), {}))
