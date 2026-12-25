"""The three virtual pointers. Coordinates are normalized 0..1."""

import math
import struct
import time

from ._vendor import phone_bridge as pb

HID_TOUCH, HID_WAKE, HID_MOUSE = pb.HID_ID_TOUCHSCREEN, pb.HID_ID_SYSTEM_CONTROL, pb.HID_ID_MOUSE

# Single contact without a Contact ID, so the kernel uses its generic driver.
# On lime that driver sets no INPUT_PROP_DIRECT, and stock Android then treats
# the device as a trackpad. Kept for kernels that behave differently; the dot
# test decides whether it is usable.
SINGLE_TOUCH_DESC = bytes([
    0x05, 0x0D, 0x09, 0x04, 0xA1, 0x01,  # Digitizers / Touch Screen, Application
    0x09, 0x42, 0x15, 0x00, 0x25, 0x01,  #   Tip Switch 0..1
    0x75, 0x01, 0x95, 0x01, 0x81, 0x02,
    0x75, 0x07, 0x95, 0x01, 0x81, 0x01,  #   padding
    0x05, 0x01, 0x09, 0x30, 0x09, 0x31,  #   X, Y
    0x26, 0xFF, 0x7F, 0x75, 0x10, 0x95, 0x02, 0x81, 0x02,  # 0..32767, 16 bit
    0xC0,
])


class Touch:
    """Multitouch-class absolute touchscreen (preferred)."""

    name = "touch"
    devices = {HID_TOUCH: pb.TOUCHSCREEN_REPORT_DESC}

    def __init__(self, link):
        self.link = link

    def report(self, down, x, y):
        return pb.build_touch_report(down, x, y)

    def down(self, x, y):
        self.link.send(HID_TOUCH, self.report(True, x, y))

    move = down

    def up(self, x, y):
        self.link.send(HID_TOUCH, self.report(False, x, y))


class SingleTouch(Touch):
    """Experimental: absolute touch without a Contact ID."""

    name = "single"
    devices = {HID_TOUCH: SINGLE_TOUCH_DESC}

    def report(self, down, x, y):
        return struct.pack("<BHH", int(down), pb.normalize_to_raw(x), pb.normalize_to_raw(y))


class Mouse:
    """Relative mouse, homed to the top-left corner before every press.

    It moves slower than the speed at which AOSP starts pointer acceleration,
    so one count stays one pixel at the default pointer speed.
    """

    name = "mouse"
    devices = {HID_MOUSE: pb.MOUSE_REPORT_DESC}
    TICK = 0.01

    def __init__(self, link, counts_x, counts_y, max_counts_per_s, sleep=time.sleep):
        self.link, self.sleep = link, sleep
        self.scale = (counts_x, counts_y)
        self.step = max(1.0, max_counts_per_s * self.TICK)
        self.at = (0, 0)
        self.pressed = False

    def _send(self, dx, dy):
        self.link.send(HID_MOUSE, struct.pack("<Bbb", int(self.pressed), dx, dy))

    def _goto(self, x, y):
        tx, ty = round(x * self.scale[0]), round(y * self.scale[1])
        sx, sy = self.at
        steps = math.ceil(math.hypot(tx - sx, ty - sy) / self.step)
        for i in range(1, steps + 1):
            nx, ny = sx + round((tx - sx) * i / steps), sy + round((ty - sy) * i / steps)
            self._send(nx - self.at[0], ny - self.at[1])
            self.at = (nx, ny)
            self.sleep(self.TICK)

    def down(self, x, y):
        self.pressed = False
        for _ in range(max(self.scale) // 100 + 5):
            self._send(-127, -127)
            self.sleep(self.TICK)
        self.at = (0, 0)
        self.sleep(0.6)  # lets Android forget the fast homing velocity
        self._goto(x, y)
        self.pressed = True
        self._send(0, 0)

    def move(self, x, y):
        self._goto(x, y)

    def up(self, x, y):
        try:
            self._goto(x, y)
        finally:
            self.pressed = False
            self._send(0, 0)


BACKENDS = ("touch", "single", "mouse")


def make(name, link, profile):
    if name == "touch":
        return Touch(link)
    if name == "single":
        return SingleTouch(link)
    m = profile["mouse"]
    return Mouse(link, m["counts_x"], m["counts_y"], m["max_counts_per_s"])
