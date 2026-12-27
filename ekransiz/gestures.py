"""Wake, swipe, dot test and the pattern drag."""

import random
import time

from . import pattern
from ._vendor import phone_bridge as pb
from .pointer import HID_WAKE

DOWN_HOLD_S = 0.10
SLOT_GAP_S = 1.6
# Between four dots, so a correct grid must stay silent there.
DECOYS = ((0.5, 0.5), (1.5, 1.5))


def play(pointer, points, sleep=time.sleep, settle=DOWN_HOLD_S):
    """Send [(x, y, delay)] as one contact. The finger is always lifted.

    The finger is held still for `settle` seconds at the last point before it
    lifts, so the release carries no velocity and a scroll view does not fling.
    """
    x, y, _ = points[0]
    try:
        pointer.down(x, y)
        sleep(DOWN_HOLD_S)
        for x, y, delay in points[1:]:
            sleep(delay)
            pointer.move(x, y)
        sleep(settle)
    finally:
        pointer.up(x, y)


def tap(pointer, x, y, hold=0.06, sleep=time.sleep):
    try:
        pointer.down(x, y)
        sleep(hold)
    finally:
        pointer.up(x, y)


def swipe(pointer, x0, y0, x1, y1, seconds=0.28, sleep=time.sleep, settle=DOWN_HOLD_S):
    # One step per ~50 ms so a slow drag is smooth; never fewer than the 14 of
    # the quick lock-screen swipe, which keeps that gesture byte-for-byte the same.
    steps = max(14, int(seconds / 0.05))
    play(
        pointer,
        [(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps, seconds / steps if i else 0)
         for i in range(steps + 1)],
        sleep,
        settle=settle,
    )


def show_pattern_screen(link, pointer, profile, sleep=time.sleep):
    link.register({**pointer.devices, HID_WAKE: pb.SYSTEM_REPORT_DESC})
    link.send(HID_WAKE, pb.build_wake_report(True))
    sleep(0.05)
    link.send(HID_WAKE, pb.build_wake_report(False))
    sleep(profile["delays"]["after_wake"])
    swipe(pointer, *profile["swipe_up"], sleep=sleep)
    sleep(profile["delays"]["after_swipe"])


def dot_test_plan(rng=random):
    """Shuffled [(x, y, expects_buzz)] in cell units.

    Real dots are touched off-centre by the full safety margin, in every
    direction, so passing proves the grid has room to spare.
    """
    m = pattern.SAFETY
    hits = [(0 - m, 0 - m), (2 + m, 0 - m), (1 + m, 1 - m), (0 - m, 2 + m), (2 + m, 2 + m)]
    plan = [(x, y, True) for x, y in hits] + [(x, y, False) for x, y in DECOYS]
    rng.shuffle(plan)
    return plan


def run_dot_test(pointer, profile, plan, announce, sleep=time.sleep):
    """Touch one spot at a time. One dot is never an unlock attempt."""
    for slot, (x, y, _) in enumerate(plan, 1):
        announce(slot)
        tap(pointer, *pattern.to_screen(profile["grid"], x, y), hold=0.15, sleep=sleep)
        sleep(SLOT_GAP_S)


def draw(pointer, dots, profile, record, sleep=time.sleep):
    """Draw once. Returns the ledger entry; the attempt is recorded first."""
    points = pattern.drag(dots, profile["grid"])
    entry = record.reserve()
    play(pointer, points, sleep)
    return entry
