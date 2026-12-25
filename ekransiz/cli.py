"""Command line interface."""

import argparse
import getpass
import json
import os
import platform
import shutil
import sys

from . import __version__, adb, gestures, pattern, pointer, profiles, session, store
from .link import Link, load_libusb, scan

AGENT_VARS = ("CLAUDECODE", "CODEX_SANDBOX", "CURSOR_AGENT", "GEMINI_CLI")


def ask(question):
    return input(f"{question} ").strip()


def yes(question):
    return ask(f"{question} [y/N]").lower() in ("y", "yes")


def require_human():
    """The pattern may only be typed by a person at a real terminal."""
    if any(os.environ.get(v) for v in AGENT_VARS):
        raise RuntimeError(
            "This command asks for your pattern and will not run inside an AI agent. "
            "Open a normal terminal and run it yourself."
        )
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise RuntimeError("This command needs an interactive terminal (on Windows: PowerShell, not Git Bash).")


def read_pattern():
    print("Dots are numbered  1 2 3 / 4 5 6 / 7 8 9.  Typing stays invisible.")
    first = pattern.parse(getpass.getpass("Pattern: "))
    if first != pattern.parse(getpass.getpass("Pattern again: ")):
        raise pattern.PatternError("The two entries differ.")
    if not pattern.is_safe(first):
        raise pattern.PatternError("No safe route exists for this pattern.")
    return first


def need_grid(profile):
    if not profile["grid"]:
        raise RuntimeError(
            "No pattern grid yet. On the working phone run 'ekransiz calibrate --adb' "
            "or 'ekransiz calibrate --set x0,y0,x1,y1'."
        )


# --- commands ---------------------------------------------------------------
def cmd_doctor(args):
    print(f"ekransiz {__version__} | {platform.system()} {platform.release()} | Python {platform.python_version()}")
    for tool in ("adb", "scrcpy"):
        print(f"{tool}: {'found' if shutil.which(tool) else 'not found'}")
    lib = load_libusb(args.libusb)
    print("libusb: found")
    phones = scan(lib)
    if not phones:
        print("phone: none seen. Unlock it, use a data cable, and try another USB port.")
        return 1
    ok = len(phones) == 1
    for phone in phones:
        kinds = {(6, 1, 1): "MTP/PTP", (255, 255, 0): "vendor (MTP or accessory)", (255, 66, 1): "ADB"}
        names = [kinds.get(i, "%02x/%02x/%02x" % i) for i in phone.interfaces]
        print(f"phone: {phone.vid:04x}:{phone.pid:04x} | AOA {phone.aoa or '?'} | "
              f"serial {'readable' if phone.serial else 'NOT readable'} | {', '.join(names) or 'no interfaces read'}")
        if phone.error:
            print(f"  problem: {phone.error}")
        ok = ok and not phone.error and phone.aoa >= 2 and bool(phone.serial)
    if len(phones) > 1:
        print("problem: leave only one phone connected")
    if ok and args.hid:
        ok = hid_check(lib, profiles.load(args.profile))
    print("RESULT: ready" if ok else "RESULT: not ready")
    return 0 if ok else 1


def hid_check(lib, profile):
    """Register each virtual device and remove it again. Sends no touches."""
    try:
        before = adb.touch_device_types()
    except adb.AdbError:
        before = None
    accepted = {}
    for name in pointer.BACKENDS:
        link = Link(lib)
        try:
            link.register(pointer.make(name, link, profile).devices)
            detail = "accepted by the kernel"
            if before is not None:
                try:
                    new = adb.touch_device_types()
                    for kind in before:
                        if kind in new:
                            new.remove(kind)
                    detail += f"; Android sees: {', '.join(new) or 'no touch device'}"
                except adb.AdbError:
                    pass
            accepted[name] = True
        except RuntimeError as exc:
            detail = f"rejected: {exc}"
        finally:
            link.close()
        print(f"hid {name}: {detail}")
    return accepted.get("touch", False)


def cmd_role(args):
    link = Link(load_libusb(args.libusb))
    link.close()
    record = store.PhoneRecord(link.key)
    if args.role == "reference":
        print("A reference phone has a WORKING screen that you can see.")
        if ask("Type SCREEN WORKS to confirm:") != "SCREEN WORKS":
            print("Unchanged.")
            return 1
    record.set_role(args.role)
    print(f"This phone is now a {args.role} phone.")


def cmd_status(args):
    link = Link(load_libusb(args.libusb))
    link.close()
    record, profile = store.PhoneRecord(link.key), profiles.load(args.profile)
    print(f"role: {record.role}")
    print(f"attempts used: {record.used()} of {store.MAX_ATTEMPTS}")
    print(f"grid: {profile['grid'] or 'not calibrated'}")
    if profile["grid"]:
        print(f"dot test ({args.backend}): "
              f"{'passed' if record.dots_passed(args.backend, profile['grid']) else 'not passed'}")


def cmd_calibrate(args):
    changes = {}
    if args.adb:
        changes["grid"] = list(adb.measure_grid())
        changes["measured_on"] = adb.build_info()
        expected = profiles.load(args.profile)["codename"]
        if changes["measured_on"]["ro.product.device"] != expected:
            raise RuntimeError(f"This phone is not '{expected}'. Nothing was saved.")
    if args.set:
        changes["grid"] = list(pattern.check_grid(args.set.split(",")))
    for flag, key in ((args.after_wake, "after_wake"), (args.after_swipe, "after_swipe")):
        if flag is not None:
            changes.setdefault("delays", {})[key] = flag
    if not changes:
        raise RuntimeError("Nothing to change. Use --adb, --set, --after-wake or --after-swipe.")
    profiles.validate({**profiles.load(args.profile), **changes,
                       "delays": {**profiles.load(args.profile)["delays"], **changes.get("delays", {})}})
    profiles.save_local(args.profile, **changes)
    print(f"Saved: {json.dumps(changes)}")


def cmd_wake(args):
    """Wake and swipe up only."""
    profile = profiles.load(args.profile)
    link = Link(load_libusb(args.libusb))
    try:
        gestures.show_pattern_screen(link, pointer.make(args.backend, link, profile), profile)
    finally:
        link.close()
    print("Done. The pattern screen should be showing.")


def cmd_dots(args):
    profile = profiles.load(args.profile)
    need_grid(profile)
    link = Link(load_libusb(args.libusb))
    record = store.PhoneRecord(link.key)
    plan = gestures.dot_test_plan()
    print(f"{len(plan)} single touches follow, some placed between dots on purpose.\n"
          "Hold the phone and note which numbers vibrate (or light up a dot).\n"
          "Single dots are not unlock attempts.")
    ask("Lock the phone, then press Enter.")
    try:
        point = pointer.make(args.backend, link, profile)
        gestures.show_pattern_screen(link, point, profile)
        gestures.run_dot_test(point, profile, plan, lambda n: print(f"  touch {n}", flush=True))
    finally:
        link.close()
    answer = ask("Which numbers did you notice? (for example: 1 3 4, or 'none')")
    noticed = set() if answer.lower() == "none" else {int(v) for v in answer.replace(",", " ").split()}
    expected = {n for n, (_, _, hit) in enumerate(plan, 1) if hit}
    record.set_dots(args.backend, profile["grid"], noticed == expected)
    if noticed == expected:
        print("PASSED: the grid is right for this phone.")
        return 0
    print(f"FAILED: expected {sorted(expected)}, you noticed {sorted(noticed)}.\n"
          "None at all: wake/swipe timing, touch vibration turned off, or this backend does not work here.\n"
          "Some: the grid is off. Recalibrate before drawing a pattern.")
    return 1


def cmd_unlock(args):
    require_human()
    profile = profiles.load(args.profile)
    need_grid(profile)
    if args.dry_run:
        dots = read_pattern()
        points = pattern.drag(dots, profile["grid"])
        print(f"OK: one continuous drag, about {sum(p[2] for p in points):.1f}s, "
              f"tolerates a grid error of {pattern.SAFETY:.0%} of a cell. Nothing was sent.")
        return 0

    link = Link(load_libusb(args.libusb))
    try:
        record = store.PhoneRecord(link.key)
        if not record.dots_passed(args.backend, profile["grid"]):
            if not args.no_dot_test:
                raise RuntimeError("Run 'ekransiz dots' on this phone first (same backend and grid).")
            print("WARNING: the grid is unconfirmed on this phone, so a miss is more likely.")
            if ask("Type NO VIBRATION to continue without the dot test:") != "NO VIBRATION":
                return 1
        if record.remaining() < 1:
            raise store.AttemptLimit("Attempt limit reached. No pattern will be drawn on this phone.")
        print(f"Role: {record.role}. This is attempt {record.used() + 1} of {store.MAX_ATTEMPTS}.")
        dots = read_pattern()
        if ask("Lock the phone, then type DRAW to use one attempt:") != "DRAW":
            print("Cancelled. No attempt was used.")
            return 1
        point = pointer.make(args.backend, link, profile)
        gestures.show_pattern_screen(link, point, profile)
        entry = gestures.draw(point, dots, profile, record)
        del dots
        print("Pattern drawn once.")
        if record.role == "reference":
            record.finish(entry, "success" if yes("Did the phone unlock?") else "fail")
            print(f"Attempts used: {record.used()} of {store.MAX_ATTEMPTS}.")
            if not args.session:
                return 0
        # A target phone always stays connected: if it locked itself again,
        # getting back in would cost another attempt.
        session.Session(link, point, profile).loop()
    finally:
        link.close()
    return 0


def cmd_session(args):
    profile = profiles.load(args.profile)
    link = Link(load_libusb(args.libusb))
    try:
        session.Session(link, pointer.make(args.backend, link, profile), profile).loop()
    finally:
        link.close()


def cmd_export(args):
    """Print the calibrated profile for a pull request. It holds no pattern or serial."""
    print(json.dumps(profiles.load(args.profile), indent=2))


def build_parser():
    p = argparse.ArgumentParser(prog="ekransiz", description=__doc__)
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--profile", default=profiles.DEFAULT, help="device profile (default: %(default)s)")
    p.add_argument("--backend", choices=pointer.BACKENDS, default="touch",
                   help="touch (default), single (experimental), mouse")
    p.add_argument("--libusb", help="path to the libusb-1.0 library")
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("doctor", help="check this computer and the phone; sends no input")
    c.add_argument("--hid", action="store_true", help="also test-register the virtual devices")
    c.set_defaults(func=cmd_doctor)
    c = sub.add_parser("role", help="mark the connected phone as reference or target")
    c.add_argument("role", choices=store.ROLES)
    c.set_defaults(func=cmd_role)
    sub.add_parser("status", help="attempts, role and calibration").set_defaults(func=cmd_status)
    c = sub.add_parser("calibrate", help="store grid and timing for this model")
    c.add_argument("--adb", action="store_true", help="measure the grid on a working phone")
    c.add_argument("--set", metavar="x0,y0,x1,y1", help="set the grid by hand (0..1)")
    c.add_argument("--after-wake", type=float, metavar="S")
    c.add_argument("--after-swipe", type=float, metavar="S")
    c.set_defaults(func=cmd_calibrate)
    sub.add_parser("wake", help="wake and swipe up only").set_defaults(func=cmd_wake)
    sub.add_parser("dots", help="single-dot vibration test").set_defaults(func=cmd_dots)
    c = sub.add_parser("unlock", help="draw your pattern once")
    c.add_argument("--dry-run", action="store_true", help="check the route, send nothing")
    c.add_argument("--session", action="store_true", help="stay connected afterwards (always on for a target phone)")
    c.add_argument("--no-dot-test", action="store_true", help="for phones whose vibration is off or broken")
    c.set_defaults(func=cmd_unlock)
    sub.add_parser("session", help="navigate an unlocked phone").set_defaults(func=cmd_session)
    sub.add_parser("export", help="print the calibrated profile").set_defaults(func=cmd_export)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args) or 0
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130
