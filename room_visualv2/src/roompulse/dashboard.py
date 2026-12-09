"""Session explorer: look at a recorded sensor session in the browser.

Run from the project folder (after `pip install -e .[dashboard]`):
    roompulse-dashboard [path/to/sessions]

launch.py starts Streamlit with this file. All logic lives in session_data.py;
this file only draws. Nothing is written to disk.
"""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

import altair as alt
import pandas as pd
import streamlit as st

from roompulse.session_data import (ANOMALY_SD, COMFORT_RANGES, apply_calibration,
                                       calibration_label, comfort_by_room, find_anomalies,
                                       find_sessions, read_meta, read_raw, series_health,
                                       series_keys, series_stats, thin, utc_wall_clock)


def sessions_root() -> Path:
    """First argument after `--`, else output/sessions in the current folder."""
    return Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd() / "output" / "sessions"


def _mtime(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


@st.cache_data(show_spinner=False, max_entries=4)  # a live session adds an entry per refresh
def _load(path: str, raw_mtime: int, raw_size: int, meta_mtime: int):
    """Cached on file stamps, so a growing raw.jsonl is read again when it changes."""
    directory = Path(path)
    meta = read_meta(directory)
    raw = read_raw(directory / "raw.jsonl", running=meta.status == "running")
    return apply_calibration(raw.readings, meta), meta, raw.skipped


def load_session(directory: Path):
    raw = directory / "raw.jsonl"
    return _load(str(directory), _mtime(raw), raw.stat().st_size, _mtime(directory / "session.json"))


def number(value: float) -> str:
    return f"{value:.2f}"


def render_banner(info, readings, meta, skipped, now):
    st.subheader(f"Session {info.path.name}")
    parts = [f"**{meta.status}**", f"{len(readings)} readings"]
    if readings:
        parts.append(f"{readings[0].time:%Y-%m-%d %H:%M:%S} → {readings[-1].time:%H:%M:%S} UTC")
    st.markdown(" · ".join(parts))
    if meta.error:
        st.error(f"Session ended with an error: {meta.error}")
    elif meta.status == "failed":
        st.error("Session ended with status failed.")
    if skipped:
        st.warning(f"{skipped} unreadable line(s) in raw.jsonl were skipped.")
    if meta.status == "unknown":
        st.caption("session.json is missing or unreadable: values are shown as recorded "
                   "(no calibration) and the expected sensor intervals are unknown.")
    if meta.status == "running":  # a killed collector leaves "running" behind; show the age
        stamp_ns = _mtime(info.path / "raw.jsonl")
        if stamp_ns:
            written = datetime.fromtimestamp(stamp_ns / 1e9, timezone.utc)
            st.caption(f"Last write to raw.jsonl: {int((now - written).total_seconds() // 60)} min ago")


def percent(share) -> str:
    return "n/a" if share is None else f"{share:.0%}"


COMFORT_UNITS = {"temperature": "°C", "humidity": "%"}


def comfort_bands_text() -> str:
    return " and ".join(f"{low:g}–{high:g} {COMFORT_UNITS.get(metric, '')} {metric}".strip()
                        for metric, (low, high) in COMFORT_RANGES.items())


def render_comfort(comfort):
    """One percentage for the room, with the per-metric shares underneath."""
    st.metric("Time in comfort range", percent(comfort.share))
    parts = [f"{metric} {percent(comfort.by_metric[metric])}" for metric in comfort.metrics]
    missing = [m for m in COMFORT_RANGES if m not in comfort.metrics]
    note = f" · no {', '.join(missing)} sensor, judged without it" if missing else ""
    st.caption(" · ".join(parts) + f" · over {comfort.judged_seconds / 60:.1f} min{note}")


def render_overview(readings, meta):
    stats = series_stats(readings)
    keys = series_keys(readings, meta)
    comfort = {c.room: c for c in comfort_by_room(readings, meta)}
    st.caption(f"Comfort range: {comfort_bands_text()} (all at the same time). Time between "
               "readings counts; gaps longer than 2 × the expected interval are left out.")
    for room in sorted({key[0] for key in keys}):
        st.subheader(room)
        if room in comfort:
            render_comfort(comfort[room])
        room_keys = [key for key in keys if key[0] == room]
        for start in range(0, len(room_keys), 4):
            chunk = room_keys[start:start + 4]
            for column, key in zip(st.columns(4)[:len(chunk)], chunk):
                label = f"{key[1]} · {key[2]}"
                with column:
                    if key not in stats:
                        st.metric(label, "no data")
                        continue
                    s = stats[key]
                    st.metric(label, f"{number(s.latest)} {s.unit}",
                              delta=f"{s.delta:+.2f} {s.unit} vs start")
                    st.caption(f"mean {number(s.mean)} · median {number(s.median)} · "
                               f"min {number(s.minimum)} – max {number(s.maximum)} · n={s.count}")
                    sd_text = number(s.sample_sd) if s.sample_sd is not None else "n/a"
                    st.caption(f"SD: {sd_text} · anomalies (>2 SD): {s.anomalies}")
                    note = calibration_label(meta, key)
                    if note:
                        st.caption(note)


def render_compare(readings, session="session"):
    """One chart per unit on a shared time range; each series keeps its own timestamps.

    "Follow latest" keeps the right end of the range on the newest data. Moving the slider
    switches it off and keeps the chosen range, because a growing session changes the
    slider's bounds and Streamlit would otherwise reset it to the full range.
    """
    slider_key, follow_key, range_key = (f"{name}:{session}" for name in ("time_range", "follow", "range"))
    first, last = readings[0].time, readings[-1].time
    if last <= first:
        last = first + timedelta(seconds=1)  # a slider needs a non-empty range

    def clamp(moment):
        return max(first, min(moment, last))

    def moved():
        st.session_state[follow_key] = False
        st.session_state[range_key] = st.session_state[slider_key]

    follow = st.checkbox("Follow latest", value=True, key=follow_key)
    chosen = st.session_state.get(range_key, (first, last))
    # Written before the slider exists: newer Streamlit versions let a keyed slider's stored
    # state win over `value=`, so the wanted range has to be put into the state itself.
    st.session_state[slider_key] = (clamp(chosen[0]), last if follow else clamp(chosen[1]))
    start, end = st.slider("Time range", min_value=first, max_value=last,
                           step=timedelta(seconds=1), format="YYYY-MM-DD HH:mm:ss",
                           key=slider_key, on_change=moved)
    if end >= last - timedelta(seconds=1):
        end = last  # the slider grid is whole seconds; never cut off the newest reading
    visible = [r for r in readings if start <= r.time <= end]
    # Judged on the whole session, so the dots match the counts in Room overview.
    anomalies = [r for r in find_anomalies(readings) if start <= r.time <= end]
    for unit in sorted({r.unit for r in readings}):
        by_series = {}
        for r in visible:
            if r.unit == unit:
                by_series.setdefault(r.key, []).append(r)
        metrics = sorted({k[2] for k in by_series} or {r.key[2] for r in readings if r.unit == unit})
        title = f"{' / '.join(metrics).capitalize()} [{unit}]"
        st.markdown(f"**{title}**")
        if not by_series:
            st.info("No readings in the selected time range.")
            continue
        rows = [(utc_wall_clock(r.time), r.value, f"{r.key[0]} / {r.key[1]}")
                for rows_ in by_series.values() for r in thin(rows_)]
        frame = pd.DataFrame(rows, columns=["time", "value", "series"])
        # 24-hour labels: Vega's default "%I:%M" shows 00:03 as "12:03" without AM/PM.
        x = alt.X("time:T", title="Time (UTC)", axis=alt.Axis(format="%H:%M"))
        y = alt.Y("value:Q", title=title, scale=alt.Scale(zero=False))
        chart = alt.Chart(frame).mark_line().encode(
            x=x, y=y, color=alt.Color("series:N", title="Series"),
            tooltip=["series", "time:T", "value:Q"])
        odd = [(utc_wall_clock(r.time), r.value, f"{r.key[0]} / {r.key[1]}")
               for r in anomalies if r.unit == unit]
        if odd:
            dots = alt.Chart(pd.DataFrame(thin(odd), columns=["time", "value", "series"])).mark_point(
                filled=True, color="red", size=60, opacity=1).encode(
                x=x, y=y, tooltip=["series", "time:T", "value:Q"])
            chart = chart + dots
        st.altair_chart(chart.properties(width="container", height=300))
        st.caption(f"{len(odd)} anomal{'y' if len(odd) == 1 else 'ies'} in range (red dots: "
                   f"more than {ANOMALY_SD} SD from the series' whole-session mean).")


STATUS_TEXT = {"ok": "OK", "gaps": "GAPS", "silent": "SILENT", "unknown": "UNKNOWN",
               "no data": "NO DATA"}


def seconds_text(value):
    return None if value is None else round(value, 2)


def render_health(readings, meta, now):
    """Per-series counts, intervals, gaps and status; answers 'did a sensor go quiet?'."""
    health = series_health(readings, meta, now)
    st.dataframe(pd.DataFrame([{
        "Series": " / ".join(h.key), "Status": STATUS_TEXT[h.status], "Readings": h.count,
        "Expected interval [s]": seconds_text(h.expected_interval),
        "Median interval [s]": seconds_text(h.median_interval),
        "Largest gap [s]": seconds_text(h.largest_gap_seconds), "Gaps": len(h.gaps),
        "Last reading": None if h.last_time is None else f"{h.last_time:%Y-%m-%d %H:%M:%S}"}
        for h in health]), hide_index=True)
    st.caption("A gap is more than 2 × the expected interval between consecutive readings. "
               "SILENT means the last reading is more than 2 × the interval older than the "
               "reference time (the newest reading of any series, or now for a running session). "
               "UNKNOWN means the expected interval is not known, so nothing is judged.")
    chosen = st.selectbox("Gaps of series", health, format_func=lambda h: " / ".join(h.key))
    if chosen is not None:
        if chosen.gaps:
            st.dataframe(pd.DataFrame([{"Start": f"{g.start:%Y-%m-%d %H:%M:%S}",
                                        "End": f"{g.end:%Y-%m-%d %H:%M:%S}",
                                        "Duration [s]": round(g.duration_seconds, 2)}
                                       for g in chosen.gaps]), hide_index=True)
        else:
            st.caption("No gaps for this series.")



def render_session(info):
    readings, meta, skipped = load_session(info.path)
    now = datetime.now(timezone.utc)
    render_banner(info, readings, meta, skipped, now)
    if not readings:
        st.info("This session has no readings yet.")
        return
    overview, compare, health = st.tabs(["Room overview", "Compare rooms", "Sensor health"])
    with overview:
        render_overview(readings, meta)
    with compare:
        render_compare(readings, session=info.path.name)
    with health:
        render_health(readings, meta, now)


def main():
    st.set_page_config(page_title="RoomPulse – session explorer", layout="wide")
    root = sessions_root()
    st.sidebar.title("RoomPulse")
    st.sidebar.caption("Session explorer")
    st.sidebar.button("Reload / rescan")  # any click reruns the script: rescans the folder
    sessions = find_sessions(root)
    if not sessions:
        st.info(f"No sessions found in {root}. Start the collector, then rescan.")
        return
    # Labels change as a session grows, which would reset a plain selectbox to the newest
    # session. Options are the folder paths; the choice is remembered by path.
    by_path = {str(s.path): s for s in sessions}
    paths = list(by_path)
    # No `index=` here: a changing default makes Streamlit treat the box as a new widget and
    # drop the click (every second choice was ignored). The state is written before the
    # widget exists instead; `remember` runs first when the user picks something.
    def remember():
        st.session_state["remembered_session"] = st.session_state["session_widget"]

    remembered = st.session_state.get("remembered_session")
    st.session_state["session_widget"] = remembered if remembered in by_path else paths[0]
    chosen = st.sidebar.selectbox("Session", paths, format_func=lambda p: by_path[p].label,
                                  key="session_widget", on_change=remember)
    st.session_state["remembered_session"] = chosen
    info = by_path[chosen]
    auto = st.sidebar.checkbox("Auto-refresh", value=info.status == "running",
                               key=f"auto:{info.path.name}")
    seconds = st.sidebar.selectbox("Every", [2, 5, 10, 30], index=1, format_func=lambda n: f"{n} s")
    st.sidebar.caption(f"Folder: {root}")
    # run_every=None means no timer; the fragment then reruns only on interaction.
    st.fragment(run_every=seconds if auto else None)(render_session)(info)


main()
