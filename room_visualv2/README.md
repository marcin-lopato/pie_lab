# RoomPulse

*Live insight into every room.* RoomPulse is a small Python project in three layers: read and calibrate sensor data from files, record
simulated paced sensors to disk, and look at the recordings in a browser. The code is an
installable package, `roompulse` (in `src/`), with three commands; there is no database and
no web service. The project, the package (`roompulse`) and its commands (`roompulse-*`) share
one name.

```text
files ──► select → calibrate → summary                      (roompulse-run, files mode)
sensors ► raw.jsonl ► select/calibrate ► window ► latest.json   (roompulse-run, simulation mode)
raw.jsonl + session.json ──► session explorer in the browser    (roompulse-dashboard)
```

## Install

From the project folder, once (a virtual environment is recommended):

```bash
python -m venv .venv            # optional; then .venv\Scripts\activate (Windows)
python -m pip install -e .      # the collector: standard library only
python -m pip install -e .[dashboard]   # the same, plus Streamlit for the browser view
```

`-e` (editable) installs a link to `src/roompulse/`, so your edits take effect without
reinstalling.

## Quick start

Run the commands from the project folder: the default `config/`, `data/` and `output/` are
looked up there. Paths *inside* a configuration file are resolved beside that file.

```bash
roompulse-run                                    # finite file example (config/example.json)
roompulse-run config/simulation_quick.json       # 10 simulated readings, 0.2 s apart
roompulse-run config/simulation_continuous.json  # four channels until Ctrl+C
roompulse-finite                                 # the first, setting-free assignment
```

`python -m roompulse [config.json]` is the same as `roompulse-run`.

Recordings go to `output/sessions/<timestamp>_<id>/`:

| File | Content |
|---|---|
| `raw.jsonl` | every reading of every channel, **before** calibration (the archive) |
| `session.json` | settings, status (`running` / `completed` / `interrupted` / `failed`), counts |
| `latest.json` | the selected series: bounded window, points and statistics (replaced, not appended) |
| `offline_config.json` | ready-made configuration that re-analyses the recording: `roompulse-run <path>` |

## Session explorer (browser view)

A read-only Streamlit page (Python 3.11+, optional) for looking at the recordings:

```bash
roompulse-dashboard                   # sessions in ./output/sessions, on 127.0.0.1
roompulse-dashboard path/to/sessions  # another folder
```

Pick a session in the sidebar, then switch between three views: **Room overview** (per room the
share of time in the comfort range, 20–24 °C and 30–60 % humidity; per series the latest value,
change since the start, mean, median, min, max, SD and anomaly count), **Compare rooms** (one
chart per unit on a shared time axis with a time-range slider; anomalies, readings more than
2 SD from their series' mean, are red dots) and **Sensor health** (readings, gaps and silent
sensors against the expected interval). Values are shown after calibration for the series that
has coefficients; the others are shown as recorded.

To watch a recording live, start a collector in one terminal and the page in another. A session
that is still `running` refreshes itself (**Auto-refresh**, every 2 to 30 s). A session started
after you opened the page appears after **Reload / rescan**.

Details: [docs/05_DASHBOARD.md](docs/05_DASHBOARD.md).

## Layout

All modules are in `src/roompulse/`:

| Path | Role |
|---|---|
| `run.py`, `run_finite.py` | entry points (`roompulse-run`, `roompulse-finite`): configured run (files or simulation) and the first, setting-free assignment |
| `__main__.py`, `launch.py` | `python -m roompulse`; `roompulse-dashboard` (starts Streamlit with `dashboard.py`) |
| `configuration.py`, `run_configuration.py`, `logging_service.py` | JSON validation, path resolution, logging |
| `records.py`, `readers.py`, `storage.py` | the reading record, CSV/JSON/JSONL readers and writers |
| `calibration.py`, `analysis.py`, `processing.py` | `scale × x + offset`, statistics, the pure processing core |
| `simulation.py`, `streaming.py`, `recording.py` | paced generators, lazy selection and windows, session files |
| `file_workflow.py`, `run_stream.py` | the two workflows behind `run.py` |
| `session_data.py`, `dashboard.py` | session explorer: logic (standard library) and Streamlit page |
| `pyproject.toml` | package metadata, the `dashboard` extra and the three commands |
| `config/` | example configurations; `data/` example datasets (including a broken CSV) |
| `checks/` | `unittest` checks |
| `docs/` | numbered handouts, 01 to 06 |
| `guides/` | longer reference guides and solutions |

## Checks

```bash
python -m unittest discover -s checks -p "test_*.py"
```

The checks import the installed package, so install it first (`pip install -e .[dashboard]`).
On Windows one check (Ctrl+C through a POSIX signal) is skipped. The dashboard's interface
checks need Streamlit and are skipped without it.

## Documentation

1. [docs/01_START_HERE.md](docs/01_START_HERE.md): the generator extension at a glance
2. [docs/02_GENERATORS_STEP_BY_STEP.md](docs/02_GENERATORS_STEP_BY_STEP.md): tasks G1 to G6
3. [docs/03_CONFIG_AND_RUNNING.md](docs/03_CONFIG_AND_RUNNING.md): configuration files and run modes
4. [docs/04_RECORDING_AND_OFFLINE.md](docs/04_RECORDING_AND_OFFLINE.md): session files and offline analysis
5. [docs/05_DASHBOARD.md](docs/05_DASHBOARD.md): the session explorer
6. [docs/06_TASK_CHECKLIST.md](docs/06_TASK_CHECKLIST.md): completion criteria

Reference guides in `guides/`: `STUDENT_GUIDE.md` and `EXTENSION_1.md` (earlier assignments),
`SOLUTIONS.md` and `GENERATOR_SOLUTIONS.md` (explanations), `DATA_CONTRACT.md` (record format),
`PROGRESS.md` (task map).

Only the collector (`roompulse-run`) writes sessions; one writer per session folder. The browser view
has no authentication, so keep it on `127.0.0.1`.
