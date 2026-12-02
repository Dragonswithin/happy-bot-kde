#!/usr/bin/env python3
"""Drive the running Happy Bot with real touch (or mouse) input, for a live touch check without a touch screen.

A developer tool for roadmap Phase 27 (docs/ROADMAP.md, "Live check"): each run creates a temporary uinput
device, performs one gesture through the compositor exactly as hardware would, and removes the device. KWin
treats the touch device as a direct touch screen, so Happy Bot sees real touch events (unlike QML tests'
``TestCase.touchEvent``, which never reach the compositor: popup grabs, hover left by a touch and the
on-screen keyboard's rules only show up this way). The mouse device lets the same gesture be compared with a
mouse click. Check each result with a screenshot (``spectacle -b -n -f -o FILE``).

Gestures, in logical pixels from the screen's top left (``--size`` defaults to the first enabled output's
logical size from ``kscreen-doctor``; one screen only):

    virtual_touch.py tap X Y
    virtual_touch.py hold X Y [MS]               press held MS milliseconds (default 1200), then lifted
    virtual_touch.py swipe X1 Y1 X2 Y2 [MS]      one finger moved over MS milliseconds (default 400)
    virtual_touch.py pinch CX CY FROM TO [MS]    two fingers along X, from FROM to TO each side of CX
    virtual_touch.py click X Y [left|right]      a mouse click (an absolute pointer), for comparison

Input lands wherever those coordinates are on screen, so nobody should use the computer meanwhile, and it can
change real things (a tap on a volume slider sets the volume). Needs write access to ``/dev/uinput`` (the
``input`` group) and python-evdev, a development tool only: Happy Bot itself does not use it. The device is
always removed, also on error; nothing is kept.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import time

FIRST_TRACKING_ID = 100


def screen_size() -> tuple[int, int]:
    """The first enabled output's logical size, ``Geometry: X,Y WxH`` in kscreen-doctor's output."""
    try:
        text = subprocess.run(["kscreen-doctor", "-o"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        text = ""
    found = re.search(r"Geometry: -?\d+,-?\d+ (\d+)x(\d+)", re.sub(r"\x1b\[[0-9;]*m", "", text))
    if not found:
        raise SystemExit("Could not read the screen size from kscreen-doctor; pass --size WIDTHxHEIGHT.")
    return int(found[1]), int(found[2])


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--size", help="the screen's logical size as WIDTHxHEIGHT (default: from kscreen-doctor)")
    parser.add_argument("gesture", choices=("tap", "hold", "swipe", "pinch", "click"))
    parser.add_argument("values", nargs="+")
    args = parser.parse_args(argv)
    needs = {"tap": (2, 2), "hold": (2, 3), "swipe": (4, 5), "pinch": (4, 5), "click": (2, 3)}[args.gesture]
    if not needs[0] <= len(args.values) <= needs[1]:
        parser.error(f"{args.gesture} takes {needs[0]} to {needs[1]} values")
    return args


class Touch:
    """A multitouch screen covering the whole output; each method writes one gesture's events."""

    def __init__(self, ui, ecodes) -> None:
        self.ui, self.e, self.tracking = ui, ecodes, FIRST_TRACKING_ID

    def frame(self) -> None:
        self.ui.write(self.e.EV_SYN, self.e.SYN_REPORT, 0)

    def down(self, slot: int, x: float, y: float, first: bool) -> None:
        e = self.e
        self.tracking += 1
        self.ui.write(e.EV_ABS, e.ABS_MT_SLOT, slot)
        self.ui.write(e.EV_ABS, e.ABS_MT_TRACKING_ID, self.tracking)
        self.ui.write(e.EV_ABS, e.ABS_MT_POSITION_X, int(x))
        self.ui.write(e.EV_ABS, e.ABS_MT_POSITION_Y, int(y))
        if first:
            self.ui.write(e.EV_KEY, e.BTN_TOUCH, 1)
            self.ui.write(e.EV_ABS, e.ABS_X, int(x))
            self.ui.write(e.EV_ABS, e.ABS_Y, int(y))

    def move(self, slot: int, x: float, y: float) -> None:
        e = self.e
        self.ui.write(e.EV_ABS, e.ABS_MT_SLOT, slot)
        self.ui.write(e.EV_ABS, e.ABS_MT_POSITION_X, int(x))
        self.ui.write(e.EV_ABS, e.ABS_MT_POSITION_Y, int(y))
        if slot == 0:
            self.ui.write(e.EV_ABS, e.ABS_X, int(x))
            self.ui.write(e.EV_ABS, e.ABS_Y, int(y))

    def up(self, slot: int, last: bool) -> None:
        e = self.e
        self.ui.write(e.EV_ABS, e.ABS_MT_SLOT, slot)
        self.ui.write(e.EV_ABS, e.ABS_MT_TRACKING_ID, -1)
        if last:
            self.ui.write(e.EV_KEY, e.BTN_TOUCH, 0)


def run(args: argparse.Namespace) -> None:
    try:
        from evdev import AbsInfo, UInput, ecodes as e
    except ImportError:
        raise SystemExit("python-evdev is needed (Arch: python-evdev).") from None
    width, height = (int(n) for n in args.size.split("x")) if args.size else screen_size()
    v = [float(value) for value in args.values[:4]] if args.gesture != "click" else [float(n) for n in args.values[:2]]
    axis = lambda top: AbsInfo(0, 0, top, 0, 0, 0)  # noqa: E731
    if args.gesture == "click":
        caps = {e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT], e.EV_ABS: [(e.ABS_X, axis(width - 1)), (e.ABS_Y, axis(height - 1))]}
        button = e.BTN_RIGHT if len(args.values) > 2 and args.values[2] == "right" else e.BTN_LEFT
        with UInput(caps, name="happybot-virtual-mouse") as ui:
            time.sleep(1.5)  # let the compositor find the device
            ui.write(e.EV_ABS, e.ABS_X, int(v[0]))
            ui.write(e.EV_ABS, e.ABS_Y, int(v[1]))
            ui.syn()
            time.sleep(0.4)
            ui.write(e.EV_KEY, button, 1)
            ui.syn()
            time.sleep(0.08)
            ui.write(e.EV_KEY, button, 0)
            ui.syn()
            time.sleep(0.5)
        return
    caps = {e.EV_KEY: [e.BTN_TOUCH],
            e.EV_ABS: [(e.ABS_X, axis(width - 1)), (e.ABS_Y, axis(height - 1)), (e.ABS_MT_SLOT, axis(9)),
                       (e.ABS_MT_TRACKING_ID, axis(65535)), (e.ABS_MT_POSITION_X, axis(width - 1)),
                       (e.ABS_MT_POSITION_Y, axis(height - 1))]}
    with UInput(caps, name="happybot-virtual-touch", input_props=[e.INPUT_PROP_DIRECT]) as ui:
        touch = Touch(ui, e)
        time.sleep(1.5)  # let the compositor find the device
        if args.gesture == "tap":
            touch.down(0, v[0], v[1], True); touch.frame(); time.sleep(0.06)
            touch.up(0, True); touch.frame()
        elif args.gesture == "hold":
            ms = float(args.values[2]) if len(args.values) > 2 else 1200
            touch.down(0, v[0], v[1], True); touch.frame(); time.sleep(ms / 1000)
            touch.up(0, True); touch.frame()
        elif args.gesture == "swipe":
            ms, steps = (float(args.values[4]) if len(args.values) > 4 else 400), 20
            touch.down(0, v[0], v[1], True); touch.frame()
            for step in range(1, steps + 1):
                time.sleep(ms / 1000 / steps)
                touch.move(0, v[0] + (v[2] - v[0]) * step / steps, v[1] + (v[3] - v[1]) * step / steps); touch.frame()
            time.sleep(0.05)
            touch.up(0, True); touch.frame()
        else:  # pinch
            ms, steps = (float(args.values[4]) if len(args.values) > 4 else 600), 24
            cx, cy, start, end = v
            touch.down(0, cx - start, cy, True); touch.down(1, cx + start, cy, False); touch.frame()
            for step in range(1, steps + 1):
                time.sleep(ms / 1000 / steps)
                spread = start + (end - start) * step / steps
                touch.move(0, cx - spread, cy); touch.move(1, cx + spread, cy); touch.frame()
            time.sleep(0.05)
            touch.up(1, False); touch.up(0, True); touch.frame()
        time.sleep(0.5)


if __name__ == "__main__":
    run(parse(sys.argv[1:]))
