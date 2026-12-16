"""macOS .app bundle entry point (built by `make app`, packaging/setup_app.py).

Double-clicking eleven13.app runs this script: it launches the emulator with
the tkinter GUI setup form by default (`--gui`), while any CLI flags passed on
the command line still go through and pre-fill the form:

    eleven13.app/Contents/MacOS/launcher            # GUI setup form
    eleven13.app/Contents/MacOS/launcher --machine 11/20 --debug

Pure stdlib; py2app only bundles it. app_argv() is unit-tested headless.
"""

from __future__ import annotations

import sys

from pdp11.main import main


def app_argv(argv: list[str]) -> list[str]:
    """Default to the GUI; any explicit CLI flags are passed through and
    pre-fill the setup form."""
    return ["--gui", *argv]


if __name__ == "__main__":
    raise SystemExit(main(app_argv(sys.argv[1:])))
