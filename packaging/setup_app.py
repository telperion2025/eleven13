"""py2app build script for the macOS .app bundle — run ONLY on macOS:

    make app          # = uv run --extra app python packaging/setup_app.py py2app
    # -> dist/eleven13.app   (double-click opens the GUI setup form)

py2app is a build-time-only tool ([project.optional-dependencies] app extra,
marker sys_platform == 'darwin'); the built app and the emulator core remain
stdlib-only (spec §18.1). The 170 MB images/ media stay OUTSIDE the bundle —
attach them from disk via the setup form's Browse/Recent pickers.
"""

from __future__ import annotations

from setuptools import setup

APP = ["packaging/launcher.py"]

OPTIONS = {
    "py2app": {
        "packages": ["pdp11"],          # bundle the whole emulator package
        "includes": ["tkinter"],         # the GUI front end
        "plist": "packaging/Info.plist",
        "bdist_base": "/tmp/eleven13-py2app",
        "dist_dir": "dist",
        "optimize": 2,
    }
}

setup(
    name="eleven13",
    version="0.1.0",
    description="Modular DEC PDP-11 emulator: /03, /20, /70, /94",
    app=APP,
    options=OPTIONS,
)
