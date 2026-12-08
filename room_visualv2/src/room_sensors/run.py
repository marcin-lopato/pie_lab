"""Choose files or simulated sensors from JSON.

Run `room-run` (or `python -m room_sensors`) in the project folder for the finite
example, or pass one of the JSON files under config/. Importing this module starts
neither acquisition nor file writing.
"""
import argparse
import logging
from pathlib import Path

from room_sensors.file_workflow import run_files
from room_sensors.logging_service import configure_logging
from room_sensors.run_configuration import load_run_config
from room_sensors.run_stream import run_simulation

# Relative to the folder you run the command in, like every other CLI path.
DEFAULT_CONFIG = Path("config") / "example.json"
LOGGER = logging.getLogger(__name__)


def main(config_path: Path = DEFAULT_CONFIG) -> None:
    """Validate first, configure logging once, then choose one visible workflow."""
    config = load_run_config(config_path)
    configure_logging(config["logging"]["level"], config["logging"]["path"])
    LOGGER.info("Loaded configuration: %s", Path(config_path).resolve())
    if config["mode"] == "files":
        run_files(config)
    else:
        run_simulation(config)


def cli(argv: list[str] | None = None) -> None:
    """Command line entry point: `room-run [config.json]`."""
    parser = argparse.ArgumentParser(prog="room-run",
                                     description="Read a file or record paced sensor generators.")
    parser.add_argument("config", nargs="?", type=Path, default=DEFAULT_CONFIG,
                        help="JSON configuration (relative paths start in your terminal directory; "
                             "default: config/example.json)")
    args = parser.parse_args(argv)
    try:
        main(args.config)
    except (OSError, ValueError, NotImplementedError) as error:
        LOGGER.error("Run stopped: %s", error)
        raise SystemExit(1) from error


if __name__ == "__main__":
    cli()
