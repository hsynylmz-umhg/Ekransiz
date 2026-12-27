"""Interactive post-unlock session that keeps the phone awake."""

import base64
import html
import re
import shlex
import threading
import time
from pathlib import Path

from . import adb, gestures, profiles
from ._vendor import phone_bridge as pb

HID_CONSUMER = 5
CONSUMER_DESC = bytes([
    0x05, 0x0C, 0x09, 0x01, 0xA1, 0x01,  # Consumer Control
    0x15, 0x00, 0x25, 0x01, 0x75, 0x01, 0x95, 0x02,
    0x0A, 0x23, 0x02, 0x0A, 0x24, 0x02, 0x81, 0x02,  # AC Home, AC Back
    0x95, 0x06, 0x81, 0x01,
    0xC0,
])
KEEPALIVE_S = 8
NAV_MODES = ("keys", "buttons", "gesture")

HELP = """\
  steps | next                 show the checklist / the next step
  snap                         screenshot; opens as captures/latest.html (click = coordinates)
  tap X Y [N]  | tap @NAME [N] tap N times
  mark NAME X Y                remember a tap position for this phone model
  swipe X0 Y0 X1 Y1            quick swipe (may fling, for the lock screen)
  drag X0 Y0 X1 Y1 [SECONDS]   slow controlled scroll, no inertia; default 1.2s
  home | back | recents        navigation (HID keys; work in both nav styles)
  nav keys|buttons|gesture     how back/home/recents are sent (default keys)
  key TOKEN...                 enter, tab, up, down, pgdn, ...
  text WORDS                   type into a search box (never type your pattern or passwords)
  confirm @CHECKBOX @OK        wait out MIUI's countdown, tick the box, press OK
  replug                       wait while you unplug and reconnect the cable
  adb | adb-check              trigger the RSA prompt / check authorization
  wait SECONDS | help | quit"""

VIEWER = """<!doctype html><meta charset="utf-8"><title>Phone screen</title>
<style>body{{margin:0;background:#111;color:#eee;font:16px system-ui}}
p{{position:sticky;top:0;margin:0;padding:10px;background:#111}}img{{height:88vh;cursor:crosshair}}</style>
<p id="o">{caption}</p><img id="i" alt="Phone screen" src="data:{mime};base64,{data}">
<script>i.onclick=e=>{{const r=i.getBoundingClientRect();
o.textContent='tap '+((e.clientX-r.left)/r.width).toFixed(4)+' '+((e.clientY-r.top)/r.height).toFixed(4)}}</script>"""


class SessionError(Exception):
    """A command could not finish, but the connection itself is fine."""


def write_viewer(image_path, out_path, caption="Click the picture to get coordinates"):
    data = Path(image_path).read_bytes()
    if data.startswith(b"\x89PNG"):
        mime = "image/png"
    elif data.startswith(b"\xff\xd8"):
        mime = "image/jpeg"
    else:
        raise ValueError("Only PNG and JPEG images are supported")
    page = VIEWER.format(caption=html.escape(caption), mime=mime,
                         data=base64.b64encode(data).decode())
    Path(out_path).write_text(page, encoding="utf-8")


class Session:
    def __init__(self, link, pointer, profile, out=print, sleep=time.sleep, captures="captures"):
        self.link, self.pointer, self.profile = link, pointer, profile
        self.out, self.sleep = out, sleep
        self.captures = Path(captures)
        self.step = 0
        self.nav_mode = "keys"
        self._stop = threading.Event()

    # --- lifecycle ---
    def start(self):
        self.link.register({
            **self.pointer.devices,
            pb.HID_ID_KEYBOARD: pb.KEYBOARD_REPORT_DESC,
            HID_CONSUMER: CONSUMER_DESC,
        })
        threading.Thread(target=self._keep_awake, daemon=True).start()

    def _keep_awake(self):
        while not self._stop.wait(KEEPALIVE_S):
            try:
                with self.link.lock:  # Left Shift: user activity, no visible effect
                    self.link.send(pb.HID_ID_KEYBOARD, bytes([pb.MOD_SHIFT] + [0] * 7))
                    self.link.send(pb.HID_ID_KEYBOARD, bytes(8))
            except Exception:
                pass  # the next command reports and repairs a lost connection

    def loop(self, read=input):
        self.start()
        self.out("Session started; the phone is kept awake. Type 'help' for commands.")
        self.do("next")
        try:
            while True:
                try:
                    line = read("ekransiz> ").strip()
                except EOFError:
                    break
                if line in ("quit", "exit"):
                    break
                if line:
                    self.safe(line)
        finally:
            self._stop.set()

    def safe(self, line):
        """Run a command; on a USB failure reconnect, but never repeat the input."""
        try:
            self.do(line)
        except (ValueError, IndexError, KeyError) as exc:
            self.out(f"Not understood: {exc}. Type 'help'.")
        except (adb.AdbError, SessionError) as exc:
            self.out(str(exc))
        except RuntimeError as exc:
            self.out(f"{exc}\nReconnecting...")
            try:
                self.link.reconnect(timeout=20)
                self.out("Reconnected. The last command may not have completed; use 'snap' to check.")
            except RuntimeError as again:
                self.out(f"{again}. Type 'replug' to try again.")

    # --- commands ---
    def _point(self, args):
        """Consume '@name' or 'x y' from args."""
        if args[0].startswith("@"):
            name = args.pop(0)[1:]
            if name not in self.profile["targets"]:
                raise ValueError(f"no recorded position '{name}'; snap, then: mark {name} X Y")
            return self.profile["targets"][name]
        x, y = float(args.pop(0)), float(args.pop(0))
        if not (0 <= x <= 1 and 0 <= y <= 1):
            raise ValueError("coordinates go from 0 to 1")
        return x, y

    def do(self, line):
        cmd, *args = shlex.split(line)
        handler = getattr(self, "cmd_" + cmd.replace("-", "_"), None)
        if not handler:
            raise ValueError(f"unknown command '{cmd}'")
        with self.link.lock:
            handler(args)

    def cmd_help(self, args):
        self.out(HELP)

    def cmd_steps(self, args):
        for i, step in enumerate(self.profile["steps"], 1):
            self.out(f"{i}. {step['title']}\n   {step['help']}")

    def cmd_next(self, args):
        if self.step >= len(self.profile["steps"]):
            self.out("No steps left.")
            return
        step = self.profile["steps"][self.step]
        self.step += 1
        self.out(f"Step {self.step}: {step['title']}\n   {step['help']}")

    def cmd_tap(self, args):
        x, y = self._point(args)
        count = int(args[0]) if args else 1
        if not 1 <= count <= 10:
            raise ValueError("tap count must be 1-10")
        for _ in range(count):
            gestures.tap(self.pointer, x, y, sleep=self.sleep)
            self.sleep(0.12)

    def cmd_mark(self, args):
        name = args.pop(0).lstrip("@")
        x, y = self._point(args)
        self.profile["targets"][name] = [x, y]
        profiles.save_local(self.profile["id"], targets={name: [x, y]})
        self.out(f"Saved @{name}")

    def cmd_swipe(self, args):
        start, end = self._point(args), self._point(args)
        gestures.swipe(self.pointer, *start, *end, sleep=self.sleep)

    def cmd_drag(self, args):
        """Slow, inertia-free scroll for navigating menus blind."""
        start, end = self._point(args), self._point(args)
        seconds = float(args[0]) if args else 1.2
        if not 0.3 <= seconds <= 5.0:
            raise ValueError("drag seconds must be 0.3-5.0")
        gestures.swipe(self.pointer, *start, *end, seconds=seconds, settle=0.35, sleep=self.sleep)

    def _consumer(self, bit):
        self.link.send(HID_CONSUMER, bytes([bit]))
        self.sleep(0.05)
        self.link.send(HID_CONSUMER, b"\x00")

    def cmd_nav(self, args):
        if not args:
            self.out(f"nav mode: {self.nav_mode}. Use: nav keys|buttons|gesture")
            return
        mode = args[0]
        if mode not in NAV_MODES:
            raise ValueError("nav mode must be keys, buttons or gesture")
        self.nav_mode = mode
        self.out(f"nav mode: {mode}")

    def _nav(self, name, key_bit):
        """Back/home/recents: HID keys by default (both nav styles), or taps."""
        nav = self.profile.get("nav", {})
        if self.nav_mode == "buttons" and name in nav.get("buttons", {}):
            gestures.tap(self.pointer, *nav["buttons"][name], sleep=self.sleep)
        elif self.nav_mode == "gesture" and name in nav.get("gesture", {}):
            gestures.swipe(self.pointer, *nav["gesture"][name], sleep=self.sleep)
        elif key_bit:
            self._consumer(key_bit)
        else:
            raise SessionError(f"'{name}' needs 'nav buttons' on this phone")

    def cmd_home(self, args):
        self._nav("home", 1)

    def cmd_back(self, args):
        self._nav("back", 2)

    def cmd_recents(self, args):
        self._nav("recents", 0)

    def _key(self, code, mod=0):
        self.link.send(pb.HID_ID_KEYBOARD, bytes([mod, 0, code, 0, 0, 0, 0, 0]))
        self.sleep(0.05)
        self.link.send(pb.HID_ID_KEYBOARD, bytes(8))
        self.sleep(0.08)

    def cmd_key(self, args):
        codes = [pb.KEY_MAP[name.lower()] for name in args]  # validate all first
        for code in codes:
            self._key(code)

    def cmd_text(self, args):
        for code, mod in [pb.lookup_text_char(ch) for ch in " ".join(args)]:
            self._key(code, mod)

    def cmd_wait(self, args):
        self.sleep(min(60.0, max(0.0, float(args[0]))))

    def cmd_confirm(self, args):
        checkbox, ok = self._point(args), self._point(args)
        seconds = self.profile["warning_countdown_s"]
        self.out(f"Waiting {seconds}s for MIUI's countdown...")
        self.sleep(seconds)
        gestures.tap(self.pointer, *checkbox, sleep=self.sleep)
        self.sleep(0.5)
        gestures.tap(self.pointer, *ok, sleep=self.sleep)
        self.sleep(3)
        # Enabling adb re-enumerates USB, which removes our virtual devices.
        self.link.reconnect(timeout=20)
        self.out("Connected. Continue with 'next'.")

    def cmd_replug(self, args):
        self.out("Unplug the cable now, then plug it back in (60 s).")
        self.link.reconnect(timeout=60, gone_first=True)
        self.out("Phone is back. If MIUI shows its USB prompt, tap File Transfer now.")

    def _screenshots(self):
        bridge = self.link.bridge
        if not bridge:
            raise RuntimeError("The phone is not connected.")
        try:
            return set(bridge._open_mtp_screenshots())
        except pb.MtpTransportError as exc:
            if exc.code == pb.LIBUSB_ERROR_TIMEOUT:
                raise SessionError("The phone does not answer file requests. "
                                   "Type 'replug', then choose File Transfer on the unlocked phone.") from None
            raise
        except RuntimeError as exc:
            if re.search(r"failed: -4\b", str(exc)):
                raise  # the phone left the bus: reconnect instead of blaming file access
            raise SessionError(
                f"{exc}\nSwitch USB to File Transfer, and close programs that opened the phone "
                "(on Linux often the file manager: 'gio mount -l' lists it)."
            ) from None
        finally:
            bridge._close_mtp()

    def cmd_snap(self, args):
        try:
            before = self._screenshots()
        except RuntimeError:
            # Usual after choosing File Transfer. Nothing was sent yet, so retrying is safe.
            self.out("USB connection changed; reconnecting...")
            self.link.reconnect(timeout=20)
            before = self._screenshots()
        self._key(pb.KEY_MAP["prtsc"])
        deadline = time.monotonic() + 8
        while True:
            self.sleep(1)
            fresh = self._screenshots() - before
            if fresh:
                break
            if time.monotonic() > deadline:
                raise SessionError("No new screenshot: the screen is off or this screen is protected.")
        self.captures.mkdir(exist_ok=True)
        image = self.captures / "latest.img"
        bridge = self.link.bridge
        try:
            bridge._open_mtp_screenshots()
            code, data = bridge.mtp_cmd(0x1009, (max(fresh),))
        finally:
            bridge._close_mtp()
        if code != 0x2001 or not data:
            raise SessionError("The screenshot could not be downloaded. Try again.")
        image.write_bytes(data)
        page = self.captures / "latest.html"
        write_viewer(image, page)
        self.out(f"Saved {page.resolve()}")

    def _adb_states(self, wait):
        """Let adb look at the phone. On Windows only one program can hold it."""
        self.link.close()
        try:
            adb.run("start-server")
            self.sleep(wait)
            return adb.states()
        finally:
            try:
                adb.run("kill-server")
            finally:
                self.link.reconnect(timeout=20)

    def cmd_adb(self, args):
        found = self._adb_states(3)
        if found == ["device"]:
            self.out("This computer is already authorized. Type 'adb-check'.")
        elif found == ["unauthorized"]:
            self.out("The RSA prompt should be on screen. Use 'snap', then tap 'Always allow' and 'Allow'.")
        else:
            self.out(f"adb sees: {found or 'nothing'}. USB debugging may still be off.")

    def cmd_adb_check(self, args):
        found = self._adb_states(2)
        if found == ["device"]:
            self.out("Authorized. You can quit and run:  scrcpy --keyboard=uhid --mouse=uhid")
        else:
            self.out(f"Not authorized yet; adb sees: {found or 'nothing'}")
