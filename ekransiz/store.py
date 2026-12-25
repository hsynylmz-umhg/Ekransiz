"""Local state: per-phone attempt ledger, checks, and calibration.

The ledger is a directory of write-once files. An attempt is reserved with an
exclusive create *before* the finger goes down, so a crash, a second process
or a pulled cable can never make an attempt disappear.
"""

import hashlib
import json
import os
import time
from pathlib import Path

MAX_ATTEMPTS = 3
ROLES = ("target", "reference")


class AttemptLimit(RuntimeError):
    pass


def home():
    override = os.environ.get("EKRANSIZ_HOME")
    if override:
        return Path(override)
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ekransiz"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "ekransiz"


def device_key(serial):
    if not serial:
        raise RuntimeError(
            "The phone's USB serial number is unreadable, so attempts cannot be "
            "tracked for it. Refusing to continue."
        )
    return hashlib.sha256(b"ekransiz:" + serial.encode()).hexdigest()[:16]


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


class PhoneRecord:
    """Everything remembered about one physical phone."""

    def __init__(self, key):
        self.dir = home() / "phones" / key

    @property
    def role(self):
        return read_json(self.dir / "role.json", {}).get("role", "target")

    def set_role(self, role):
        if role not in ROLES:
            raise ValueError("Unknown role")
        if role == "reference" and any(a["role"] == "target" for a in self.attempts()):
            raise RuntimeError(
                "This phone already has attempts recorded as a target. "
                "It cannot be turned into a reference phone."
            )
        write_json(self.dir / "role.json", {"role": role})

    def attempts(self):
        folder = self.dir / "attempts"
        result = []
        for path in sorted(folder.glob("[0-9]*.json")) if folder.exists() else []:
            try:
                role = json.loads(path.read_text(encoding="utf-8")).get("role")
            except (ValueError, AttributeError):
                role = None  # damaged file: still an attempt, strictest role
            outcome = read_json(folder / (path.stem + ".outcome"), {}).get("outcome", "unknown")
            result.append(
                {"role": role if role in ROLES else "target", "outcome": outcome, "stem": path.stem}
            )
        return result

    def used(self):
        """Attempts counted against the cap.

        Target attempts count forever. On a reference phone (visible screen) a
        success you confirmed clears the earlier reference attempts, matching
        Android, which resets its own counter after a correct pattern.
        """
        target = reference = 0
        for attempt in self.attempts():
            if attempt["role"] == "target":
                target += 1
            elif attempt["outcome"] == "success":
                reference = 0
            else:
                reference += 1
        return target + reference

    def remaining(self):
        return max(0, MAX_ATTEMPTS - self.used())

    def reserve(self):
        """Durably record one attempt, or raise. Call right before touch-down."""
        if self.remaining() < 1:
            raise AttemptLimit(
                f"Attempt limit reached ({MAX_ATTEMPTS}). No pattern will be drawn on this phone."
            )
        folder = self.dir / "attempts"
        folder.mkdir(parents=True, exist_ok=True)
        stem = f"{len(self.attempts()) + 1:04d}"
        # "x" fails if another process reserved the same slot first.
        with open(folder / (stem + ".json"), "x", encoding="utf-8") as f:
            json.dump({"role": self.role, "time": int(time.time())}, f)
            f.flush()
            os.fsync(f.fileno())
        return stem

    def finish(self, stem, outcome):
        write_json(self.dir / "attempts" / (stem + ".outcome"), {"outcome": outcome})

    # The dot test is only valid for the backend and grid it was run with.
    def dots_passed(self, backend, grid):
        return read_json(self.dir / "dots.json", {}) == {"backend": backend, "grid": list(grid)}

    def set_dots(self, backend, grid, passed):
        if passed:
            write_json(self.dir / "dots.json", {"backend": backend, "grid": list(grid)})
        else:
            (self.dir / "dots.json").unlink(missing_ok=True)
