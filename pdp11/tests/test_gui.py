# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""Headless tests for the optional tkinter GUI front end (pdp11/gui.py).

The sandbox/CI has no display and often no libtk, so everything here avoids
instantiating tk.Tk(): the instructions text and the setups are pure Python and
fully testable; run_gui() itself is only exercised via its missing-tkinter
error path when tkinter is unavailable.
"""

from __future__ import annotations

import pytest

from pdp11.config.profiles import PROFILES
from pdp11.gui import (
    ODT_HELP,
    READY_MADE,
    Setup,
    add_recent,
    guess_media,
    gui_available,
    instructions_for,
    load_recent,
    load_setup,
    prepare,
    save_setup,
    setup_from,
)
from pdp11.main import build_arg_parser, main, parse_arguments


def _args(*extra: str):
    return build_arg_parser().parse_args(["--machine", "11/20", *extra])


def test_gui_flag_parses_and_defaults_off() -> None:
    assert _args().gui is False
    assert _args("--gui").gui is True


def test_no_options_open_the_start_window() -> None:
    assert parse_arguments([]).gui is True
    args = build_arg_parser().parse_args(["--gui"])
    assert args.gui is True and args.machine is None
    # but with other options the machine is mandatory (spec §4.1: no default)
    with pytest.raises(SystemExit):
        main(["--boot", "rk"])


FULL = Setup(
    "11/03", memory="40000",
    media=[("disk", "a.img"), ("rk", "rk.img"), ("disk", "b.img"), ("rl", "rl.img"),
           ("rp", "rp.img"), ("tape", "t.tap"), ("tu", "u.tap"), ("papertape", "p.pt")],
    boot="rk", console="vt52", second_4010=True, baud="1200", engine="python", bootrom="rom.bin",
    switches="173030", save="s.json", restore="r.json", powerfail="1000", powerrestore="2000",
    throttle=True, debug=True, vt11=True, more="--config 'my file.json'")


def test_a_setup_is_a_command_line() -> None:
    args = build_arg_parser().parse_args(FULL.argv())
    assert args.machine == "11/03" and args.memory == 0o40000 and args.switches == 0o173030
    assert args.disk == ["a.img", "b.img"] and args.rk == ["rk.img"] and args.rl == ["rl.img"]
    assert args.rp == ["rp.img"] and args.tape == ["t.tap"] and args.tu == ["u.tap"]
    assert args.papertape == ["p.pt"] and args.boot == "rk" and args.bootrom == "rom.bin"
    assert args.console == "vt52" and args.line2 == "4010" and args.baud == 1200
    assert args.engine == "python" and args.config == "my file.json"
    assert args.save == "s.json" and args.restore == "r.json"
    assert args.powerfail == "1000" and args.powerrestore == "2000"
    assert args.throttle and args.debug and args.vt11


def test_an_empty_setup_leaves_everything_as_usual() -> None:
    assert Setup().argv() == ["--machine", "11/03", "--console", "vt100", "--engine", "auto"]
    assert "--line2" not in Setup(console="4010", second_4010=True).argv()


def test_options_beside_gui_fill_the_form() -> None:
    args = build_arg_parser().parse_args(FULL.argv())
    again = build_arg_parser().parse_args(setup_from(args).argv())
    assert again == args


def test_the_last_setup_is_remembered(tmp_path) -> None:
    path = str(tmp_path / "setup.json")
    assert load_setup(path) is None
    save_setup(FULL, path)
    assert load_setup(path) == FULL
    for damaged in ("{", "[]", '{"machine": "11/99"}', '{"media": 3}', '{"memory": 3}',
                    '{"color": "red"}'):
        (tmp_path / "setup.json").write_text(damaged)
        assert load_setup(path) is None, damaged


@pytest.mark.parametrize(("name", "size", "kind"), [
    ("system.dsk", 256256, "disk"), ("RTV4RK.00", 1665024, "rk"), ("RTV5RL.01", 2275328, "rl"),
    ("a.rl02", 10, "rl"), ("a.dsk", 10485760, "rl"), ("a.dsk", 174423040, "rp"),
    ("A.TAP", 10, "tape"), ("a.pt", 10, "papertape")])
def test_the_kind_of_an_image(tmp_path, name: str, size: int, kind: str) -> None:
    with open(tmp_path / name, "wb") as file:
        file.truncate(size)
    assert guess_media(str(tmp_path / name)) == kind


@pytest.mark.parametrize("system", READY_MADE, ids=lambda system: system.name)
def test_ready_made_systems(tmp_path, system) -> None:
    setup = prepare(system, tmp_path / "disks")
    args = parse_arguments(setup.argv())
    assert args.boot in {option for option, _ in setup.media}
    assert {path for _, path in setup.media} == \
        {str(tmp_path / "disks" / name) for name in system.originals}
    written = tmp_path / "disks" / next(iter(system.originals))
    written.write_bytes(b"mine")
    prepare(system, tmp_path / "disks")
    assert written.read_bytes() == b"mine"           # a disk that is there already is kept


def test_module_imports_headless() -> None:
    import pdp11.gui as gui  # noqa: F401 — import must not require tkinter/display
    assert isinstance(gui_available(), bool)


def test_gui_without_tkinter_fails_with_actionable_message() -> None:
    if gui_available():
        pytest.skip("tkinter importable here; the no-libtk path cannot trigger")
    with pytest.raises(SystemExit, match="tkinter"):
        main(["--machine", "11/20", "--gui"])


@pytest.mark.parametrize("key", sorted(PROFILES))
def test_instructions_cover_every_profile(key: str) -> None:
    args = _args()
    args.machine = key
    text = instructions_for(PROFILES[key], args)
    assert f"PDP-{key}" in text
    assert "ODT" in text and "@" in text
    for cmd in ("<addr>/", "G [addr]", "Q"):
        assert cmd in text
    assert "BREAK" in text
    assert "docs/user-manual.md" in text
    # per-machine power-on PC appears in the boot section
    expected_pc = "000000" if key == "11/20" else "173000"
    assert expected_pc in text
    # capability line reflects the profile
    prof = PROFILES[key]
    assert f"MMU: {'yes' if prof.has_mmu else 'no'}" in text
    assert f"FIS: {'yes' if prof.has_fis else 'no'}" in text


def test_instructions_list_attached_media_and_flags() -> None:
    args = _args("--disk", "images/foo.img", "--tape", "bk.tap", "--debug",
                 "--save", "s.json", "--vt11")
    text = instructions_for(PROFILES["11/20"], args)
    assert "--disk images/foo.img" in text
    assert "--tape bk.tap" in text
    assert "dbg>" in text                            # debugger section on --debug
    assert "--save s.json" in text
    assert "--vt11" in text


def test_odt_help_matches_front_panel_commands() -> None:
    # the cheat sheet must stay in sync with pdp11/control/front_panel.py
    for token in ("<addr>/", "<addr>\\", "G [addr]", "P ", "Q"):
        assert token in ODT_HELP


def test_recent_images_roundtrip_dedup_and_order(tmp_path) -> None:
    f = str(tmp_path / "recent.json")
    assert load_recent(f) == []                       # missing file -> empty
    assert add_recent("/a.img", f) == ["/a.img"]
    add_recent("/b.tap", f)
    add_recent("/a.img", f)                           # re-attach moves to top
    assert load_recent(f) == ["/a.img", "/b.tap"]


def test_recent_images_capped_and_corrupt_file_safe(tmp_path) -> None:
    f = str(tmp_path / "recent.json")
    for i in range(20):
        add_recent(f"/img{i}", f, limit=5)
    assert load_recent(f) == [f"/img{i}" for i in range(19, 14, -1)]
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert load_recent(str(bad)) == []
    bad.write_text('{"not": "a list"}', encoding="utf-8")
    assert load_recent(str(bad)) == []
