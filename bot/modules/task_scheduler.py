from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import re
from threading import Event, RLock, Thread
import time
from typing import Any, Dict, List, Optional, TYPE_CHECKING
import uuid

from bot.TeamTalk.structs import Channel, User, UserState, UserStatusMode, UserType

if TYPE_CHECKING:
    from bot.commands import CommandProcessor

MAX_TASKS = 50
MIN_DELAY_SECONDS = 5
MIN_INTERVAL_SECONDS = 60
VALID_NOTIFY_SCOPES = ("creator", "channel", "broadcast", "none")


def _utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _compute_next_daily_ts(daily_time_utc: str, now_ts: float) -> float:
    m = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", (daily_time_utc or "").strip())
    if not m:
        raise ValueError("daily_time_utc must be in 'HH:MM' 24-hour UTC format.")
    hour, minute = int(m.group(1)), int(m.group(2))
    now_dt = datetime.fromtimestamp(now_ts, tz=timezone.utc)
    candidate = now_dt.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate.timestamp() <= now_ts:
        candidate = candidate + timedelta(days=1)
    return candidate.timestamp()


def _parse_iso_timestamp(run_at_iso: str) -> float:
    raw = (run_at_iso or "").strip()
    if not raw:
        raise ValueError("run_at_iso cannot be empty.")
    normalized = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(
            "run_at_iso must be a valid ISO-8601 timestamp (e.g. '2026-12-14T15:30:00Z')."
        ) from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _decode_tt(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, (bytes, bytearray)):
        return bytes(val).decode("utf-8", errors="ignore")
    return str(val)


class TaskScheduler:
    """Thread-safe persistent scheduler for delayed and recurring agentic actions."""

    def __init__(self, command_processor: CommandProcessor, poll_interval: float = 1.0) -> None:
        self.cp = command_processor
        self._poll_interval = max(0.05, float(poll_interval))
        self._tasks_path = os.path.join(
            self.cp.config_manager.config_dir, "scheduled_tasks.json"
        )
        self._lock = RLock()
        self._stop_event = Event()
        self._thread: Optional[Thread] = None
        self._tasks: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        with self._lock:
            if not os.path.isfile(self._tasks_path):
                self._tasks = []
                return
            try:
                with open(self._tasks_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    self._tasks = [item for item in data if isinstance(item, dict) and item.get("id")]
                else:
                    self._tasks = []
            except Exception as exc:
                logging.warning("Failed to load scheduled_tasks.json: %s", exc)
                self._tasks = []

    def _save(self) -> None:
        with self._lock:
            os.makedirs(os.path.dirname(self._tasks_path), exist_ok=True)
            tmp_path = f"{self._tasks_path}.tmp.{os.getpid()}"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(self._tasks, f, indent=2, ensure_ascii=False)
                f.write("\n")
            if os.name != "nt":
                try:
                    os.chmod(tmp_path, 0o600)
                except OSError:
                    pass
            os.replace(tmp_path, self._tasks_path)

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = Thread(target=self._run_loop, name="TaskScheduler", daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._stop_event.set()

    def join(self, timeout: Optional[float] = 1.5) -> None:
        th = self._thread
        if th is not None and th.is_alive():
            th.join(timeout=timeout)

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.tick()
            except Exception as exc:
                logging.error("TaskScheduler tick error: %s", exc, exc_info=True)
            self._stop_event.wait(self._poll_interval)

    def _format_task_view(self, task: Dict[str, Any], now_ts: float) -> Dict[str, Any]:
        view = copy.deepcopy(task)
        run_at_ts = float(task.get("run_at_ts") or 0.0)
        view["next_run_utc"] = _utc_iso(run_at_ts) if run_at_ts > 0 else ""
        view["in_seconds"] = max(0, int(round(run_at_ts - now_ts))) if task.get("enabled") else None
        return view

    def add_task(
        self,
        name: str,
        instruction: str,
        delay_seconds: Optional[int] = None,
        interval_seconds: Optional[int] = None,
        daily_time_utc: Optional[str] = None,
        run_at_iso: Optional[str] = None,
        notify_scope: str = "creator",
        max_runs: int = 0,
        creator_user: Optional[User] = None,
        creator_is_admin: bool = True,
    ) -> Dict[str, Any]:
        """Validate, persist, and schedule a new one-shot, interval, or daily task."""
        clean_name = (name or "").strip()[:80]
        clean_instr = (instruction or "").strip()[:1500]
        if not clean_name:
            raise ValueError("Task name is required.")
        if not clean_instr:
            raise ValueError("Task instruction is required.")

        scope = (notify_scope or "creator").strip().lower()
        if scope not in VALID_NOTIFY_SCOPES:
            raise ValueError(f"notify_scope must be one of: {', '.join(VALID_NOTIFY_SCOPES)}.")

        m_runs = max(0, int(max_runs or 0))
        now_ts = time.time()

        modes_given = sum(
            [
                1 if interval_seconds is not None else 0,
                1 if daily_time_utc else 0,
                1 if run_at_iso else 0,
            ]
        )
        if modes_given > 1:
            raise ValueError("Specify only one of interval_seconds, daily_time_utc, or run_at_iso.")

        parsed_interval = 0
        parsed_daily = ""
        if interval_seconds is not None:
            parsed_interval = int(interval_seconds)
            if parsed_interval < MIN_INTERVAL_SECONDS:
                raise ValueError(f"interval_seconds must be at least {MIN_INTERVAL_SECONDS} seconds.")
            schedule_type = "interval"
            if delay_seconds is not None:
                delay = max(MIN_DELAY_SECONDS, int(delay_seconds))
                run_at_ts = now_ts + delay
            else:
                run_at_ts = now_ts + parsed_interval
        elif daily_time_utc:
            schedule_type = "daily"
            parsed_daily = daily_time_utc.strip()
            run_at_ts = _compute_next_daily_ts(parsed_daily, now_ts)
        elif run_at_iso:
            schedule_type = "once"
            run_at_ts = _parse_iso_timestamp(run_at_iso)
            if run_at_ts < now_ts + MIN_DELAY_SECONDS:
                raise ValueError(f"run_at_iso must be at least {MIN_DELAY_SECONDS} seconds in the future.")
        else:
            if delay_seconds is None:
                raise ValueError(
                    "Provide delay_seconds, run_at_iso, interval_seconds, or daily_time_utc."
                )
            delay = int(delay_seconds)
            if delay < MIN_DELAY_SECONDS:
                raise ValueError(f"delay_seconds must be at least {MIN_DELAY_SECONDS} seconds.")
            schedule_type = "once"
            run_at_ts = now_ts + delay

        creator_uname = (getattr(creator_user, "username", "") or "").strip() if creator_user else ""
        creator_nick = (getattr(creator_user, "nickname", "") or "").strip() if creator_user else ""

        with self._lock:
            if len(self._tasks) >= MAX_TASKS:
                raise ValueError(f"Maximum limit of {MAX_TASKS} scheduled tasks reached.")

            task: Dict[str, Any] = {
                "id": f"tsk_{uuid.uuid4().hex[:8]}",
                "name": clean_name,
                "instruction": clean_instr,
                "schedule_type": schedule_type,
                "run_at_ts": run_at_ts,
                "interval_seconds": parsed_interval,
                "daily_time_utc": parsed_daily,
                "enabled": True,
                "created_by_username": creator_uname,
                "created_by_nickname": creator_nick or creator_uname or "admin",
                "created_by_is_admin": bool(creator_is_admin),
                "notify_scope": scope,
                "created_at_utc": _utc_iso(now_ts),
                "last_run_at_utc": "",
                "last_status": "pending",
                "last_result": "",
                "run_count": 0,
                "dispatch_count": 0,
                "max_runs": m_runs,
            }
            self._tasks.append(task)
            self._save()
            return self._format_task_view(task, now_ts)

    def list_tasks(self, include_disabled: bool = True) -> List[Dict[str, Any]]:
        now_ts = time.time()
        with self._lock:
            items = [
                self._format_task_view(t, now_ts)
                for t in self._tasks
                if include_disabled or t.get("enabled", True)
            ]
        items.sort(key=lambda t: (not bool(t.get("enabled")), float(t.get("run_at_ts") or 0.0)))
        return items

    def _find_task_index(self, task_id: str) -> Optional[int]:
        q = (task_id or "").strip().lower()
        if not q:
            return None
        for idx, t in enumerate(self._tasks):
            if str(t.get("id") or "").lower() == q:
                return idx
        return None

    def cancel_task(self, task_id: str) -> Dict[str, Any]:
        with self._lock:
            idx = self._find_task_index(task_id)
            if idx is None:
                raise ValueError(f"Scheduled task '{task_id}' not found.")
            removed = self._tasks.pop(idx)
            self._save()
            return {"status": "cancelled", "id": removed["id"], "name": removed["name"]}

    def set_enabled(self, task_id: str, enabled: bool) -> Dict[str, Any]:
        now_ts = time.time()
        with self._lock:
            idx = self._find_task_index(task_id)
            if idx is None:
                raise ValueError(f"Scheduled task '{task_id}' not found.")
            task = self._tasks[idx]
            task["enabled"] = bool(enabled)
            if enabled and float(task.get("run_at_ts") or 0.0) <= now_ts:
                st = task.get("schedule_type")
                if st == "interval":
                    task["run_at_ts"] = now_ts + int(task.get("interval_seconds") or MIN_INTERVAL_SECONDS)
                elif st == "daily":
                    task["run_at_ts"] = _compute_next_daily_ts(task.get("daily_time_utc", "00:00"), now_ts)
                else:
                    task["run_at_ts"] = now_ts + MIN_DELAY_SECONDS
            self._save()
            return {"status": "enabled" if enabled else "disabled", "task": self._format_task_view(task, now_ts)}

    def run_now(self, task_id: str) -> Dict[str, Any]:
        with self._lock:
            idx = self._find_task_index(task_id)
            if idx is None:
                raise ValueError(f"Scheduled task '{task_id}' not found.")
            snapshot = copy.deepcopy(self._tasks[idx])
        self.cp._executor.submit(self._execute_task, snapshot)
        return {"status": "triggered", "id": snapshot["id"], "name": snapshot["name"]}

    def tick(self, now_ts: Optional[float] = None) -> List[str]:
        """Check for due tasks, advance/persist schedules, and dispatch executions."""
        now = float(now_ts) if now_ts is not None else time.time()
        due_snapshots: List[Dict[str, Any]] = []
        with self._lock:
            changed = False
            for task in self._tasks:
                if not task.get("enabled", True):
                    continue
                run_at = float(task.get("run_at_ts") or 0.0)
                if run_at > now:
                    continue

                changed = True
                dispatches = int(task.get("dispatch_count") or task.get("run_count") or 0) + 1
                task["dispatch_count"] = dispatches
                max_runs = int(task.get("max_runs") or 0)
                st = task.get("schedule_type")

                if st == "once":
                    task["enabled"] = False
                elif st == "interval":
                    interval = max(MIN_INTERVAL_SECONDS, int(task.get("interval_seconds") or MIN_INTERVAL_SECONDS))
                    next_ts = run_at + interval
                    while next_ts <= now:
                        next_ts += interval
                    task["run_at_ts"] = next_ts
                    if max_runs > 0 and dispatches >= max_runs:
                        task["enabled"] = False
                elif st == "daily":
                    task["run_at_ts"] = _compute_next_daily_ts(task.get("daily_time_utc", "00:00"), now)
                    if max_runs > 0 and dispatches >= max_runs:
                        task["enabled"] = False

                due_snapshots.append(copy.deepcopy(task))

            if changed:
                self._save()

        dispatched_ids: List[str] = []
        for snap in due_snapshots:
            dispatched_ids.append(snap["id"])
            self.cp._executor.submit(self._execute_task, snap)
        return dispatched_ids

    def _build_synthetic_user(self, task: Dict[str, Any]) -> User:
        is_admin = bool(task.get("created_by_is_admin", True))
        try:
            ch = self.cp.ttclient.channel
        except Exception:
            ch = Channel(1, "", "", 0, 0)
        return User(
            id=-1,
            nickname=task.get("created_by_nickname") or "Scheduler",
            username=task.get("created_by_username") or "",
            status="",
            gender=UserStatusMode.N,
            state=UserState.Null,
            channel=ch,
            client_name="",
            version=0,
            user_account=None,
            type=UserType.Admin if is_admin else UserType.Default,
            is_admin=is_admin,
            is_banned=False,
        )

    def _deliver_result(self, task: Dict[str, Any], message_text: str) -> None:
        scope = (task.get("notify_scope") or "creator").strip().lower()
        if scope == "none" or not message_text:
            return
        try:
            if scope == "channel":
                self.cp.ttclient.send_message(message_text, type=2)
                return
            if scope == "broadcast":
                self.cp.ttclient.send_message(message_text, type=3)
                return
            if scope == "creator":
                target_uname = (task.get("created_by_username") or "").strip().lower()
                if not target_uname:
                    return
                raw_users = self.cp.ttclient.tt.getServerUsers()
                for u in raw_users:
                    if _decode_tt(getattr(u, "szUsername", "")).strip().lower() == target_uname:
                        self.cp.ttclient.send_message(message_text, user=int(u.nUserID), type=1)
                        return
        except Exception as exc:
            logging.warning("Failed to deliver scheduled task result (%s): %s", task.get("id"), exc)

    def _execute_task(self, task: Dict[str, Any]) -> None:
        task_id = task["id"]
        synthetic_user = self._build_synthetic_user(task)
        is_admin = bool(task.get("created_by_is_admin", True))
        status = "ok"
        result_text = ""
        try:
            result_text = self.cp.gemini_client.ask_scheduled(
                task_name=task["name"],
                instruction=task["instruction"],
                user=synthetic_user,
                is_admin=is_admin,
                toolbox=self.cp.ai_toolbox,
            )
        except Exception as exc:
            status = "error"
            result_text = f"Task '{task['name']}' failed: {exc}"
            logging.error("Scheduled task %s failed: %s", task_id, exc, exc_info=True)

        now_iso = _utc_iso(time.time())
        with self._lock:
            idx = self._find_task_index(task_id)
            if idx is not None:
                stored = self._tasks[idx]
                stored["last_run_at_utc"] = now_iso
                stored["last_status"] = status
                stored["last_result"] = (result_text or "")[:600]
                stored["run_count"] = int(stored.get("run_count") or 0) + 1
                self._save()

        if result_text:
            self._deliver_result(task, f"[{task['name']}] {result_text}")
