"""
session_recorder.py
Records live session data throughout the race and builds the race_data
payload (same format as the XML parser) for sync to Stint Master after.
"""

import time
from dataclasses import dataclass, field
from typing import List, Dict, Optional, Any
from lmu_reader import SessionLiveData, DriverLiveData


@dataclass
class LapRecord:
    num: int
    lap_time: Optional[float]       # seconds
    fuel: float                     # fraction remaining
    tire_wear_fl: float
    tire_wear_fr: float
    tire_wear_rl: float
    tire_wear_rr: float
    speed_ms: float
    is_pit_lap: bool = False


@dataclass
class DriverRecord:
    name: str
    vehicle_name: str = ""
    car_number: str = ""
    car_class: str = ""
    laps: List[LapRecord] = field(default_factory=list)
    best_lap_time: float = 0.0
    last_position: int = 0
    pitstops: int = 0
    finish_time: float = 0.0
    finish_status: str = ""
    _last_laps_completed: int = 0
    _last_fuel: float = 1.0
    _lap_start_time: float = 0.0


class SessionRecorder:
    """
    Observes live LMU session data each tick and builds a complete race record.
    After the race, call build_race_data() to get the payload for Stint Master.
    """

    def __init__(self):
        self._drivers: Dict[str, DriverRecord] = {}
        self._driver_changes: List[Dict] = []
        self._track_name: str = ""
        self._event_name: str = ""
        self._race_date: str = ""
        self._race_duration_minutes: float = 0.0
        self._session_start_time: Optional[float] = None
        self._last_session: Optional[SessionLiveData] = None
        self._prev_drivers: Dict[str, DriverLiveData] = {}

    def tick(self, session: SessionLiveData):
        """Call this every ~500ms with the latest session data."""
        if not session.connected:
            return

        # Record session metadata on first tick
        if self._session_start_time is None and session.elapsed_time > 0:
            self._session_start_time = time.time() - session.elapsed_time
            self._track_name = session.track_name
            self._event_name = session.session_name
            self._race_duration_minutes = session.end_time / 60.0
            from datetime import datetime, timezone
            self._race_date = datetime.now(timezone.utc).strftime("%Y/%m/%d %H:%M:%S")

        for d in session.drivers:
            if not d.name:
                continue

            if d.name not in self._drivers:
                self._drivers[d.name] = DriverRecord(
                    name=d.name,
                    vehicle_name=d.vehicle_name,
                    car_number=d.car_number,
                    car_class=d.car_class,
                    _last_laps_completed=d.laps_completed,
                    _last_fuel=d.fuel,
                    _lap_start_time=time.time(),
                )

            rec = self._drivers[d.name]
            rec.vehicle_name = d.vehicle_name
            rec.car_class    = d.car_class
            rec.last_position = d.position
            rec.pitstops      = d.pitstops

            prev = self._prev_drivers.get(d.name)

            # Detect new lap completion
            if prev and d.laps_completed > prev.laps_completed:
                lap_num = d.laps_completed
                lap_time = d.last_lap_time if d.last_lap_time > 30 else None

                # Detect pit lap: fuel jumped up significantly (refuelled)
                fuel_delta = d.fuel - prev.fuel
                is_pit_lap = fuel_delta > 0.05 or d.in_pits

                lap = LapRecord(
                    num=lap_num,
                    lap_time=lap_time,
                    fuel=d.fuel,
                    tire_wear_fl=d.tire_wear_fl,
                    tire_wear_fr=d.tire_wear_fr,
                    tire_wear_rl=d.tire_wear_rl,
                    tire_wear_rr=d.tire_wear_rr,
                    speed_ms=d.speed_ms,
                    is_pit_lap=is_pit_lap,
                )
                rec.laps.append(lap)
                rec._last_laps_completed = d.laps_completed
                rec._last_fuel = d.fuel

                # Update best lap
                if lap_time and (rec.best_lap_time == 0 or lap_time < rec.best_lap_time):
                    rec.best_lap_time = lap_time

        # Detect driver changes (same slot/vehicle, different driver name)
        # This is approximated by watching position changes vs prev tick
        if self._last_session:
            prev_names = {d.position: d.name for d in self._last_session.drivers if d.position > 0}
            curr_names = {d.position: d.name for d in session.drivers if d.position > 0}
            for pos, curr_name in curr_names.items():
                prev_name = prev_names.get(pos)
                if prev_name and prev_name != curr_name:
                    et = session.elapsed_time
                    vehicle = next((d.vehicle_name for d in session.drivers if d.name == curr_name), "")
                    self._driver_changes.append({
                        "et": round(et, 1),
                        "slot": pos,
                        "vehicle": vehicle,
                        "oldDriver": prev_name,
                        "newDriver": curr_name,
                    })

        self._prev_drivers = {d.name: d for d in session.drivers}
        self._last_session = session

    def build_race_data(self, uploaded_by: str = "desktop") -> Dict[str, Any]:
        """
        Build the race_data payload in the same format as the XML parser.
        Ready to POST directly to TeamEvent.race_data.
        """
        from datetime import datetime, timezone

        drivers_out = []
        for name, rec in self._drivers.items():
            if not rec.laps:
                continue

            # Build stints from pit laps
            stints = _build_stints(rec.laps)

            drivers_out.append({
                "name": rec.name,
                "teamName": "",
                "carNumber": rec.car_number,
                "carClass": rec.car_class,
                "carType": rec.vehicle_name,
                "vehName": rec.vehicle_name,
                "position": rec.last_position,
                "classPosition": rec.last_position,
                "gridPos": 0,
                "classGridPos": 0,
                "totalLaps": rec._last_laps_completed,
                "pitstops": rec.pitstops,
                "finishStatus": "Finished Normally" if rec.finish_status == "" else rec.finish_status,
                "finishTime": 0.0,
                "bestLapSec": round(rec.best_lap_time, 3),
                "bestLapNum": None,
                "stints": stints,
                "laps": [
                    {
                        "num": l.num,
                        "lapTime": round(l.lap_time, 3) if l.lap_time else None,
                        "fuel": round(l.fuel, 3),
                        "fuelUsed": 0.0,
                        "twfl": round(l.tire_wear_fl, 3),
                        "twfr": round(l.tire_wear_fr, 3),
                        "twrl": round(l.tire_wear_rl, 3),
                        "twrr": round(l.tire_wear_rr, 3),
                        "avgTireWear": round((1 - (l.tire_wear_fl + l.tire_wear_fr + l.tire_wear_rl + l.tire_wear_rr) / 4) * 100, 2),
                        "compound": "",
                        "isPitLap": l.is_pit_lap,
                    }
                    for l in rec.laps
                ],
            })

        # Sort by position
        drivers_out.sort(key=lambda d: d["position"] if d["position"] > 0 else 9999)

        return {
            "track": self._track_name,
            "eventName": self._event_name,
            "race_date": self._race_date,
            "raceDurationMinutes": round(self._race_duration_minutes),
            "drivers": drivers_out,
            "driverChanges": self._driver_changes,
            "uploaded_by": uploaded_by,
            "uploaded_at": datetime.now(timezone.utc).isoformat(),
            "source": "desktop_bridge",
        }


def _build_stints(laps: List[LapRecord]) -> List[Dict]:
    """Build stint summaries from lap records, splitting on pit laps."""
    stints = []
    stint_start = 0

    for i, lap in enumerate(laps):
        if lap.is_pit_lap or i == len(laps) - 1:
            end = i if lap.is_pit_lap else i
            stint_laps = laps[stint_start:end + 1]
            if not stint_laps:
                stint_start = i + 1
                continue

            valid_times = [l.lap_time for l in stint_laps if l.lap_time and l.lap_time > 60]
            avg_lap = sum(valid_times) / len(valid_times) if valid_times else 0

            fuel_start = stint_laps[0].fuel
            fuel_end   = stint_laps[-1].fuel
            fuel_used  = round(max(0, fuel_start - fuel_end), 3)

            wear_end = (1 - (stint_laps[-1].tire_wear_fl + stint_laps[-1].tire_wear_fr +
                              stint_laps[-1].tire_wear_rl + stint_laps[-1].tire_wear_rr) / 4) * 100

            stints.append({
                "stintNumber": len(stints) + 1,
                "startLap": stint_laps[0].num,
                "endLap": stint_laps[-1].num,
                "laps": len(stint_laps),
                "avgLapTime": round(avg_lap, 3),
                "fuelStart": round(fuel_start, 3),
                "fuelEnd": round(fuel_end, 3),
                "fuelUsed": fuel_used,
                "tireWearStart": 0.0,
                "tireWearEnd": round(wear_end, 2),
                "compound": "",
            })
            stint_start = i + 1

    return stints
