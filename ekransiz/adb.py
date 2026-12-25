"""Small adb helpers. Serial numbers are never printed."""

import re
import shutil
import subprocess


class AdbError(RuntimeError):
    pass


def run(*args, timeout=20):
    exe = shutil.which("adb")
    if not exe:
        raise AdbError("adb is not installed or not on PATH.")
    try:
        done = subprocess.run([exe, *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise AdbError(f"adb {args[0]} timed out") from None
    if done.returncode != 0:
        raise AdbError(f"adb {args[0]} failed: {(done.stderr or done.stdout).strip()[:200]}")
    return done.stdout


def states():
    lines = run("devices").splitlines()
    return [line.split("\t")[1].strip() for line in lines if "\t" in line]


def require_authorized():
    found = states()
    if found != ["device"]:
        raise AdbError(f"Need exactly one authorized adb device, found: {found or 'none'}")


def screen_size():
    sizes = re.findall(r"(\d+)x(\d+)", run("shell", "wm", "size"))
    if not sizes:
        raise AdbError("Could not read the screen size.")
    return tuple(map(int, sizes[-1]))  # an override is listed last and wins


def parse_pattern_bounds(xml, size):
    """Find the lock-pattern view in a uiautomator dump -> normalized grid."""
    width, height = size
    found = set()
    for node in re.findall(r"<node[^>]*>", xml):
        label = " ".join(re.findall(r'(?:resource-id|class)="([^"]*)"', node))
        bounds = re.search(r'bounds="\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]"', node)
        if not bounds or not re.search(r"lock_?pattern", label, re.I):
            continue
        x0, y0, x1, y1 = map(int, bounds.groups())
        w, h = x1 - x0, y1 - y0
        # The dots live in a square; layout containers around it do not.
        if w > width * 0.4 and h > 0 and 0.95 < w / h < 1.05:
            found.add((x0 / width, y0 / height, x1 / width, y1 / height))
    if len(found) != 1:
        raise AdbError(
            f"Expected one square lock-pattern view, found {len(found)}. "
            "Show the pattern screen and retry, or measure a photo and use --set."
        )
    return tuple(round(v, 5) for v in found.pop())


def measure_grid():
    require_authorized()
    xml = run("exec-out", "uiautomator", "dump", "/dev/tty", timeout=40)
    return parse_pattern_bounds(xml, screen_size())


def build_info():
    props = ("ro.product.device", "ro.build.version.release", "ro.miui.ui.version.name",
             "ro.build.version.incremental")
    return {p: run("shell", "getprop", p).strip() for p in props}


def touch_device_types():
    return re.findall(r"DeviceType: (\w+)", run("shell", "dumpsys", "input"))
