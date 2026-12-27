import contextlib
import io
import itertools
import json
import os
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ekransiz import adb, cli, gestures, link, pattern, pointer, profiles, session, store
from ekransiz._vendor import phone_bridge as pb

GRID = [0.1, 0.45, 0.9, 0.82]
SECRET = "16729"  # contains knight's moves


def nosleep(_):
    pass


class FakeBridge:
    def __init__(self, lib=None, vid=0, pid=0):
        self.sent, self.fail, self.shots = [], False, {1}

    def _ctrl(self, req, val, idx, data=b""):
        if self.fail:
            raise RuntimeError("AOA control_transfer failed: -4")
        self.sent.append((req, val, bytes(data)))
        if req == pb.ACCESSORY_SEND_HID_EVENT and data[2:3] == b"\x46":
            self.shots = self.shots | {max(self.shots) + 1}
        return len(data)

    def events(self, hid_id):
        return [d for r, v, d in self.sent if r == pb.ACCESSORY_SEND_HID_EVENT and v == hid_id]

    def _open_mtp_screenshots(self):
        return list(self.shots)

    def _close_mtp(self):
        pass

    def mtp_cmd(self, code, params=()):
        return 0x2001, b"\x89PNG fake"

    def close(self):
        pass


def phone(serial="SER-1", **kw):
    return link.Phone(0x2717, 0xFF40, aoa=2, serial=serial, **kw)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        env = {k: "" for k in cli.AGENT_VARS}
        for p in (mock.patch.dict(os.environ, {**env, "EKRANSIZ_HOME": tmp.name}),
                  mock.patch.object(pb, "HID_STARTUP_DELAY", 0)):
            p.start()
            self.addCleanup(p.stop)
        self.profile = {**profiles.load(profiles.DEFAULT), "grid": GRID}

    def make_link(self, scanner=None):
        return link.Link(None, scanner or (lambda lib: [phone()]), FakeBridge)


class PatternTests(unittest.TestCase):
    def test_every_segment_survives_the_margin(self):
        for a, b in itertools.permutations(range(1, 10), 2):
            middle = pattern._middle(a, b)
            want = (a, middle, b) if middle else (a, b)
            for x, y in itertools.product((-pattern.SAFETY, 0, pattern.SAFETY), repeat=2):
                self.assertEqual(pattern.simulate(pattern.waypoints((a, b)), x, y), want)

    def test_straight_knights_move_would_fail(self):
        self.assertNotEqual(pattern.simulate([(0, 0, True), (2, 1, True)], 0, -pattern.SAFETY), (1, 6))

    def test_random_full_patterns(self):
        rng, tried = random.Random(1), 0
        while tried < 60:
            digits = rng.sample("123456789", rng.randint(4, 9))
            try:
                dots = pattern.parse("".join(digits))
            except pattern.PatternError:
                continue
            tried += 1
            self.assertTrue(pattern.is_safe(dots))

    def test_parse(self):
        self.assertEqual(pattern.parse("1379"), (1, 2, 3, 5, 7, 8, 9))
        self.assertEqual(pattern.parse("2137"), (2, 1, 3, 5, 7))
        for bad in ("", "123", "1230", "abcd", "1123", "1325"):
            with self.assertRaises(pattern.PatternError) as ctx:
                pattern.parse(bad)
            if bad:
                self.assertNotIn(bad, str(ctx.exception))

    def test_drag_is_continuous_and_hits_dot_centres(self):
        points = pattern.drag((1, 6, 7, 2), GRID)
        self.assertEqual(points[0][:2], pattern.to_screen(GRID, 0, 0))
        self.assertEqual(points[-1][:2], pattern.to_screen(GRID, 1, 0))
        for a, b in zip(points, points[1:]):
            self.assertLess(abs(a[0] - b[0]) + abs(a[1] - b[1]), 0.05)

    def test_bad_grid(self):
        for bad in ([0, 0, 0, 1], [0, 0, 2, 1], [1, 2], "abcd", [float("nan")] * 4):
            with self.assertRaises(ValueError):
                pattern.check_grid(bad)


class LedgerTests(Base):
    def test_target_cap_is_permanent(self):
        rec = store.PhoneRecord("k")
        for _ in range(3):
            rec.finish(rec.reserve(), "success")
        with self.assertRaises(store.AttemptLimit):
            store.PhoneRecord("k").reserve()
        with self.assertRaises(RuntimeError):
            rec.set_role("reference")

    def test_unfinished_and_damaged_attempts_count(self):
        rec = store.PhoneRecord("k")
        rec.reserve()
        (rec.dir / "attempts" / "0002.json").write_text("garbage")
        self.assertEqual(rec.used(), 2)

    def test_reference_success_clears_but_failures_cap(self):
        rec = store.PhoneRecord("k")
        rec.set_role("reference")
        rec.finish(rec.reserve(), "fail")
        rec.finish(rec.reserve(), "success")
        self.assertEqual(rec.used(), 0)
        for _ in range(3):
            rec.finish(rec.reserve(), "fail")
        with self.assertRaises(store.AttemptLimit):
            rec.reserve()
        rec.set_role("target")
        self.assertEqual(rec.remaining(), 0)

    def test_dot_test_bound_to_grid_and_backend(self):
        rec = store.PhoneRecord("k")
        rec.set_dots("touch", GRID, True)
        self.assertTrue(rec.dots_passed("touch", GRID))
        self.assertFalse(rec.dots_passed("mouse", GRID))
        self.assertFalse(rec.dots_passed("touch", [0, 0, 1, 1]))

    def test_no_serial_is_refused(self):
        with self.assertRaises(RuntimeError):
            store.device_key("")


class LinkTests(Base):
    def test_pick_refuses_ambiguity_and_strangers(self):
        for phones in ([], [phone("a"), phone("b")], [phone(error="busy")],
                       [link.Phone(1, 2, aoa=1, serial="x")]):
            with self.assertRaises(link.LinkError):
                link.pick(phones)
        with self.assertRaises(link.LinkError):
            link.pick([phone("a")], phone("b").key)

    def test_serial_never_in_repr(self):
        self.assertNotIn("SER-1", repr(phone()))

    def test_reconnect_restores_hids_on_the_same_phone(self):
        states = iter([[phone()], [phone()], [], [phone()]])
        lnk = self.make_link(lambda lib: next(states))
        lnk.register(pointer.Touch.devices)
        with mock.patch.object(link.time, "sleep", nosleep):
            lnk.reconnect(gone_first=True)
        self.assertIn(pb.ACCESSORY_REGISTER_HID, [r for r, _, _ in lnk.bridge.sent])

    def test_reconnect_says_when_the_cable_never_left(self):
        lnk = self.make_link()
        with mock.patch.object(link.time, "sleep", nosleep), \
                self.assertRaisesRegex(link.LinkError, "never disconnected"):
            lnk.reconnect(timeout=0.05, gone_first=True)

    def test_interfaces(self):
        cfg = bytes([9, 2, 0, 0, 1, 1, 0, 0, 0, 9, 4, 0, 0, 3, 6, 1, 1, 0])
        self.assertEqual(link._interfaces(cfg), ((6, 1, 1),))


class GestureTests(Base):
    def test_attempt_is_recorded_before_touch_and_finger_lifts_on_failure(self):
        rec, seen = store.PhoneRecord("k"), []

        class Broken:
            def down(self, x, y):
                seen.append(("down", rec.used()))

            def move(self, x, y):
                raise RuntimeError("usb")

            def up(self, x, y):
                seen.append(("up", rec.used()))

        with self.assertRaises(RuntimeError):
            gestures.draw(Broken(), (1, 2, 3, 6), self.profile, rec, nosleep)
        self.assertEqual(seen, [("down", 1), ("up", 1)])

    def test_drawing_is_one_contact(self):
        lnk = self.make_link()
        touch = pointer.Touch(lnk)
        lnk.register(touch.devices)
        gestures.draw(touch, (1, 6, 7, 2), self.profile, store.PhoneRecord("k"), nosleep)
        flags = [e[0] for e in lnk.bridge.events(pointer.HID_TOUCH)]
        self.assertEqual(flags.count(0), 1)
        self.assertEqual(flags[-1], 0)

    def test_dot_test_spots(self):
        for x, y, expects in gestures.dot_test_plan():
            hit = pattern.simulate([(x, y, True), (x, y, True)])
            self.assertEqual(len(hit), int(expects))

    def test_mouse_reaches_target_slowly(self):
        lnk = self.make_link()
        m = pointer.Mouse(lnk, 1080, 2340, 300, sleep=nosleep)
        lnk.register(m.devices)
        gestures.play(m, [(0.5, 0.5, 0), (0.6, 0.5, 0)], nosleep)
        ev = [(e[0], int.from_bytes(e[1:2], "little", signed=True), int.from_bytes(e[2:3], "little", signed=True))
              for e in lnk.bridge.events(pointer.HID_MOUSE)]
        real = [e for e in ev if e[1:] != (-127, -127)]
        self.assertEqual((sum(e[1] for e in real), sum(e[2] for e in real)), (648, 1170))
        self.assertTrue(all(abs(e[1]) <= 4 and abs(e[2]) <= 4 for e in real))
        self.assertEqual(ev[-1][0], 0)

    def test_quick_swipe_is_unchanged(self):
        # The lock-screen swipe must stay byte-for-byte the same after adding drag.
        naps, moves = [], []

        class P:
            def down(self, x, y): pass
            def move(self, x, y): moves.append((x, y))
            def up(self, x, y): pass

        gestures.swipe(P(), 0.5, 0.82, 0.5, 0.22, sleep=naps.append)
        self.assertEqual(len(moves), 14)                     # 14 segments, as before
        self.assertEqual(naps[-1], gestures.DOWN_HOLD_S)     # short settle, as before

    def test_drag_is_slow_smooth_and_settles_before_release(self):
        naps, moves = [], []

        class P:
            def down(self, x, y): moves.append(("down", x, y))
            def move(self, x, y): moves.append(("move", x, y))
            def up(self, x, y): moves.append(("up", x, y))

        gestures.swipe(P(), 0.5, 0.75, 0.5, 0.35, seconds=1.2, settle=0.35, sleep=naps.append)
        self.assertGreaterEqual(sum(1 for m in moves if m[0] == "move"), 20)  # smooth
        self.assertEqual(moves[-2][1:], (0.5, 0.35))   # last move lands exactly on target
        self.assertEqual(moves[-1], ("up", 0.5, 0.35))  # lifts there, no overshoot
        self.assertEqual(naps[-1], 0.35)                # held still before release -> no fling

    def test_single_touch_report_matches_descriptor(self):
        self.assertEqual(len(pointer.SingleTouch(None).report(True, 1, 1)), 5)
        self.assertNotIn(bytes([0x09, 0x51]), pointer.SINGLE_TOUCH_DESC)


class SessionTests(Base):
    def setUp(self):
        super().setUp()
        self.log = []
        lnk = self.make_link()
        self.link = lnk
        self.s = session.Session(lnk, pointer.Touch(lnk), self.profile, self.log.append, nosleep, self.tmp / "cap")
        with mock.patch.object(session.threading, "Thread"):
            self.s.start()

    def test_snap_writes_viewer(self):
        self.s.do("snap")
        self.assertIn("image/png", (self.tmp / "cap/latest.html").read_text())

    def test_snap_in_charging_mode_explains_itself(self):
        def locked():
            raise RuntimeError("No MTP storage exposed")
        self.link.bridge._open_mtp_screenshots = locked
        with mock.patch.object(self.link, "reconnect") as reconnect:
            self.s.safe("snap")
        reconnect.assert_not_called()
        self.assertIn("File Transfer", self.log[-1])

    def test_snap_reconnects_after_a_usb_mode_change(self):
        # Seen on a real Redmi 9T: choosing File Transfer re-enumerates USB.
        def gone():
            raise RuntimeError("claim_interface(0) failed: -4. Ensure WinUSB is bound via Zadig.")
        old = self.link.bridge
        old._open_mtp_screenshots = gone
        self.s.safe("snap")
        self.assertIsNot(self.link.bridge, old)
        self.assertEqual(old.events(pb.HID_ID_KEYBOARD), [])
        self.assertTrue((self.tmp / "cap/latest.html").exists())

    def test_snap_recovers_after_a_failed_reconnect(self):
        self.link.close()
        self.s.safe("snap")
        self.assertTrue((self.tmp / "cap/latest.html").exists())

    def test_mark_then_tap(self):
        self.s.do("mark ok 0.5 0.9")
        self.s.do("tap @ok 7")
        downs = [e for e in self.link.bridge.events(pointer.HID_TOUCH) if e[0]]
        self.assertEqual(len(downs), 7)
        self.assertEqual(profiles.load(profiles.DEFAULT)["targets"]["ok"], [0.5, 0.9])

    def test_drag_is_one_contact_and_clamps_seconds(self):
        self.s.do("drag 0.5 0.75 0.5 0.4 1.5")
        flags = [e[0] for e in self.link.bridge.events(pointer.HID_TOUCH)]
        self.assertEqual(flags.count(0), 1)   # exactly one lift: a single contact
        self.assertEqual(flags[-1], 0)
        before = len(self.link.bridge.sent)
        self.s.safe("drag 0.5 0.5 0.5 0.4 9")  # out of range
        self.assertEqual(len(self.link.bridge.sent), before)  # nothing sent
        self.assertIn("0.3-5.0", self.log[-1])

    def test_nav_keys_buttons_gesture(self):
        # keys (default): back/home are HID consumer events, no screen touch.
        self.s.do("home")
        self.s.do("back")
        self.assertGreater(len(self.link.bridge.events(session.HID_CONSUMER)), 0)
        self.assertEqual(self.link.bridge.events(pointer.HID_TOUCH), [])
        # buttons: back taps the nav bar.
        self.s.do("nav buttons")
        self.s.do("back")
        self.assertGreater(len([e for e in self.link.bridge.events(pointer.HID_TOUCH) if e[0]]), 0)
        # gesture: back is an edge swipe (touch), not a new consumer event.
        self.s.do("nav gesture")
        consumer_before = len(self.link.bridge.events(session.HID_CONSUMER))
        self.s.do("back")
        self.assertEqual(len(self.link.bridge.events(session.HID_CONSUMER)), consumer_before)

    def test_recents_needs_buttons_mode(self):
        self.s.safe("recents")  # default keys: no HID recents key
        self.assertIn("nav buttons", self.log[-1])
        self.s.do("nav buttons")
        self.s.do("recents")
        self.assertGreater(len([e for e in self.link.bridge.events(pointer.HID_TOUCH) if e[0]]), 0)

    def test_nav_rejects_unknown_mode(self):
        self.s.safe("nav wiggle")
        self.assertIn("keys, buttons or gesture", self.log[-1])

    def test_bad_input_sends_nothing(self):
        before = len(self.link.bridge.sent)
        for line in ("tap 5 5", "tap @nope", "key enter bogus", "frobnicate", "tap", "tap 'x"):
            self.s.safe(line)
        self.assertEqual(len(self.link.bridge.sent), before)

    def test_usb_loss_reconnects_without_repeating(self):
        self.link.bridge.fail = True
        self.s.safe("home")
        self.assertEqual(self.link.bridge.events(session.HID_CONSUMER), [])
        self.assertIn("Reconnected", self.log[-1])

    def test_adb_and_our_usb_handle_never_overlap(self):
        # Windows lets only one program hold the phone, in both directions.
        for command, state, reply in (("adb", "unauthorized", "RSA prompt"),
                                      ("adb-check", "device", "Authorized"),
                                      ("adb-check", "unauthorized", "Not authorized")):
            with self.subTest(command=command, state=state):
                self.log.clear()
                server, clashes = [False], []
                reconnect = self.link.reconnect

                def run(*args, **kw):
                    server[0] = args[0] == "start-server"
                    if server[0] and self.link.bridge:
                        clashes.append("server started while we hold the phone")

                def checked(**kw):
                    if server[0]:
                        clashes.append("reconnected while adb holds the phone")
                    reconnect(**kw)

                with mock.patch.object(adb, "run", run), \
                     mock.patch.object(adb, "states", lambda: [state]), \
                     mock.patch.object(self.link, "reconnect", checked):
                    self.s.safe(command)
                self.assertEqual(clashes, [])
                self.assertIsNotNone(self.link.bridge)
                self.assertIn(reply, self.log[-1])

    def test_confirm_waits_out_countdown(self):
        waits = []
        self.s.sleep = waits.append
        self.s.do("confirm 0.1 0.8 0.7 0.9")
        self.assertGreaterEqual(waits[0], 10)


class CliTests(Base):
    def setUp(self):
        super().setUp()
        profiles.save_local(profiles.DEFAULT, grid=GRID)
        self.lnk = self.make_link()
        self.record = store.PhoneRecord(self.lnk.key)

    def run_cli(self, *argv, answers=(), secret=SECRET, tty=True):
        out, replies = io.StringIO(), iter(answers)
        with contextlib.ExitStack() as st:
            st.enter_context(mock.patch.object(cli, "Link", lambda lib: self.lnk))
            st.enter_context(mock.patch.object(cli, "load_libusb", lambda path: None))
            st.enter_context(mock.patch.object(cli.getpass, "getpass", lambda p: secret))
            st.enter_context(mock.patch("builtins.input", lambda p="": (out.write(p), next(replies))[1]))
            st.enter_context(mock.patch.object(gestures.time, "sleep", nosleep))
            st.enter_context(mock.patch.object(session.Session, "loop", lambda s: out.write("SESSION")))
            for fn in (gestures.play, gestures.tap, gestures.swipe, gestures.show_pattern_screen,
                       gestures.draw, gestures.run_dot_test):
                st.enter_context(mock.patch.object(fn, "__defaults__",
                                                   tuple(nosleep if callable(d) else d for d in fn.__defaults__)))
            st.enter_context(contextlib.redirect_stdout(out))
            st.enter_context(contextlib.redirect_stderr(out))
            if tty:
                st.enter_context(mock.patch.object(cli.sys, "stdin", mock.Mock(isatty=lambda: True)))
                out.isatty = lambda: True
            code = cli.main(list(argv))
        return code, out.getvalue()

    def files(self):
        return "".join(p.read_text() for p in self.tmp.rglob("*") if p.is_file())

    def test_unlock_flow_keeps_the_secret(self):
        self.record.set_dots("touch", GRID, True)
        code, out = self.run_cli("unlock", answers=["DRAW"])
        self.assertEqual(code, 0, out)
        self.assertIn("SESSION", out)
        self.assertEqual(self.record.used(), 1)
        for leak in (SECRET, str(list(SECRET)), "1, 6, 7, 2, 9", "SER-1"):
            self.assertNotIn(leak, out + self.files())

    def test_unlock_needs_dot_test_and_budget_and_confirmation(self):
        code, out = self.run_cli("unlock")
        self.assertEqual((code, self.record.used()), (2, 0))
        self.record.set_dots("touch", GRID, True)
        self.assertEqual(self.run_cli("unlock", answers=["draw"])[0], 1)
        self.assertEqual(self.record.used(), 0)
        for _ in range(3):
            self.record.reserve()
        code, out = self.run_cli("unlock", answers=["DRAW"])
        self.assertEqual(code, 2)
        self.assertIn("limit", out)
        self.assertEqual(self.lnk.bridge.sent if self.lnk.bridge else [], [])

    def test_unlock_refuses_agents_and_pipes(self):
        self.assertEqual(self.run_cli("unlock", tty=False)[0], 2)
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1"}):
            code, out = self.run_cli("unlock")
        self.assertEqual(code, 2)
        self.assertIn("AI agent", out)

    def test_reference_success_is_refunded(self):
        self.record.set_role("reference")
        self.record.set_dots("touch", GRID, True)
        self.assertEqual(self.run_cli("unlock", answers=["DRAW", "y"])[0], 0)
        self.assertEqual(self.record.used(), 0)

    def test_dry_run_reveals_and_sends_nothing(self):
        code, out = self.run_cli("unlock", "--dry-run")
        self.assertEqual(code, 0)
        self.assertNotIn(SECRET, out)
        self.assertEqual(self.lnk.bridge.sent, [])

    def test_dots_pass_and_fail(self):
        plan = [(0, 0, True), (0.5, 0.5, False), (2, 2, True)]
        with mock.patch.object(gestures, "dot_test_plan", lambda: plan):
            self.assertEqual(self.run_cli("dots", answers=["", "1 3"])[0], 0)
            self.assertTrue(self.record.dots_passed("touch", GRID))
            self.lnk = self.make_link()
            self.assertEqual(self.run_cli("dots", answers=["", "1 2 3"])[0], 1)
        self.assertFalse(self.record.dots_passed("touch", GRID))
        self.assertEqual(self.record.used(), 0)

    def test_calibrate_rejects_bad_values(self):
        self.assertEqual(self.run_cli("calibrate", "--set", "0,0,2,1")[0], 2)
        self.assertEqual(self.run_cli("calibrate", "--after-swipe", "99")[0], 2)
        self.assertEqual(self.run_cli("calibrate", "--set", "0.1,0.4,0.9,0.8")[0], 0)
        self.assertEqual(profiles.load(profiles.DEFAULT)["grid"], [0.1, 0.4, 0.9, 0.8])

    def test_calibrate_rejects_other_models(self):
        with mock.patch.object(adb, "measure_grid", lambda: tuple(GRID)), \
             mock.patch.object(adb, "build_info", lambda: {"ro.product.device": "other"}):
            self.assertEqual(self.run_cli("calibrate", "--adb")[0], 2)


def report_bits(desc):
    """Total input report size declared by a HID descriptor."""
    i = size = count = total = depth = 0
    while i < len(desc):
        prefix = desc[i]
        n = (0, 1, 2, 4)[prefix & 3]
        value = int.from_bytes(desc[i + 1 : i + 1 + n], "little")
        tag = prefix & 0xFC
        if tag == 0x74:
            size = value
        elif tag == 0x94:
            count = value
        elif tag == 0x80:
            total += size * count
        depth += {0xA0: 1, 0xC0: -1}.get(tag, 0)
        i += 1 + n
    assert i == len(desc) and depth == 0, "malformed descriptor"
    return total


class DescriptorTests(unittest.TestCase):
    def test_reports_match_descriptors(self):
        self.assertEqual(report_bits(pb.TOUCHSCREEN_REPORT_DESC), 8 * len(pb.build_touch_report(True, 0, 0)))
        self.assertEqual(report_bits(pointer.SINGLE_TOUCH_DESC), 8 * 5)
        self.assertEqual(report_bits(pb.MOUSE_REPORT_DESC), 8 * 3)
        self.assertEqual(report_bits(pb.KEYBOARD_REPORT_DESC), 8 * 8)
        self.assertEqual(report_bits(session.CONSUMER_DESC), 8)
        self.assertEqual(report_bits(pb.SYSTEM_REPORT_DESC), 8)


class FakeLibusb:
    """Emulates the few libusb calls used by link.scan, at the ctypes level."""

    def __init__(self, open_code=0, transfer_code=0):
        self.open_code, self.transfer_code, self.closed = open_code, transfer_code, 0
        self.devs = (link.ctypes.c_void_p * 2)(11, 22)

    def libusb_init(self, ctx):
        return 0

    def libusb_exit(self, ctx):
        pass

    def libusb_get_device_list(self, ctx, out):
        out._obj.contents = link.ctypes.c_void_p.from_buffer(self.devs)
        return 2

    def libusb_free_device_list(self, devs, unref):
        pass

    def libusb_get_device_descriptor(self, dev, out):
        out._obj.idVendor = 0x2717 if dev == 11 else 0x1D6B
        out._obj.idProduct, out._obj.iSerialNumber = 0xFF40, 3
        return 0

    def libusb_open(self, dev, handle):
        return self.open_code

    def libusb_close(self, handle):
        self.closed += 1

    def libusb_get_string_descriptor_ascii(self, handle, index, buf, size):
        buf[0:5] = b"SER-1"
        return 5

    def libusb_control_transfer(self, handle, kind, req, val, idx, buf, size, timeout):
        if self.transfer_code:
            return self.transfer_code
        data = b"\x02\x00" if req == link.AOA_GET_PROTOCOL else bytes([9, 4, 0, 0, 3, 6, 1, 1, 0])
        buf[0 : len(data)] = data
        return len(data)


class ScanTests(unittest.TestCase):
    def test_scan(self):
        lib = FakeLibusb()
        found = link.scan(lib)
        self.assertEqual([(p.vid, p.aoa, p.serial, p.interfaces, p.error) for p in found],
                         [(0x2717, 2, "SER-1", ((6, 1, 1),), "")])
        self.assertEqual(lib.closed, 1)

    def test_scan_reports_driver_problem(self):
        found = link.scan(FakeLibusb(open_code=-12))
        self.assertIn("Zadig", found[0].error)

    def test_scan_reports_adb_holding_the_phone(self):
        # Seen on Windows with USB debugging on: adb's server owns the interface.
        found = link.scan(FakeLibusb(open_code=-3))
        self.assertIn("adb kill-server", found[0].error)

    def test_scan_reports_windows_mtp_driver(self):
        # Seen on a real Redmi 9T: opening succeeds, every transfer gives -5.
        found = link.scan(FakeLibusb(transfer_code=-5))
        self.assertIn("no usable driver", found[0].error)
        self.assertIn("Zadig", found[0].error)


class MtpEndpointTests(unittest.TestCase):
    BULK_AND_INTERRUPT = "0705810200020007050102000200" "070582031c0006"

    def endpoints(self, interface_class):
        return link.mtp_endpoints(bytes.fromhex(
            "0902270001010080fa" "0904000003" + interface_class + "05" + self.BULK_AND_INTERRUPT))

    def test_vendor_class_mtp(self):
        # Layout of a real Redmi 9T in File Transfer mode.
        self.assertEqual(self.endpoints("ffff00"), (0, 0x81, 0x01))

    def test_adb_is_not_mtp(self):
        self.assertIsNone(self.endpoints("ff4201"))

    def test_accessory_without_interrupt_is_not_mtp(self):
        config = bytes.fromhex("0904000002ffff0000" "07058102000200" "07050102000200")
        self.assertIsNone(link.mtp_endpoints(config))


class AdbTests(unittest.TestCase):
    def test_pattern_bounds(self):
        node = '<node resource-id="com.android.systemui:id/{}" class="android.view.View" bounds="{}"/>'
        xml = (node.format("keyguard_pattern_view", "[0,800][1080,2340]")
               + node.format("lockPatternView", "[108,1000][972,1864]"))
        self.assertEqual(adb.parse_pattern_bounds(xml, (1080, 2340)),
                         (0.1, 0.42735, 0.9, 0.79658))
        with self.assertRaises(adb.AdbError):
            adb.parse_pattern_bounds("<hierarchy/>", (1080, 2340))


class ProfileTests(unittest.TestCase):
    def test_shipped_profiles_are_valid(self):
        for name in profiles.available():
            raw = json.loads((Path(profiles.__file__).parent / f"{name}.json").read_text())
            self.assertEqual(profiles.validate(raw)["id"], name)


if __name__ == "__main__":
    unittest.main()
