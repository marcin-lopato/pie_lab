# 5. Session explorer (browser view)

A read-only Streamlit page for looking at recorded sensor sessions. It never writes to
`output/` and does not change how the collector works. Logic lives in `session_data.py`
(standard library only); `dashboard.py` only draws.

## Run it

Use Python 3.11+ for the page (the collector itself needs only the standard library).
Install the package with its `dashboard` extra (Streamlit), then start the page from the
project folder:

```bash
python -m pip install -e .[dashboard]
room-dashboard
```

`room-dashboard` (in `src/room_sensors/launch.py`) runs
`streamlit run dashboard.py --server.address=127.0.0.1` for you. The default folder is
`output/sessions` in the folder you start it from; to read another one, name it:
`room-dashboard path/to/sessions`. Streamlit options go first, in `--name=value` form,
e.g. `room-dashboard --server.port=8600 path/to/sessions`.

Record something first, for example `room-run config/simulation_continuous.json`
(stop with Ctrl+C). A session that is still `running` refreshes by itself (see below).
The list of sessions is read when the page loads: press **Reload / rescan** in the sidebar
to pick up a session that was started after you opened the page. The selected session
stays selected.

## Views

| Tab | Question it answers |
|---|---|
| Room overview | What is going on in each room? One tile per series: latest value, mean, min, max over the whole session. |
| Compare rooms | One chart per unit on a shared UTC time axis, with a time-range slider. |
| Sensor health | Did a sensor go quiet? Readings, expected vs. median interval, gaps, status. |

## Rules worth knowing

- **Calibration.** Only the series chosen in `selection` is corrected (`scale × x + offset`,
  coefficients from `session.json`); it is labelled `calibrated: ×1.02, −0.4`. All other series
  are shown as recorded. `raw.jsonl` itself is never modified. If `session.json` is missing,
  the page says so and shows values as recorded.
- **Gap** = more than 2 × the expected interval between two readings of one series.
  **SILENT** = last reading older than 2 × the interval than the reference time (the newest
  reading of any series; *now* for a running session, so a killed collector shows up).
  **UNKNOWN** = interval not known, so nothing is judged. **NO DATA** = declared in the
  configuration but never recorded.
- For a running session the header shows how long ago `raw.jsonl` was last written.
- **Auto-refresh** (sidebar) re-reads the selected session every 2, 5, 10 or 30 s. It is on by
  default for `running` sessions and off for finished ones, which cannot change. It does not
  look for new sessions: use **Reload / rescan** for that.
- **Follow latest** (Compare tab) keeps the end of the time range on the newest data while the
  session grows; moving the slider turns it off.
- Unreadable lines are skipped and counted in a warning; a half-written last line of a running
  session is ignored silently. Charts show at most 20 000 points per series.
- The page has no authentication; keep it on `127.0.0.1`.

## Checks

```bash
python -m unittest discover -s checks -p "test_session_data.py" -v
```

The logic checks run with the standard library alone. The interface checks use Streamlit's
`AppTest` and are skipped when Streamlit is not installed.
