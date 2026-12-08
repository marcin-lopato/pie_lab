# Room sensors

A small Python project in three layers: read and calibrate sensor data from files, record
simulated paced sensors to disk, and look at the recordings in a browser. It is a folder,
not an installable package (no `pyproject.toml`, no database, no web service).

```text
files ──► select → calibrate → summary                      (run.py, files mode)
sensors ► raw.jsonl ► select/calibrate ► window ► latest.json   (run.py, simulation mode)
raw.jsonl + session.json ──► session explorer in the browser    (dashboard.py)
```

## Quick start

The collector needs only the Python standard library.

```bash
python run.py                                  # finite file example (config/example.json)
python run.py config/simulation_quick.json     # 10 simulated readings, 0.2 s apart
python run.py config/simulation_continuous.json  # four channels until Ctrl+C
```

Recordings go to `output/sessions/<timestamp>_<id>/`:

| File | Content |
|---|---|
| `raw.jsonl` | every reading of every channel, **before** calibration (the archive) |
| `session.json` | settings, status (`running` / `completed` / `interrupted` / `failed`), counts |
| `latest.json` | the selected series: bounded window, points and statistics (replaced, not appended) |
| `offline_config.json` | ready-made configuration that re-analyses the recording: `python run.py <path>` |

## Session explorer (browser view)

A read-only Streamlit page (Python 3.11+, optional) for looking at the recordings:

```bash
python -m pip install -r requirements-dashboard.txt
python -m streamlit run dashboard.py --server.address=127.0.0.1
```

Pick a session in the sidebar, then switch between three views: **Room overview** (latest value,
mean, min, max per series), **Compare rooms** (one chart per unit on a shared time axis with a
time-range slider) and **Sensor health** (readings, gaps and silent sensors against the expected
interval). Values are shown after calibration for the series that has coefficients; the others
are shown as recorded.

To watch a recording live, start a collector in one terminal and the page in another. A session
that is still `running` refreshes itself (**Auto-refresh**, every 2 to 30 s). A session started
after you opened the page appears after **Reload / rescan**.

Details: [docs/05_DASHBOARD.md](docs/05_DASHBOARD.md).

## Layout

| Path | Role |
|---|---|
| `run.py`, `run_finite.py` | entry points: configured run (files or simulation) and the first, setting-free assignment |
| `configuration.py`, `run_configuration.py`, `logging_service.py` | JSON validation, path resolution, logging |
| `records.py`, `readers.py`, `storage.py` | the reading record, CSV/JSON/JSONL readers and writers |
| `calibration.py`, `analysis.py`, `processing.py` | `scale × x + offset`, statistics, the pure processing core |
| `simulation.py`, `streaming.py`, `recording.py` | paced generators, lazy selection and windows, session files |
| `file_workflow.py`, `run_stream.py` | the two workflows behind `run.py` |
| `session_data.py`, `dashboard.py` | session explorer: logic (standard library) and Streamlit page |
| `config/` | example configurations; `data/` example datasets (including a broken CSV) |
| `checks/` | `unittest` checks |
| `docs/` | numbered handouts, 01 to 06 |
| `guides/` | longer reference guides and solutions |

## Checks

```bash
python -m unittest discover -s checks -p "test_*.py"
```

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

Only the collector (`run.py`) writes sessions; one writer per session folder. The browser view
has no authentication, so keep it on `127.0.0.1`.
