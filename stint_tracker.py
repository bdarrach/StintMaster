"""
stint_tracker.py
Mirrors the live stint state logic from LiveStintsManager.jsx.
Given a RaceConfig (loaded from Stint Master) and live LMU session data,
computes current stint, time in stint, time left, next driver, etc.
"""

import time
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Any


@dataclass
class StintState:
    status: str = "unknown"          # pre-race | session-active | racing | extra-stint-needed | finished
    current_driver: str = ""
    current_stint_idx: int = -1
    total_stints: int = 0
    time_in_stint_ms: float = 0.0
    time_left_in_stint_ms: float = 0.0
    race_time_left_ms: float = 0.0
    next_driver: str = ""
    countdown_ms: float = 0.0
    stint_mins: float = 60.0
    needs_extra_stint: bool = False
    extra_time_ms: float = 0.0
    is_paused: bool = False


class StintTracker:
    """
    Port of the liveState() logic in LiveStintsManager.jsx.
    Call update(session_data) each tick to get current StintState.
    """

    def __init__(self, config: Dict[str, Any]):
        self.config = config
        self.manual_overrides: Dict[int, bool] = {}       # {idx: True/False}
        self.stint_completion_times: Dict[int, float] = {} # {idx: unix_ms}
        self.auto_complete = True
        self.is_paused = False
        self._paused_at_ms: Optional[float] = None
        self._pause_accumulated_ms: float = 0.0
        self.extra_stint_added = False
        self.race_time_offset_ms: float = 0.0
        self._race_end_time_ms: Optional[float] = None

    # ── Public controls ───────────────────────────────────────────────────────

    def toggle_pause(self):
        now_ms = time.time() * 1000
        if self.is_paused:
            if self._paused_at_ms is not None:
                self._pause_accumulated_ms += now_ms - self._paused_at_ms
            self.is_paused = False
            self._paused_at_ms = None
        else:
            self._paused_at_ms = now_ms
            self.is_paused = True

    def mark_stint_complete(self, idx: int):
        self.manual_overrides[idx] = True
        if idx not in self.stint_completion_times:
            self.stint_completion_times[idx] = self._get_race_time_ms()

    def unmark_stint_complete(self, idx: int):
        self.manual_overrides[idx] = False
        self.stint_completion_times.pop(idx, None)

    def adjust_race_time(self, delta_minutes: float):
        self.race_time_offset_ms += delta_minutes * 60_000

    def mark_extra_stint_added(self):
        self.extra_stint_added = True

    # ── Internal ─────────────────────────────────────────────────────────────

    def _get_race_time_ms(self) -> float:
        """Wall-clock time minus accumulated pause time."""
        now_ms = time.time() * 1000
        total_paused = self._pause_accumulated_ms
        if self.is_paused and self._paused_at_ms is not None:
            total_paused += now_ms - self._paused_at_ms
        return now_ms - total_paused

    def compute(self) -> StintState:
        cfg = self.config
        layout: List[Dict] = cfg.get("generated_layout") or []
        if not layout or not cfg.get("race_start_utc"):
            return StintState(status="no-config")

        stint_mins  = float(cfg.get("stint_duration_minutes") or 60)
        stint_ms    = stint_mins * 60_000
        pre_mins    = float((cfg.get("practice_duration_minutes") or 0) +
                            (cfg.get("qualifying_duration_minutes") or 0))
        race_dur_h  = float(cfg.get("race_duration_hours") or 24)

        event_start_ms = _parse_utc_ms(cfg["race_start_utc"])
        race_start_ms  = event_start_ms + pre_mins * 60_000
        race_end_ms    = race_start_ms + race_dur_h * 3600_000 + self.race_time_offset_ms

        race_time_ms   = self._get_race_time_ms()
        elapsed        = race_time_ms - event_start_ms

        s = StintState()
        s.total_stints = len(layout)
        s.stint_mins   = stint_mins
        s.is_paused    = self.is_paused

        # ── Pre-race ──
        if elapsed < 0:
            s.status       = "pre-race"
            s.countdown_ms = -elapsed
            return s

        # ── Pre-race sessions (practice/quali) ──
        if elapsed < pre_mins * 60_000:
            s.status = "session-active"
            s.race_time_left_ms = pre_mins * 60_000 - elapsed
            return s

        # ── Build adjusted stint start times ──
        adjusted_starts = [race_start_ms]
        for i in range(len(layout) - 1):
            ct = self.stint_completion_times.get(i)
            if ct:
                adjusted_starts.append(ct)
            else:
                adjusted_starts.append(adjusted_starts[i] + stint_ms)

        # ── Auto-record completion times ──
        for i in range(len(layout)):
            is_manual   = self.manual_overrides.get(i, False)
            auto_done   = self.auto_complete and race_time_ms >= adjusted_starts[i] + stint_ms
            if (is_manual or auto_done) and i not in self.stint_completion_times:
                ct = adjusted_starts[i] + stint_ms if auto_done else race_time_ms
                self.stint_completion_times[i] = ct

        # ── Find current active stint ──
        current_idx = -1
        for i in range(len(layout)):
            done = (self.manual_overrides.get(i, False) or
                    (self.auto_complete and race_time_ms >= adjusted_starts[i] + stint_ms))
            if not done and race_time_ms >= adjusted_starts[i]:
                current_idx = i
                break

        # ── All stints done? ──
        all_done = all(
            self.manual_overrides.get(i, False) or
            (self.auto_complete and race_time_ms >= adjusted_starts[i] + stint_ms)
            for i in range(len(layout))
        )

        race_time_left = race_end_ms - race_time_ms

        if current_idx == -1:
            if race_time_left <= 0:
                s.status = "finished"
                return s
            if all_done and not self.extra_stint_added:
                s.status           = "extra-stint-needed"
                s.race_time_left_ms = race_time_left
                s.extra_time_ms    = race_time_left
                return s
            s.status = "finished"
            return s

        # ── Racing ──
        stint_start = adjusted_starts[current_idx]
        stint_end   = stint_start + stint_ms
        time_in     = race_time_ms - stint_start
        time_left   = stint_end - race_time_ms

        s.status                = "racing"
        s.current_stint_idx     = current_idx
        s.current_driver        = layout[current_idx].get("driver_name", "")
        s.time_in_stint_ms      = max(0, time_in)
        s.time_left_in_stint_ms = max(0, time_left)
        s.race_time_left_ms     = max(0, race_time_left)

        if current_idx + 1 < len(layout):
            s.next_driver = layout[current_idx + 1].get("driver_name", "")

        # Extra stint warning: after last planned stint there's still race time
        last_start     = adjusted_starts[-1]
        last_end       = last_start + stint_ms
        extra_after    = race_end_ms - last_end
        s.needs_extra_stint = not self.extra_stint_added and extra_after > 60_000
        s.extra_time_ms     = extra_after if s.needs_extra_stint else 0

        return s


def _parse_utc_ms(utc_str: str) -> float:
    """Parse ISO UTC string to unix milliseconds."""
    from datetime import datetime, timezone
    for fmt in ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
        try:
            dt = datetime.strptime(utc_str, fmt).replace(tzinfo=timezone.utc)
            return dt.timestamp() * 1000
        except ValueError:
            continue
    raise ValueError(f"Cannot parse date: {utc_str}")
