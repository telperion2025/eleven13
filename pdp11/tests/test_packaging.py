"""Headless tests for the macOS .app packaging (packaging/).

The sandbox is Linux, so py2app itself never runs here; what IS tested: the
launcher's argv mapping, the Info.plist (parsed with stdlib plistlib), the
pyproject `app` extra (darwin-only marker), and the Makefile `app` target.
"""

from __future__ import annotations

import plistlib
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "packaging"))

from launcher import app_argv  # noqa: E402  (packaging/ is not an installed package)


def test_launcher_defaults_to_gui_and_passes_flags_through() -> None:
    assert app_argv([]) == ["--gui"]
    assert app_argv(["--machine", "11/20", "--debug"]) == ["--gui", "--machine", "11/20", "--debug"]


def test_launcher_runs_main_with_gui() -> None:
    # app_argv output must parse and select the GUI path without a display here
    from pdp11.gui import gui_available
    from pdp11.main import build_arg_parser
    args = build_arg_parser().parse_args(app_argv([]))
    assert args.gui is True and args.machine is None
    assert isinstance(gui_available(), bool)


def test_info_plist_parses_and_has_required_keys() -> None:
    with open(REPO / "packaging" / "Info.plist", "rb") as fh:
        plist = plistlib.load(fh)
    assert plist["CFBundleName"] == "eleven13"
    assert plist["CFBundlePackageType"] == "APPL"
    assert plist["CFBundleExecutable"] == "launcher"
    assert plist["CFBundleIdentifier"] == "com.telperion2025.eleven13"
    assert plist["CFBundleShortVersionString"] == "0.1.0"
    assert plist["NSHighResolutionCapable"] is True


def test_setup_script_references_launcher_and_plist() -> None:
    src = (REPO / "packaging" / "setup_app.py").read_text(encoding="utf-8")
    assert "packaging/launcher.py" in src
    assert "packaging/Info.plist" in src
    assert '"pdp11"' in src          # the emulator package is bundled


def test_pyproject_app_extra_is_macos_only_build_time() -> None:
    with open(REPO / "pyproject.toml", "rb") as fh:
        pyproject = tomllib.load(fh)
    extras = pyproject["project"]["optional-dependencies"]
    assert "app" in extras
    (dep,) = extras["app"]
    assert dep.startswith("py2app")
    assert "sys_platform == 'darwin'" in dep      # never installed on Linux/Windows
    assert pyproject["project"]["dependencies"] == []   # core stays stdlib-only


def test_makefile_has_app_target() -> None:
    makefile = (REPO / "Makefile").read_text(encoding="utf-8")
    assert "\napp:" in makefile
    assert "packaging/setup_app.py py2app" in makefile
