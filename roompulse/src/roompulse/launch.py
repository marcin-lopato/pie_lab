"""`roompulse-dashboard [path/to/sessions]`: start the session explorer on 127.0.0.1.

Streamlit runs a script file, not a function, so this launcher hands it the path
of dashboard.py inside the installed package. Extra Streamlit options go before
the sessions folder, e.g. `roompulse-dashboard --server.port=8600 output/sessions`.
"""
from pathlib import Path
import sys

DASHBOARD = Path(__file__).with_name("dashboard.py")


def main() -> None:
    try:
        from streamlit.web import cli as streamlit_cli
    except ImportError:
        raise SystemExit("The session explorer needs Streamlit: "
                         "python -m pip install -e .[dashboard]") from None
    options = [arg for arg in sys.argv[1:] if arg.startswith("--")]
    folders = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
    sys.argv = ["streamlit", "run", str(DASHBOARD), "--server.address=127.0.0.1",
                *options, "--", *folders]
    sys.exit(streamlit_cli.main())


if __name__ == "__main__":
    main()
