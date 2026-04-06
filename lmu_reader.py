"""
lmu_reader.py
Reads live telemetry from Le Mans Ultimate's native shared memory interface.
Based on the LMU SharedMemoryInterface header (Support/SharedMemoryInterface/).
Falls back to demo/mock data if LMU is not running.
"""

import ctypes
import ctypes.wintypes as wintypes
import struct
import sys
import time
from dataclasses import dataclass, field
from typing import Optional

# ── LMU Shared Memory constants ───────────────────────────────────────────────
LMU_TELEMETRY_MAP   = "$rFactor2TELEMETRY"
LMU_SCORING_MAP     = "$rFactor2SCORING"
LMU_RULES_MAP       = "$rFactor2RULES"
LMU_PITINFO_MAP     = "$rFactor2PITINFO"
LMU_WEATHER_MAP     = "$rFactor2WEATHER"
LMU_EXTENDED_MAP    = "$rFactor2EXTENDED"

MAX_MAPPED_VEHICLES  = 128
MAX_MAPPED_IDS       = 512

# ── Parsed data structures ────────────────────────────────────────────────────

@dataclass
class DriverLiveData:
    name: str = ""
    vehicle_name: str = ""
    car_number: str = ""
    car_class: str = ""
    position: int = 0
    class_position: int = 0
    laps_completed: int = 0
    best_lap_time: float = 0.0      # seconds
    last_lap_time: float = 0.0      # seconds
    current_lap_time: float = 0.0   # seconds, time elapsed in current lap
    sector1: float = 0.0
    sector2: float = 0.0
    fuel: float = 0.0               # 0.0 – 1.0 fraction remaining
    tire_wear_fl: float = 1.0       # 1.0 = new
    tire_wear_fr: float = 1.0
    tire_wear_rl: float = 1.0
    tire_wear_rr: float = 1.0
    in_pit: bool = False
    in_pits: bool = False           # currently in pit lane
    pitstops: int = 0
    speed_ms: float = 0.0           # m/s
    is_player: bool = False


@dataclass
class SessionLiveData:
    session_type: int = 0           # 0=test,1=practice,2=qual,3=warmup,4=race1..9
    session_name: str = ""
    track_name: str = ""
    elapsed_time: float = 0.0       # seconds since session start
    end_time: float = 0.0           # seconds, total session length
    time_remaining: float = 0.0     # seconds
    num_vehicles: int = 0
    game_phase: int = 0             # 0=before,1=warmup,2=parade,3=formation,4=racing,5=full_course,6=session_stopped,7=session_over
    drivers: list = field(default_factory=list)
    connected: bool = False


# ── Windows shared memory reader ─────────────────────────────────────────────

IS_WINDOWS = sys.platform == "win32"

def _open_mapping(name: str, size: int):
    """Open a Windows file mapping and return a pointer to its memory."""
    if not IS_WINDOWS:
        return None, None

    INVALID_HANDLE = wintypes.HANDLE(-1).value
    FILE_MAP_READ = 0x0004

    OpenFileMapping = ctypes.windll.kernel32.OpenFileMappingW
    OpenFileMapping.restype = wintypes.HANDLE
    OpenFileMapping.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]

    MapViewOfFile = ctypes.windll.kernel32.MapViewOfFile
    MapViewOfFile.restype = ctypes.c_void_p
    MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                               wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]

    handle = OpenFileMapping(FILE_MAP_READ, False, name)
    if not handle:
        return None, None

    ptr = MapViewOfFile(handle, FILE_MAP_READ, 0, 0, size)
    if not ptr:
        ctypes.windll.kernel32.CloseHandle(handle)
        return None, None

    return handle, ptr


def _read_bytes(ptr, offset: int, length: int) -> bytes:
    return bytes((ctypes.c_char * length).from_address(ptr + offset))


def _read_float(ptr, offset: int) -> float:
    return struct.unpack_from("<f", (ctypes.c_char * 4).from_address(ptr + offset))[0]


def _read_double(ptr, offset: int) -> float:
    return struct.unpack_from("<d", (ctypes.c_char * 8).from_address(ptr + offset))[0]


def _read_int32(ptr, offset: int) -> int:
    return struct.unpack_from("<i", (ctypes.c_char * 4).from_address(ptr + offset))[0]


def _read_uint32(ptr, offset: int) -> int:
    return struct.unpack_from("<I", (ctypes.c_char * 4).from_address(ptr + offset))[0]


def _read_string(ptr, offset: int, length: int) -> str:
    raw = _read_bytes(ptr, offset, length)
    return raw.split(b"\x00")[0].decode("utf-8", errors="replace").strip()


# ── Scoring memory layout offsets (rF2/LMU ScoringInfoV2) ────────────────────
# These match the LMU SharedMemoryInterface header layout.
# Header is 16 bytes: version(4) + numVehicles(4) + gamePhase(4) + flags(4)
# Then ScoringInfoV2 struct, then array of VehicleScoringInfoV2

SCORING_HEADER_VERSION  = 0
SCORING_NUM_VEHICLES    = 4
SCORING_GAME_PHASE      = 8

# ScoringInfoV2 starts at offset 16
SCORING_INFO_BASE       = 16
SI_TRACK_NAME           = 0     # char[64]
SI_SESSION              = 64    # int32
SI_CURRENT_ET           = 68    # double (elapsed seconds)
SI_END_ET               = 76    # double (session length in seconds)
SI_MAX_LAPS             = 84    # int32
SI_LAP_DIST             = 88    # double

# VehicleScoringInfoV2 struct size (approximate, based on LMU header)
VEHICLE_SCORING_SIZE    = 792   # bytes per vehicle entry
VEHICLES_ARRAY_OFFSET   = 16 + 256  # after header + ScoringInfo

# Per-vehicle offsets within VehicleScoringInfoV2
VS_DRIVER_NAME          = 0     # char[32]
VS_VEHICLE_NAME         = 32    # char[64]
VS_LAPS_COMPLETED       = 96    # int16 -> read as int32
VS_SECTOR               = 98    # signed char
VS_IN_PITS              = 99    # signed char
VS_CAR_CLASS            = 100   # char[8]
VS_RACE_LAPS            = 108   # int16
VS_BEST_LAP_TIME        = 112   # double
VS_LAST_LAP_TIME        = 120   # double
VS_CUR_LAP_TIME         = 128   # double (time in current lap)
VS_PITSTOPS             = 168   # int32 -- approx
VS_POSITION             = 172   # int32
VS_CLASS_POSITION       = 176   # int32
VS_IS_PLAYER            = 184   # int32 (1 = local player)
VS_FINISH_STATUS        = 188   # int32


# Telemetry header
TEL_HEADER_SIZE         = 16
TEL_NUM_VEHICLES        = 4
VEHICLE_TEL_SIZE        = 1088  # bytes per vehicle entry in telemetry
VT_FUEL                 = 24    # float: current fuel level (litres or fraction depending on build)
VT_FUEL_CAPACITY        = 28    # float
VT_SPEED                = 32    # float m/s
VT_TW_FL               = 116   # float: tire wear front left (1.0 = new)
VT_TW_FR               = 120
VT_TW_RL               = 124
VT_TW_RR               = 128


SCORING_MAP_SIZE = 1024 * 1024   # 1 MB
TELEMETRY_MAP_SIZE = 4 * 1024 * 1024  # 4 MB


class LMUReader:
    """
    Reads live data from LMU shared memory.
    Call read() every ~500ms to get the latest SessionLiveData.
    """

    def __init__(self):
        self._scoring_handle = None
        self._scoring_ptr = None
        self._tel_handle = None
        self._tel_ptr = None
        self._connected = False

    def connect(self) -> bool:
        """Try to open shared memory. Returns True if successful."""
        if not IS_WINDOWS:
            return False

        self._scoring_handle, self._scoring_ptr = _open_mapping(LMU_SCORING_MAP, SCORING_MAP_SIZE)
        self._tel_handle, self._tel_ptr = _open_mapping(LMU_TELEMETRY_MAP, TELEMETRY_MAP_SIZE)
        self._connected = self._scoring_ptr is not None
        return self._connected

    def disconnect(self):
        if IS_WINDOWS and self._scoring_ptr:
            ctypes.windll.kernel32.UnmapViewOfFile(self._scoring_ptr)
        if IS_WINDOWS and self._scoring_handle:
            ctypes.windll.kernel32.CloseHandle(self._scoring_handle)
        if IS_WINDOWS and self._tel_ptr:
            ctypes.windll.kernel32.UnmapViewOfFile(self._tel_ptr)
        if IS_WINDOWS and self._tel_handle:
            ctypes.windll.kernel32.CloseHandle(self._tel_handle)
        self._connected = False

    def read(self) -> SessionLiveData:
        """Read latest data. Returns a populated SessionLiveData."""
        session = SessionLiveData()

        if not self._connected or self._scoring_ptr is None:
            return session

        try:
            ptr = self._scoring_ptr

            num_vehicles = _read_int32(ptr, SCORING_NUM_VEHICLES)
            game_phase   = _read_int32(ptr, SCORING_GAME_PHASE)

            track_name   = _read_string(ptr, SCORING_INFO_BASE + SI_TRACK_NAME, 64)
            session_type = _read_int32(ptr, SCORING_INFO_BASE + SI_SESSION)
            elapsed_time = _read_double(ptr, SCORING_INFO_BASE + SI_CURRENT_ET)
            end_time     = _read_double(ptr, SCORING_INFO_BASE + SI_END_ET)

            session.track_name    = track_name
            session.session_type  = session_type
            session.elapsed_time  = max(0.0, elapsed_time)
            session.end_time      = max(0.0, end_time)
            session.time_remaining = max(0.0, end_time - elapsed_time)
            session.num_vehicles  = max(0, num_vehicles)
            session.game_phase    = game_phase
            session.connected     = True

            session_names = {0: "Test", 1: "Practice", 2: "Qualifying", 3: "Warmup",
                             4: "Race", 5: "Race 2", 6: "Race 3"}
            session.session_name = session_names.get(session_type, f"Session {session_type}")

            # Read per-vehicle data
            drivers = []
            for i in range(min(num_vehicles, MAX_MAPPED_VEHICLES)):
                base = VEHICLES_ARRAY_OFFSET + i * VEHICLE_SCORING_SIZE
                d = DriverLiveData()
                d.name          = _read_string(ptr, base + VS_DRIVER_NAME, 32)
                d.vehicle_name  = _read_string(ptr, base + VS_VEHICLE_NAME, 64)
                d.car_class     = _read_string(ptr, base + VS_CAR_CLASS, 8)
                d.laps_completed = _read_int32(ptr, base + VS_LAPS_COMPLETED) & 0xFFFF  # int16
                d.in_pits       = bool(_read_bytes(ptr, base + VS_IN_PITS, 1)[0])
                d.best_lap_time = _read_double(ptr, base + VS_BEST_LAP_TIME)
                d.last_lap_time = _read_double(ptr, base + VS_LAST_LAP_TIME)
                d.current_lap_time = _read_double(ptr, base + VS_CUR_LAP_TIME)
                d.pitstops      = _read_int32(ptr, base + VS_PITSTOPS)
                d.position      = _read_int32(ptr, base + VS_POSITION)
                d.class_position = _read_int32(ptr, base + VS_CLASS_POSITION)
                d.is_player     = bool(_read_int32(ptr, base + VS_IS_PLAYER))

                # Read telemetry for fuel/tires if available
                if self._tel_ptr and i < MAX_MAPPED_VEHICLES:
                    tptr = self._tel_ptr
                    tbase = TEL_HEADER_SIZE + i * VEHICLE_TEL_SIZE
                    fuel_level    = _read_float(tptr, tbase + VT_FUEL)
                    fuel_capacity = _read_float(tptr, tbase + VT_FUEL_CAPACITY)
                    d.fuel        = (fuel_level / fuel_capacity) if fuel_capacity > 0 else 0.0
                    d.speed_ms    = _read_float(tptr, tbase + VT_SPEED)
                    d.tire_wear_fl = _read_float(tptr, tbase + VT_TW_FL)
                    d.tire_wear_fr = _read_float(tptr, tbase + VT_TW_FR)
                    d.tire_wear_rl = _read_float(tptr, tbase + VT_TW_RL)
                    d.tire_wear_rr = _read_float(tptr, tbase + VT_TW_RR)

                if d.name:
                    drivers.append(d)

            session.drivers = sorted(drivers, key=lambda x: x.position if x.position > 0 else 9999)

        except Exception as e:
            session.connected = False

        return session


# ── Mock reader for testing without LMU ──────────────────────────────────────

class MockLMUReader:
    """
    Generates realistic fake session data for testing the desktop app
    without LMU running. Simulates a 4h race with 3 drivers cycling stints.
    """

    MOCK_DRIVERS = [
        ("Ben Darrach",   "GT3", "94"),
        ("Karl Contout",  "GT3", "263"),
        ("Bruno Franc.",  "GT3", "20"),
    ]

    def __init__(self):
        self._start = time.time()
        self._lap_times = {}  # driver -> list of lap times recorded
        self._last_lap_check = {}

    def connect(self) -> bool:
        return True

    def disconnect(self):
        pass

    def read(self) -> SessionLiveData:
        elapsed = time.time() - self._start
        race_duration = 4 * 3600.0  # 4 hours

        session = SessionLiveData()
        session.connected      = True
        session.track_name     = "Sebring International Raceway"
        session.session_type   = 4
        session.session_name   = "Race"
        session.elapsed_time   = elapsed
        session.end_time       = race_duration
        session.time_remaining = max(0.0, race_duration - elapsed)
        session.game_phase     = 4  # racing
        session.num_vehicles   = len(self.MOCK_DRIVERS)

        stint_duration = 65 * 60.0  # 65 min stints
        lap_time_sec   = 122.5      # ~2:02 laps
        track_length_km = 5.82

        drivers = []
        for idx, (name, car_class, car_num) in enumerate(self.MOCK_DRIVERS):
            stint_offset = idx * (stint_duration / len(self.MOCK_DRIVERS))
            adjusted_elapsed = elapsed + stint_offset
            current_stint = int(adjusted_elapsed / stint_duration)
            time_in_stint = adjusted_elapsed % stint_duration

            d = DriverLiveData()
            d.name          = name
            d.vehicle_name  = f"Porsche 911 GT3 R #{car_num}"
            d.car_number    = car_num
            d.car_class     = car_class
            d.position      = idx + 1
            d.class_position = idx + 1
            d.laps_completed = int(elapsed / lap_time_sec) - idx * 2
            d.best_lap_time  = lap_time_sec - 0.5 + idx * 0.3
            d.last_lap_time  = lap_time_sec + (0.2 * (idx % 3))
            d.current_lap_time = elapsed % lap_time_sec
            d.pitstops       = current_stint
            d.in_pits        = (time_in_stint > (stint_duration - 30) and time_in_stint < stint_duration)
            d.fuel           = max(0.05, 1.0 - (time_in_stint / stint_duration) * 0.85)
            wear_pct         = min(0.35, (time_in_stint / stint_duration) * 0.35)
            d.tire_wear_fl   = 1.0 - wear_pct
            d.tire_wear_fr   = 1.0 - wear_pct * 0.95
            d.tire_wear_rl   = 1.0 - wear_pct * 0.9
            d.tire_wear_rr   = 1.0 - wear_pct * 0.85
            d.speed_ms       = 55.0 + (20.0 * ((idx + elapsed) % 3.0) / 3.0)
            d.is_player      = (idx == 0)
            drivers.append(d)

        session.drivers = drivers
        return session


def get_reader(mock: bool = False):
    """Return a connected LMUReader or MockLMUReader."""
    if mock or not IS_WINDOWS:
        r = MockLMUReader()
        r.connect()
        return r

    r = LMUReader()
    if r.connect():
        return r

    # LMU not running — fall back to mock
    print("[LMU] Shared memory not found. Using mock data.")
    m = MockLMUReader()
    m.connect()
    return m
