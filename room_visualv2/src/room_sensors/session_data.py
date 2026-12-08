"""Pure logic for the session explorer: load a recorded session and describe it.

Only the standard library plus this project's records.py and calibration.py are used,
so every function can be checked without Streamlit. Nothing here writes to disk.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import json
from pathlib import Path
from statistics import fmean, median, stdev

from room_sensors.calibration import calibrate_value
from room_sensors.records import parse_record

SeriesKey = tuple  # (room, sensor_id, metric)


@dataclass(frozen=True)
class Reading:
    time: datetime  # timezone-aware, UTC
    key: SeriesKey
    value: float
    unit: str


@dataclass(frozen=True)
class Calibration:
    enabled: bool
    scale: float
    offset: float


@dataclass(frozen=True)
class SessionMeta:
    status: str = "unknown"  # running | completed | interrupted | failed | unknown
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    intervals: dict | None = None  # SeriesKey -> expected seconds or None
    selection: SeriesKey | None = None
    calibration: Calibration | None = None

    def __post_init__(self):
        if self.intervals is None:
            object.__setattr__(self, "intervals", {})


@dataclass(frozen=True)
class RawRead:
    readings: list  # sorted by time (stable)
    skipped: int


def _parse_line(line: bytes) -> Reading:
    """Raise ValueError for anything that is not one valid reading."""
    record = parse_record(json.loads(line))
    return Reading(datetime.fromisoformat(record["time"]),
                   (record["room"], record["sensor_id"], record["metric"]),
                   record["value"], record["unit"])


def read_raw(path: Path, running: bool = False) -> RawRead:
    """Read raw.jsonl tolerantly: bad lines are counted, never fatal.

    A last line without a newline in a running session is probably still being
    written by the collector, so it is dropped silently when it does not parse.
    """
    data = Path(path).read_bytes()
    lines = data.split(b"\n")
    tail = lines.pop()  # b"" when the file ends with a newline
    readings, skipped = [], 0
    for line in lines:
        if not line.strip():
            continue
        try:
            readings.append(_parse_line(line))
        except ValueError:
            skipped += 1
    if tail.strip():
        try:
            readings.append(_parse_line(tail))
        except ValueError:
            if not running:
                skipped += 1
    readings.sort(key=lambda reading: reading.time)  # sort is stable
    return RawRead(readings, skipped)


def _key(row) -> SeriesKey | None:
    try:
        return (row["room"], row["sensor_id"], row["metric"])
    except (KeyError, TypeError):
        return None


def _number_or_none(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _time_or_none(value) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def read_meta(session_dir: Path) -> SessionMeta:
    """Read session.json; a missing or broken file gives status 'unknown'."""
    try:
        document = json.loads((Path(session_dir) / "session.json").read_text(encoding="utf-8"))
        config = document.get("config", {})
        if not isinstance(config, dict):
            config = {}
    except (OSError, ValueError, AttributeError):
        return SessionMeta()
    intervals = {}
    sensors = config.get("simulation", {}).get("sensors", []) if isinstance(
        config.get("simulation"), dict) else []
    for sensor in sensors if isinstance(sensors, list) else []:
        key = _key(sensor)
        if key is not None:
            intervals[key] = _number_or_none(sensor.get("interval_seconds"))
    calibration = None
    raw_cal = config.get("calibration")
    if isinstance(raw_cal, dict):
        scale, offset = _number_or_none(raw_cal.get("scale")), _number_or_none(raw_cal.get("offset"))
        if scale is not None and offset is not None:
            calibration = Calibration(bool(raw_cal.get("enabled")), scale, offset)
    status = document.get("status")
    error = document.get("error")
    return SessionMeta(
        status=status if isinstance(status, str) else "unknown",
        started_at=_time_or_none(document.get("started_at")),
        finished_at=_time_or_none(document.get("finished_at")),
        error=error if isinstance(error, str) else None,
        intervals=intervals, selection=_key(config.get("selection")),
        calibration=calibration)


def apply_calibration(readings: list, meta: SessionMeta) -> list:
    """Return corrected copies; only the configured selection series is corrected."""
    cal = meta.calibration
    if cal is None or not cal.enabled or meta.selection is None:
        return list(readings)
    return [replace(r, value=calibrate_value(r.value, cal.scale, cal.offset))
            if r.key == meta.selection else r for r in readings]


def calibration_label(meta: SessionMeta, key: SeriesKey) -> str | None:
    """Short note for the selection series; None for series without calibration."""
    cal = meta.calibration
    if cal is None or meta.selection is None or key != meta.selection:
        return None
    if not cal.enabled:
        return "raw (calibration disabled in this session)"
    sign = "−" if cal.offset < 0 else "+"
    return f"calibrated: ×{cal.scale:g}, {sign}{abs(cal.offset):g}"


def series_keys(readings: list, meta: SessionMeta) -> list:
    """Series seen in the data plus series declared in the session configuration."""
    return sorted({r.key for r in readings} | set(meta.intervals))


@dataclass(frozen=True)
class Stats:
    count: int
    latest: float
    mean: float
    minimum: float
    maximum: float
    unit: str
    median: float = 0.0
    sample_sd: float | None = None
    delta: float = 0.0
    anomalies: int = 0


ANOMALY_SD = 2  # a reading is an anomaly when it is more than this many SDs from its mean


def _by_series(readings: list) -> dict:
    """SeriesKey -> that series' readings, sorted by time."""
    grouped = {}
    for r in readings:
        grouped.setdefault(r.key, []).append(r)
    return {key: sorted(rows, key=lambda r: r.time) for key, rows in grouped.items()}


def _outside(values: list, factor: float) -> list:
    """Flags for values more than `factor` sample SDs from the mean; none without spread."""
    if len(values) < 2:
        return [False] * len(values)
    mean_val, sd_val = fmean(values), stdev(values)
    if sd_val <= 0:
        return [False] * len(values)
    return [abs(v - mean_val) > factor * sd_val for v in values]


def find_anomalies(readings: list, factor: float = ANOMALY_SD) -> list:
    """Readings more than `factor` SDs from their own series' whole-session mean, by time.

    Each series is judged against itself only: a humidity value is never compared with
    a temperature mean.
    """
    found = []
    for rows in _by_series(readings).values():
        found.extend(r for r, flag in zip(rows, _outside([r.value for r in rows], factor))
                     if flag)
    return sorted(found, key=lambda r: r.time)


def series_stats(readings: list) -> dict:
    """Whole-session statistics and anomaly counts per series."""
    result = {}
    for key, ordered in _by_series(readings).items():
        values = [r.value for r in ordered]
        result[key] = Stats(
            count=len(ordered),
            latest=ordered[-1].value,
            mean=fmean(values),
            minimum=min(values),
            maximum=max(values),
            unit=ordered[-1].unit,
            median=median(values),
            sample_sd=stdev(values) if len(values) >= 2 else None,
            delta=ordered[-1].value - ordered[0].value,
            anomalies=sum(_outside(values, ANOMALY_SD)),
        )
    return result


GAP_FACTOR = 2  # a gap or a silence is longer than this many expected intervals


@dataclass(frozen=True)
class Gap:
    start: datetime
    end: datetime
    duration_seconds: float


def find_gaps(times: list, interval: float | None, factor: float = GAP_FACTOR) -> list:
    """Gaps between consecutive sorted times longer than factor * interval."""
    if interval is None or interval <= 0:
        return []
    return [Gap(a, b, (b - a).total_seconds()) for a, b in zip(times, times[1:])
            if (b - a).total_seconds() > factor * interval]


def reference_time(readings: list, meta: SessionMeta, now: datetime) -> datetime | None:
    """Moment a series is compared with: now for a running session, else its last reading."""
    if meta.status == "running":
        return now
    return max((r.time for r in readings), default=None)


@dataclass(frozen=True)
class SeriesHealth:
    key: SeriesKey
    count: int
    expected_interval: float | None
    median_interval: float | None
    largest_gap_seconds: float | None
    gaps: list
    status: str  # ok | gaps | silent | unknown | no data
    last_time: datetime | None


def series_health(readings: list, meta: SessionMeta, now: datetime) -> list:
    """One entry per series: counts, intervals, gaps and a status."""
    reference = reference_time(readings, meta, now)
    times_by_key = {}
    for r in readings:
        times_by_key.setdefault(r.key, []).append(r.time)
    result = []
    for key in series_keys(readings, meta):
        times = sorted(times_by_key.get(key, []))
        interval = meta.intervals.get(key)
        if interval is not None and interval <= 0:
            interval = None
        deltas = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
        gaps = find_gaps(times, interval)
        last = times[-1] if times else None
        if not times:
            status = "no data"
        elif interval is None:
            status = "unknown"
        elif reference is not None and (reference - last).total_seconds() > GAP_FACTOR * interval:
            status = "silent"
        elif gaps:
            status = "gaps"
        else:
            status = "ok"
        result.append(SeriesHealth(key, len(times), interval, median(deltas) if deltas else None,
                                   max(deltas) if deltas else None, gaps, status, last))
    return result


# Inclusive comfort bands in the recorded units (°C and % relative humidity).
COMFORT_RANGES = {"temperature": (20.0, 24.0), "humidity": (30.0, 60.0)}


@dataclass(frozen=True)
class Comfort:
    room: str
    share: float | None          # 0..1 of the judged time with every band met; None if no time
    judged_seconds: float        # time covered by consecutive readings (long gaps excluded)
    by_metric: dict              # metric -> share for that band alone (or None)
    metrics: tuple               # comfort metrics this room actually reports


def _share_in_range(rows: list, ranges: dict, max_gap: float | None) -> tuple:
    """Time-weighted share during which the latest value of every series is in its band.

    Each reading holds until the next reading of the room. A stretch longer than
    `max_gap` seconds is not judged (nothing is known about it). Returns (share, seconds).
    """
    latest, inside, total = {}, 0.0, 0.0
    for current, following in zip(rows, rows[1:]):
        latest[current.key] = current.value
        seconds = (following.time - current.time).total_seconds()
        if seconds <= 0 or (max_gap is not None and seconds > max_gap):
            continue
        total += seconds
        if all(ranges[key[2]][0] <= value <= ranges[key[2]][1] for key, value in latest.items()):
            inside += seconds
    return (inside / total if total > 0 else None), total


def comfort_by_room(readings: list, meta: SessionMeta,
                    ranges: dict | None = None) -> list:
    """Per room: share of time inside the comfort bands, overall and per metric.

    Only rooms with at least one comfort metric are listed. A room that reports only
    temperature is judged on temperature alone (see `metrics`). Values should already
    be calibrated. Gaps longer than GAP_FACTOR x the slowest expected interval of the
    room's comfort series are left out; with no known interval nothing is left out.
    """
    ranges = COMFORT_RANGES if ranges is None else ranges
    rooms = {}
    for r in readings:
        if r.key[2] in ranges:
            rooms.setdefault(r.key[0], []).append(r)
    result = []
    for room in sorted(rooms):
        rows = sorted(rooms[room], key=lambda r: r.time)
        keys = {r.key for r in rows}
        intervals = [meta.intervals.get(k) for k in keys]
        known = [i for i in intervals if i is not None and i > 0]
        max_gap = GAP_FACTOR * max(known) if known and len(known) == len(intervals) else None
        share, seconds = _share_in_range(rows, ranges, max_gap)
        metrics = tuple(sorted({k[2] for k in keys}))
        by_metric = {m: _share_in_range([r for r in rows if r.key[2] == m], ranges, max_gap)[0]
                     for m in metrics}
        result.append(Comfort(room, share, seconds, by_metric, metrics))
    return result


@dataclass(frozen=True)
class SessionInfo:
    path: Path
    label: str
    status: str
    records: int
    started_at: datetime | None


def find_sessions(root: Path) -> list:
    """Subdirectories of `root` that hold a raw.jsonl, newest first."""
    root = Path(root)
    if not root.is_dir():
        return []
    sessions = []
    for directory in root.iterdir():
        raw = directory / "raw.jsonl"
        if not raw.is_file():
            continue
        meta = read_meta(directory)
        records = raw.read_bytes().count(b"\n")
        when = (meta.started_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
                if meta.started_at else directory.name)
        sessions.append(SessionInfo(directory, f"{when} · {meta.status} · {records} records",
                                    meta.status, records, meta.started_at))
    floor = datetime.min.replace(tzinfo=timezone.utc)
    sessions.sort(key=lambda s: (s.started_at is not None, s.started_at or floor, s.path.name),
                  reverse=True)
    return sessions


def thin(items: list, limit: int = 20000) -> list:
    """At most `limit` evenly spaced items, always keeping the first and the last."""
    if len(items) <= limit:
        return items
    limit = max(limit, 2)
    last = len(items) - 1
    return [items[i * last // (limit - 1)] for i in range(limit)]


def utc_wall_clock(moment: datetime) -> datetime:
    """UTC clock time without a zone, so a browser chart shows UTC instead of local time."""
    return moment.astimezone(timezone.utc).replace(tzinfo=None)
