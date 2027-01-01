# Copyright (c) 2026 Andrew Christison. MIT licence, see LICENSE.
"""
Graphics / terminal frontends (spec §8). Console traffic from the DL11
flows through terminal.py to a virtual terminal; only the render backends
touch host I/O (render_backend.py is one of the two modules allowed time.*,
§19.6 — the other is main.py).

Character-encoding contract (§8): the virtual terminals are strictly 7-bit
ASCII devices; host Unicode keys with no 7-bit equivalent are dropped with
a debug-log note, never passed through as multi-byte garbage.

The terminals with a screen are models without a window (vt100.py, tek4010.py);
their windows are pdp11/*_window.py. The LA36 hardcopy is in la36.py, and the shared
input queue in terminal.py. framebuffer.py is the VT11-class vector display
(DPC/MPR/XPR/YPR at 176600 plus a pixel framebuffer), attached with `--vt11`.
"""
