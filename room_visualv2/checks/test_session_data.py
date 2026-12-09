"""Checks for the session explorer: pure logic in session_data.py and a UI smoke test.

Run from the project folder:
    python -m unittest discover -s checks -p "test_session_data.py" -v
"""
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

try:
    from streamlit.testing.v1 import AppTest
except ImportError:  # the collector needs only the standard library; the dashboard is optional
    AppTest = None

import roompulse
from roompulse.records import UNITS
from roompulse.session_data import (Calibration, GAP_FACTOR, Reading, SessionMeta,
                                       apply_calibration, calibration_label, comfort_by_room,
                                       find_anomalies, find_gaps,
                                       read_meta, read_raw, reference_time, series_health,
                                       series_keys, series_stats, find_sessions, thin,
                                       utc_wall_clock)

LAB = ("laboratory", "station-01", "temperature")
T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def stamp(seconds: float) -> str:
    """ISO time `seconds` after T0."""
    return (T0 + timedelta(seconds=seconds)).isoformat()


def rec(seconds, room="laboratory", sensor="station-01", metric="temperature", value=20.0,
        unit=None) -> str:
    """One raw.jsonl line."""
    return json.dumps({"time": stamp(seconds) if isinstance(seconds, (int, float)) else seconds,
                       "room": room, "sensor_id": sensor, "metric": metric, "value": value,
                       "unit": unit or UNITS[metric]})


def sensor(room="laboratory", sensor_id="station-01", metric="temperature", interval=1.0):
    return {"room": room, "sensor_id": sensor_id, "metric": metric,
            "interval_seconds": interval, "mean": 20.0, "noise_std": 0.1, "seed": 1}


def meta_dict(status="completed", sensors=None, selection=LAB, calibration=None):
    """A session.json document shaped like the collector's."""
    sensors = [sensor()] if sensors is None else sensors
    config = {"mode": "simulation", "simulation": {"max_readings": None, "sensors": sensors},
              "selection": dict(zip(("room", "sensor_id", "metric"), selection)),
              "calibration": calibration or {"enabled": True, "scale": 1.02, "offset": -0.4}}
    return {"started_at": stamp(0), "status": status, "config": config,
            "records_saved": 0, "selected_records": 0}


def make_session(root: Path, name: str, lines: list, meta=None,
                 trailing_newline: bool = True) -> Path:
    """Create root/name/raw.jsonl (+ session.json when `meta` is given)."""
    session = Path(root) / name
    session.mkdir(parents=True)
    text = "\n".join(lines) + ("\n" if lines and trailing_newline else "")
    (session / "raw.jsonl").write_text(text, encoding="utf-8", newline="")
    if meta is not None:
        (session / "session.json").write_text(json.dumps(meta), encoding="utf-8")
    return session


class TempDirTestCase(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)


class LoadingChecks(TempDirTestCase):
    def test_reads_valid_lines_sorted_by_time(self):
        session = make_session(self.root, "s", [rec(5, value=3.0), rec(1, value=1.0), rec(3, value=2.0)])
        result = read_raw(session / "raw.jsonl")
        self.assertEqual([r.value for r in result.readings], [1.0, 2.0, 3.0])
        self.assertEqual(result.skipped, 0)
        self.assertEqual(result.readings[0].key, LAB)
        self.assertEqual(result.readings[0].unit, "C")
        self.assertEqual(result.readings[0].time, T0 + timedelta(seconds=1))

    def test_counts_bad_lines(self):
        lines = [rec(1), "not json", rec(2, unit="hPa"), rec("2026-01-01T00:00:00"), rec(3)]
        session = make_session(self.root, "s", lines)
        result = read_raw(session / "raw.jsonl")
        self.assertEqual(len(result.readings), 2)
        self.assertEqual(result.skipped, 3)

    def test_unterminated_last_line_is_silent_for_running_only(self):
        session = make_session(self.root, "s", [rec(1), '{"time": "2026-01-01T00:00'],
                               trailing_newline=False)
        path = session / "raw.jsonl"
        self.assertEqual(read_raw(path, running=True).skipped, 0)
        self.assertEqual(read_raw(path, running=False).skipped, 1)
        self.assertEqual(len(read_raw(path, running=True).readings), 1)

    def test_empty_file(self):
        session = make_session(self.root, "s", [])
        result = read_raw(session / "raw.jsonl")
        self.assertEqual((result.readings, result.skipped), ([], 0))

    def test_read_meta_full(self):
        office = ("office", "station-02", "temperature")
        sensors = [sensor(), sensor("office", "station-02", "temperature", None)]
        session = make_session(self.root, "s", [], meta_dict("completed", sensors))
        meta = read_meta(session)
        self.assertEqual(meta.status, "completed")
        self.assertEqual(meta.started_at, T0)
        self.assertEqual(meta.intervals, {LAB: 1.0, office: None})
        self.assertEqual(meta.selection, LAB)
        self.assertEqual((meta.calibration.enabled, meta.calibration.scale, meta.calibration.offset),
                         (True, 1.02, -0.4))

    def test_read_meta_missing_or_broken_file(self):
        missing = make_session(self.root, "a", [])
        self.assertEqual(read_meta(missing).status, "unknown")
        self.assertEqual(read_meta(missing).intervals, {})
        broken = make_session(self.root, "b", [])
        (broken / "session.json").write_text("{", encoding="utf-8")
        meta = read_meta(broken)
        self.assertEqual((meta.status, meta.intervals, meta.selection, meta.calibration),
                         ("unknown", {}, None, None))


OFFICE = ("office", "station-02", "temperature")


def reading(seconds, value, key=LAB, unit="C"):
    return Reading(T0 + timedelta(seconds=seconds), key, value, unit)


def meta(status="completed", intervals=None, selection=LAB, calibration=Calibration(True, 1.02, -0.4)):
    return SessionMeta(status=status, intervals=intervals or {}, selection=selection,
                       calibration=calibration)


class StatsChecks(unittest.TestCase):
    def test_calibration_only_for_selection(self):
        original = [reading(0, 20.0), reading(0, 20.0, OFFICE)]
        result = apply_calibration(original, meta())
        self.assertAlmostEqual(result[0].value, 1.02 * 20.0 - 0.4)
        self.assertEqual(result[1].value, 20.0)
        self.assertEqual(original[0].value, 20.0)

    def test_calibration_disabled_or_missing_leaves_values_raw(self):
        original = [reading(0, 20.0)]
        self.assertEqual(apply_calibration(original, meta(calibration=Calibration(False, 1.02, -0.4))), original)
        self.assertEqual(apply_calibration(original, meta(calibration=None)), original)

    def test_labels(self):
        self.assertEqual(calibration_label(meta(), LAB), "calibrated: ×1.02, −0.4")
        disabled = meta(calibration=Calibration(False, 1.02, -0.4))
        self.assertEqual(calibration_label(disabled, LAB), "raw (calibration disabled in this session)")
        self.assertIsNone(calibration_label(meta(), OFFICE))
        self.assertIsNone(calibration_label(SessionMeta(), LAB))

    def test_series_keys_include_declared_series_without_readings(self):
        keys = series_keys([reading(0, 1.0)], meta(intervals={LAB: 1.0, OFFICE: 1.0}))
        self.assertEqual(keys, [LAB, OFFICE])

    def test_stats_values(self):
        stats = series_stats([reading(0, 10.0), reading(2, 30.0), reading(1, 20.0)])[LAB]
        self.assertEqual((stats.count, stats.latest, stats.mean, stats.minimum, stats.maximum, stats.unit),
                         (3, 30.0, 20.0, 10.0, 30.0, "C"))

    def test_single_reading_stats(self):
        stats = series_stats([reading(0, 7.0)])[LAB]
        self.assertEqual((stats.count, stats.latest, stats.mean, stats.minimum, stats.maximum),
                         (1, 7.0, 7.0, 7.0, 7.0))


class AnomalyChecks(unittest.TestCase):
    def spiky(self):
        # Ten quiet readings and one spike: only the spike is beyond 2 SD.
        return [reading(i, 20.0 + (i % 2) * 0.1) for i in range(10)] + [reading(10, 30.0)]

    def test_returns_the_outlying_readings(self):
        found = find_anomalies(self.spiky())
        self.assertEqual([(r.time, r.value) for r in found], [(at(10), 30.0)])

    def test_count_matches_series_stats(self):
        readings = self.spiky() + [reading(i, 50.0, OFFICE) for i in range(5)]
        self.assertEqual(series_stats(readings)[LAB].anomalies, len(find_anomalies(readings)))

    def test_each_series_is_judged_on_its_own(self):
        # A humidity of 45 is far from the temperature mean but normal for humidity.
        readings = [reading(i, 20.0 + (i % 2) * 0.1) for i in range(10)]
        readings += [reading(i, 45.0 + (i % 2), HUM, "%") for i in range(10)]
        self.assertEqual(find_anomalies(readings), [])

    def test_flat_or_single_series_has_no_anomalies(self):
        self.assertEqual(find_anomalies([reading(i, 5.0) for i in range(5)]), [])
        self.assertEqual(find_anomalies([reading(0, 5.0)]), [])
        self.assertEqual(find_anomalies([]), [])

    def test_sorted_by_time_across_series(self):
        readings = self.spiky() + [reading(i, 1.0, OFFICE) for i in range(1, 11)] + [reading(0.5, 99.0, OFFICE)]
        times = [r.time for r in find_anomalies(readings)]
        self.assertEqual(times, sorted(times))
        self.assertEqual(len(times), 2)


HUM = ("laboratory", "station-01", "humidity")


class ComfortChecks(unittest.TestCase):
    def test_share_is_time_weighted(self):
        # In range for 0..3 s, out of range for 3..4 s: 3 of 4 seconds.
        readings = [reading(0, 21.0), reading(1, 22.0), reading(2, 23.0), reading(3, 26.0),
                    reading(4, 21.0)]
        (lab,) = comfort_by_room(readings, meta())
        self.assertEqual(lab.room, "laboratory")
        self.assertAlmostEqual(lab.share, 0.75)
        self.assertAlmostEqual(lab.judged_seconds, 4.0)
        self.assertEqual(lab.metrics, ("temperature",))

    def test_band_edges_are_inside(self):
        (lab,) = comfort_by_room([reading(0, 20.0), reading(1, 24.0), reading(2, 24.0)], meta())
        self.assertEqual(lab.share, 1.0)

    def test_both_metrics_must_be_in_range_at_once(self):
        # Temperature is always fine; humidity is too high from 2 s on.
        readings = [reading(t, 21.0) for t in range(5)]
        readings += [reading(0.5, 45.0, HUM, "%"), reading(2, 70.0, HUM, "%")]
        (lab,) = comfort_by_room(readings, meta())
        self.assertEqual(lab.metrics, ("humidity", "temperature"))
        self.assertAlmostEqual(lab.by_metric["temperature"], 1.0)
        self.assertAlmostEqual(lab.share, 0.5)  # 0..2 s of 0..4 s

    def test_one_percentage_per_room_and_other_metrics_ignored(self):
        readings = [reading(t, 21.0) for t in range(3)] + [reading(t, 26.0, OFFICE) for t in range(3)]
        readings += [reading(t, 1013.0, ("laboratory", "station-01", "pressure"), "hPa") for t in range(3)]
        result = comfort_by_room(readings, meta())
        self.assertEqual([(c.room, c.share) for c in result], [("laboratory", 1.0), ("office", 0.0)])

    def test_long_gaps_are_not_judged(self):
        # Expected every 1 s; the 10 s hole while out of range is left out.
        readings = [reading(0, 21.0), reading(1, 30.0), reading(2, 30.0), reading(12, 21.0),
                    reading(13, 21.0)]
        (lab,) = comfort_by_room(readings, meta(intervals={LAB: 1.0}))
        self.assertAlmostEqual(lab.judged_seconds, 3.0)
        self.assertAlmostEqual(lab.share, 2 / 3)  # 0..1 and 12..13 in, 1..2 out
        (unknown,) = comfort_by_room(readings, meta())  # interval unknown: the hole counts
        self.assertAlmostEqual(unknown.judged_seconds, 13.0)
        self.assertAlmostEqual(unknown.share, 2 / 13)

    def test_single_reading_or_no_comfort_metric(self):
        (lab,) = comfort_by_room([reading(0, 21.0)], meta())
        self.assertIsNone(lab.share)
        pressure = ("laboratory", "station-01", "pressure")
        self.assertEqual(comfort_by_room([reading(0, 1013.0, pressure, "hPa")], meta()), [])

    def test_custom_ranges(self):
        readings = [reading(0, 25.0), reading(1, 25.0)]
        (lab,) = comfort_by_room(readings, meta(), {"temperature": (24.5, 26.0)})
        self.assertEqual(lab.share, 1.0)


def at(seconds):
    return T0 + timedelta(seconds=seconds)


def regular(key, start, stop, step=1.0, unit="C"):
    """Readings every `step` seconds from start to stop inclusive."""
    count = int(round((stop - start) / step))
    return [reading(start + i * step, 1.0, key, unit) for i in range(count + 1)]


class HealthChecks(unittest.TestCase):
    def test_find_gaps_threshold(self):
        gaps = find_gaps([at(0), at(1), at(2.5), at(5.6)], 1.0)
        self.assertEqual(len(gaps), 1)
        self.assertEqual((gaps[0].start, gaps[0].end), (at(2.5), at(5.6)))
        self.assertAlmostEqual(gaps[0].duration_seconds, 3.1)
        self.assertEqual(find_gaps([at(0), at(2.0)], 1.0), [])  # exactly 2x is not a gap
        self.assertEqual(GAP_FACTOR, 2)

    def test_find_gaps_without_interval_or_with_one_point(self):
        self.assertEqual(find_gaps([at(0), at(100)], None), [])
        self.assertEqual(find_gaps([at(0)], 1.0), [])

    def test_duplicate_timestamps_are_not_gaps_and_do_not_crash(self):
        readings = [reading(0, 1.0), reading(0, 2.0), reading(1, 3.0)]
        health = series_health(readings, meta(intervals={LAB: 1.0}), at(1))[0]
        self.assertEqual(health.gaps, [])
        self.assertEqual(health.status, "ok")
        self.assertEqual(health.median_interval, 0.5)

    def test_reference_time_running_uses_now_others_use_last_reading(self):
        readings = [reading(0, 1.0), reading(7, 1.0)]
        self.assertEqual(reference_time(readings, meta("running"), at(100)), at(100))
        for status in ("completed", "interrupted", "failed", "unknown"):
            self.assertEqual(reference_time(readings, meta(status), at(100)), at(7))
        self.assertIsNone(reference_time([], meta("completed"), at(100)))

    def test_status_ok_gaps_silent(self):
        a = regular(LAB, 0, 20)
        b = regular(OFFICE, 0, 2) + regular(OFFICE, 10, 20)
        c = regular(HUM, 0, 10, unit="%")
        session = meta("completed", {LAB: 1.0, OFFICE: 1.0, HUM: 1.0})
        by_key = {h.key: h for h in series_health(a + b + c, session, at(500))}
        self.assertEqual(by_key[LAB].status, "ok")
        self.assertEqual(by_key[OFFICE].status, "gaps")
        self.assertEqual(len(by_key[OFFICE].gaps), 1)
        self.assertEqual(by_key[OFFICE].largest_gap_seconds, 8.0)
        self.assertEqual(by_key[HUM].status, "silent")
        self.assertEqual(by_key[HUM].last_time, at(10))

    def test_declared_series_without_readings_is_no_data(self):
        health = {h.key: h for h in series_health(regular(LAB, 0, 3), meta(intervals={LAB: 1.0, OFFICE: 1.0}), at(3))}
        self.assertEqual(health[OFFICE].status, "no data")
        self.assertEqual((health[OFFICE].count, health[OFFICE].last_time), (0, None))

    def test_unknown_interval_is_unknown_but_reports_median(self):
        readings = [reading(0, 1.0), reading(5, 1.0), reading(10, 1.0)]
        health = series_health(readings, meta(intervals={LAB: None}), at(10))[0]
        self.assertEqual((health.status, health.median_interval, health.gaps), ("unknown", 5.0, []))

    def test_series_not_in_config_is_unknown(self):
        health = series_health([reading(0, 1.0), reading(1, 1.0)], meta(intervals={}), at(1))[0]
        self.assertEqual(health.status, "unknown")

    def test_killed_running_session_makes_everything_silent(self):
        readings = regular(LAB, 0, 5) + regular(OFFICE, 0, 5)
        session = meta("running", {LAB: 1.0, OFFICE: 1.0})
        statuses = {h.status for h in series_health(readings, session, at(3600))}
        self.assertEqual(statuses, {"silent"})

    def test_single_reading_has_no_median_and_no_gap(self):
        health = series_health([reading(0, 1.0)], meta(intervals={LAB: 1.0}), at(0))[0]
        self.assertEqual((health.median_interval, health.largest_gap_seconds, health.status),
                         (None, None, "ok"))


def started(days, status="completed"):
    document = meta_dict(status)
    document["started_at"] = stamp(days * 86400)
    return document


class DiscoveryChecks(TempDirTestCase):
    def test_newest_first_and_label(self):
        make_session(self.root, "b_old", [rec(1), rec(2)], started(0))
        make_session(self.root, "a_new", [rec(1)], started(2, "running"))
        make_session(self.root, "c_mid", [], started(1, "failed"))
        sessions = find_sessions(self.root)
        self.assertEqual([s.path.name for s in sessions], ["a_new", "c_mid", "b_old"])
        self.assertEqual(sessions[2].label, "2026-01-01 00:00 UTC · completed · 2 records")
        self.assertEqual((sessions[0].status, sessions[0].records), ("running", 1))

    def test_directory_without_raw_is_ignored_and_missing_root_is_empty(self):
        (self.root / "empty_dir").mkdir()
        make_session(self.root, "real", [rec(1)], started(0))
        self.assertEqual([s.path.name for s in find_sessions(self.root)], ["real"])
        self.assertEqual(find_sessions(self.root / "nope"), [])

    def test_session_without_metadata_is_unknown_and_labelled_by_name(self):
        make_session(self.root, "20261118T071113_x", [rec(1)])
        info = find_sessions(self.root)[0]
        self.assertEqual(info.status, "unknown")
        self.assertEqual(info.label, "20261118T071113_x · unknown · 1 records")

    def test_thin_keeps_short_lists_and_samples_long_ones_evenly(self):
        self.assertEqual(thin(list(range(10)), 20000), list(range(10)))
        thinned = thin(list(range(100000)))
        self.assertEqual((len(thinned), thinned[0], thinned[-1]), (20000, 0, 99999))
        self.assertTrue(all(b > a for a, b in zip(thinned, thinned[1:])))


# The same dashboard.py that `roompulse-dashboard` launches: the imported package's copy.
DASHBOARD = Path(roompulse.__file__).with_name("dashboard.py")
HUMIDITY = ("laboratory", "station-01", "humidity")
PRESSURE = ("laboratory", "station-01", "pressure")


def four_series_lines(count=6, extra=()):
    lines = []
    for i in range(count):
        lines += [rec(i, value=20.0 + i / 5), rec(i, "office", "station-02", "temperature", 23.0),
                  rec(i, metric="humidity", value=45.0), rec(i, metric="pressure", value=1013.0)]
    return lines + list(extra)


def four_sensors():
    return [sensor(), sensor("office", "station-02", "temperature"),
            sensor(metric="humidity"), sensor(metric="pressure")]


@unittest.skipIf(AppTest is None, "streamlit is not installed (pip install -e .[dashboard])")
class DashboardSmokeChecks(TempDirTestCase):
    def setUp(self):
        super().setUp()
        patcher = patch.object(sys, "argv", ["dashboard.py", str(self.root)])
        patcher.start()
        self.addCleanup(patcher.stop)
        # AppTest runs without a browser; Streamlit's "missing ScriptRunContext" notice is noise here.
        for name in ("streamlit.runtime.scriptrunner_utils.script_run_context",
                     "streamlit.runtime.caching.cache_data_api"):
            logging.getLogger(name).setLevel(logging.ERROR)

    def open_app(self):
        return AppTest.from_file(str(DASHBOARD), default_timeout=60).run()

    def texts(self, at):
        found = []
        for group in (at.markdown, at.caption, at.info, at.warning, at.error, at.subheader, at.metric):
            found += [getattr(e, "value", "") or "" for e in group]
        return found

    def test_overview_shows_calibrated_values_grouped_by_room(self):
        good = meta_dict("completed", four_sensors())
        good["started_at"] = stamp(2 * 86400)
        make_session(self.root, "good", four_series_lines(6, ["oops"]), good)
        failed = meta_dict("failed", four_sensors())
        failed["started_at"] = stamp(86400)
        failed["error"] = "OSError: disk full"
        make_session(self.root, "bad", [rec(0)], failed)
        at = self.open_app()
        self.assertFalse(at.exception)
        options = at.sidebar.selectbox[0].options
        self.assertEqual(len(options), 2)
        self.assertIn("completed", options[0])
        self.assertIn("failed", options[1])
        self.assertLessEqual({"laboratory", "office"}, {s.value for s in at.subheader})
        lab_temp = [m for m in at.metric if "temperature" in m.label and "station-01" in m.label][0]
        self.assertEqual(lab_temp.value, f"{1.02 * 21.0 - 0.4:.2f} C")
        office = [m for m in at.metric if "station-02" in m.label][0]
        self.assertEqual(office.value, "23.00 C")
        self.assertTrue(any("calibrated: ×1.02" in t for t in self.texts(at)))
        self.assertTrue(any("skipped" in w.value for w in at.warning))

    def test_failed_session_shows_status_and_error(self):
        failed = meta_dict("failed", four_sensors())
        failed["error"] = "OSError: disk full"
        make_session(self.root, "bad", [rec(0)], failed)
        at = self.open_app()
        self.assertFalse(at.exception)
        self.assertTrue(any("disk full" in e.value for e in at.error))

    def test_no_sessions_message(self):
        at = self.open_app()
        self.assertFalse(at.exception)
        self.assertTrue(any("No sessions found" in i.value for i in at.info))

    def test_empty_session_shows_info_not_exception(self):
        make_session(self.root, "empty", [], meta_dict("running", four_sensors()))
        at = self.open_app()
        self.assertFalse(at.exception)
        self.assertTrue(any("no readings" in i.value for i in at.info))


    def charts(self, at):
        return at.get("vega_lite_chart")

    def test_compare_has_one_chart_per_unit_and_a_slider(self):
        make_session(self.root, "good", four_series_lines(), meta_dict("completed", four_sensors()))
        at = self.open_app()
        self.assertFalse(at.exception)
        self.assertEqual(len(self.charts(at)), 3)
        self.assertEqual(len(at.slider), 1)

    def test_overview_shows_comfort_per_room(self):
        make_session(self.root, "good", four_series_lines(), meta_dict("completed", four_sensors()))
        at = self.open_app()
        self.assertFalse(at.exception)
        comfort = [m.value for m in at.metric if m.label == "Time in comfort range"]
        self.assertEqual(comfort, ["100%", "100%"])  # laboratory, office (calibrated 21.0 → 21.02)
        self.assertTrue(any("no humidity sensor" in t for t in self.texts(at)))

    def test_compare_draws_anomalies_as_red_dots(self):
        lines = [rec(i, value=20.0 + (i % 2) * 0.1) for i in range(10)] + [rec(10, value=30.0)]
        make_session(self.root, "spike", lines, meta_dict("completed"))
        at = self.open_app()
        self.assertFalse(at.exception)
        spec = json.loads(self.charts(at)[0].proto.spec)
        self.assertIn("layer", spec)
        marks = [layer["mark"] for layer in spec["layer"]]
        self.assertTrue(any(isinstance(m, dict) and m.get("color") == "red" for m in marks))
        self.assertTrue(any("1 anomaly in range" in t for t in self.texts(at)))

    def test_compare_without_anomalies_has_no_dots(self):
        make_session(self.root, "quick", [rec(i) for i in range(4)], meta_dict("completed"))
        at = self.open_app()
        self.assertFalse(at.exception)
        self.assertNotIn("layer", json.loads(self.charts(at)[0].proto.spec))

    def test_compare_time_axis_uses_24_hour_clock(self):
        # Vega's default "%I:%M" would label 00:03 UTC as "12:03" (no AM/PM shown).
        spiky = [rec(i, value=20.0 + (i % 2) * 0.1) for i in range(10)] + [rec(10, value=30.0)]
        for name, lines in (("plain", [rec(i) for i in range(4)]), ("layered", spiky)):
            root = self.root / name
            root.mkdir()
            make_session(root, "s", lines, meta_dict("completed"))
            with patch.object(sys, "argv", ["dashboard.py", str(root)]):
                at = AppTest.from_file(str(DASHBOARD), default_timeout=60).run()
            self.assertFalse(at.exception)
            spec = json.loads(self.charts(at)[0].proto.spec)
            parts = spec.get("layer", [spec])
            formats = {part["encoding"]["x"].get("axis", {}).get("format") for part in parts}
            self.assertEqual(formats, {"%H:%M"}, name)

    def test_compare_single_series_session_has_one_chart(self):
        make_session(self.root, "quick", [rec(i) for i in range(4)], meta_dict("completed"))
        at = self.open_app()
        self.assertFalse(at.exception)
        self.assertEqual(len(self.charts(at)), 1)

    def test_compare_single_instant_session_does_not_break_the_slider(self):
        make_session(self.root, "one", [rec(0)], meta_dict("completed"))
        at = self.open_app()
        self.assertFalse(at.exception)
        self.assertEqual(len(at.slider), 1)

    def health_rows(self, at):
        frame = at.dataframe[0].value
        return {row["Series"]: row for _, row in frame.iterrows()}

    def test_health_shows_gaps(self):
        lines = [rec(i) for i in list(range(6)) + list(range(20, 26))]
        make_session(self.root, "gappy", lines, meta_dict("completed"))
        at = self.open_app()
        self.assertFalse(at.exception)
        row = self.health_rows(at)["laboratory / station-01 / temperature"]
        self.assertEqual(row["Status"], "GAPS")
        self.assertEqual(row["Gaps"], 1)
        self.assertEqual(row["Largest gap [s]"], 15.0)

    def test_health_without_metadata_is_unknown(self):
        make_session(self.root, "nometa", four_series_lines())
        at = self.open_app()
        self.assertFalse(at.exception)
        self.assertEqual({r["Status"] for r in self.health_rows(at).values()}, {"UNKNOWN"})

    def test_health_declared_series_without_readings_is_no_data(self):
        make_session(self.root, "partial", [rec(i) for i in range(4)],
                     meta_dict("completed", four_sensors()))
        at = self.open_app()
        self.assertFalse(at.exception)
        rows = self.health_rows(at)
        self.assertEqual(rows["office / station-02 / temperature"]["Status"], "NO DATA")
        self.assertEqual(rows["laboratory / station-01 / temperature"]["Status"], "OK")

    def test_health_running_session_with_old_data_is_silent(self):
        make_session(self.root, "dead", [rec(i) for i in range(4)], meta_dict("running"))
        at = self.open_app()
        self.assertFalse(at.exception)
        self.assertEqual(self.health_rows(at)["laboratory / station-01 / temperature"]["Status"], "SILENT")
        self.assertTrue(any("Last write to raw.jsonl" in t for t in self.texts(at)))

    def test_auto_refresh_defaults_follow_session_status(self):
        make_session(self.root, "live", [rec(i) for i in range(3)], meta_dict("running"))
        running = self.open_app()
        self.assertFalse(running.exception)
        self.assertEqual(running.sidebar.checkbox[0].label, "Auto-refresh")
        self.assertTrue(running.sidebar.checkbox[0].value)
        self.assertEqual(running.sidebar.selectbox[1].options, ["2 s", "5 s", "10 s", "30 s"])
        done_root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(done_root, ignore_errors=True))
        make_session(done_root, "done", [rec(i) for i in range(3)], meta_dict("completed"))
        with patch.object(sys, "argv", ["dashboard.py", str(done_root)]):
            completed = self.open_app()
        self.assertFalse(completed.sidebar.checkbox[0].value)

    def test_new_readings_appear_after_a_rerun(self):
        session = make_session(self.root, "live", [rec(0, value=10.0)], meta_dict("running"))
        at = self.open_app()
        first = [m for m in at.metric if "temperature" in m.label][0].value
        with (session / "raw.jsonl").open("a", encoding="utf-8", newline="") as stream:
            stream.write(rec(1, value=50.0) + "\n")
        at.run()
        latest = [m for m in at.metric if "temperature" in m.label][0].value
        self.assertEqual(first, f"{1.02 * 10.0 - 0.4:.2f} C")
        self.assertEqual(latest, f"{1.02 * 50.0 - 0.4:.2f} C")

    def test_moving_the_slider_turns_follow_latest_off(self):
        make_session(self.root, "live", [rec(i) for i in range(10)], meta_dict("running"))
        at = self.open_app()
        follow = [c for c in at.checkbox if c.label == "Follow latest"][0]
        self.assertTrue(follow.value)
        at.slider[0].set_value((T0 + timedelta(seconds=2), T0 + timedelta(seconds=8))).run()
        follow = [c for c in at.checkbox if c.label == "Follow latest"][0]
        self.assertFalse(follow.value)
        self.assertEqual(at.slider[0].value, (T0 + timedelta(seconds=2), T0 + timedelta(seconds=8)))

    def test_follow_latest_moves_the_end_of_the_range_to_new_data(self):
        session = make_session(self.root, "live", [rec(i) for i in range(5)], meta_dict("running"))
        at = self.open_app()
        with (session / "raw.jsonl").open("a", encoding="utf-8", newline="") as stream:
            stream.write(rec(20) + "\n")
        at.run()
        self.assertEqual(at.slider[0].value[1], T0 + timedelta(seconds=20))


@unittest.skipIf(AppTest is None, "streamlit is not installed (pip install -e .[dashboard])")
class DashboardReviewChecks(TempDirTestCase):
    """Behaviour found by the final review; kept apart so the two groups stay readable."""

    def setUp(self):
        super().setUp()
        patcher = patch.object(sys, "argv", ["dashboard.py", str(self.root)])
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("streamlit.runtime.scriptrunner_utils.script_run_context",
                     "streamlit.runtime.caching.cache_data_api"):
            logging.getLogger(name).setLevel(logging.ERROR)

    def open_app(self):
        return AppTest.from_file(str(DASHBOARD), default_timeout=60).run()

    def texts(self, at):
        found = []
        for group in (at.markdown, at.caption, at.info, at.warning, at.error, at.subheader):
            found += [getattr(e, "value", "") or "" for e in group]
        return found

    def banner_texts(self, at):
        """Texts drawn above the tabs, i.e. the session banner."""
        found = []

        def walk(block):
            for element in block.children.values():
                if element.type == "tab_container":
                    return True  # stop: everything after this is inside the tabs
                if hasattr(element, "children"):
                    if walk(element):
                        return True
                else:
                    found.append(getattr(element, "value", "") or "")
            return False

        walk(at.main)
        return found

    def test_selected_session_survives_rescan_while_another_session_grows(self):
        old, live = meta_dict("completed"), meta_dict("running")
        live["started_at"] = stamp(86400)
        make_session(self.root, "old", [rec(i) for i in range(3)], old)
        live_dir = make_session(self.root, "live", [rec(0)], live)
        at = self.open_app()
        at.sidebar.selectbox[0].select_index(1).run()
        self.assertIn("Session old", [s.value for s in at.subheader])
        with (live_dir / "raw.jsonl").open("a", encoding="utf-8", newline="") as stream:
            stream.write(rec(1) + "\n")
        at.sidebar.button[0].click().run()
        self.assertIn("Session old", [s.value for s in at.subheader])

    def test_every_session_choice_takes_effect_on_the_first_click(self):
        for number, name in enumerate(["a", "b", "c"]):  # c is the newest and listed first
            started = meta_dict("completed")
            started["started_at"] = stamp(number * 86400)
            make_session(self.root, name, [rec(i) for i in range(3)], started)
        at = self.open_app()
        names = ["c", "b", "a"]  # order of the picker, newest first
        for index in [1, 2, 0, 2, 1, 1, 0, 2]:
            at.sidebar.selectbox[0].select_index(index).run()
            self.assertIn(f"Session {names[index]}", [s.value for s in at.subheader],
                          f"choosing entry {index} did not take effect")

    def test_follow_latest_can_be_switched_back_on(self):
        make_session(self.root, "done", [rec(i) for i in range(10)], meta_dict("completed"))
        at = self.open_app()
        at.slider[0].set_value((T0 + timedelta(seconds=2), T0 + timedelta(seconds=5))).run()
        follow = lambda: [c for c in at.checkbox if c.label == "Follow latest"][0]
        self.assertFalse(follow().value)
        follow().set_value(True).run()
        self.assertEqual(at.slider[0].value[1], T0 + timedelta(seconds=9))

    def test_banner_shows_age_of_last_write_for_running_sessions_only(self):
        dead = make_session(self.root, "dead", [rec(i) for i in range(3)], meta_dict("running"))
        long_ago = time.time() - 3 * 3600
        os.utime(dead / "raw.jsonl", (long_ago, long_ago))
        at = self.open_app()
        self.assertTrue(any("Last write to raw.jsonl: 180 min ago" in t for t in self.banner_texts(at)))
        other = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(other, ignore_errors=True))
        make_session(other, "done", [rec(i) for i in range(3)], meta_dict("completed"))
        with patch.object(sys, "argv", ["dashboard.py", str(other)]):
            completed = self.open_app()
        self.assertFalse(any("Last write" in t for t in self.texts(completed)))

    def test_missing_session_json_is_explained(self):
        make_session(self.root, "nometa", four_series_lines())
        at = self.open_app()
        self.assertTrue(any("session.json is missing" in t for t in self.texts(at)))


class ChartTimeChecks(unittest.TestCase):
    def test_utc_wall_clock_drops_the_zone_after_converting_to_utc(self):
        warsaw = timezone(timedelta(hours=1))
        moment = datetime(2026, 1, 1, 1, 30, tzinfo=warsaw)
        self.assertEqual(utc_wall_clock(moment), datetime(2026, 1, 1, 0, 30))
        self.assertIsNone(utc_wall_clock(T0).tzinfo)


if __name__ == "__main__":
    unittest.main()
