"""Device profiles: one JSON file per model, plus the user's local calibration."""

import json
from pathlib import Path

from .. import store
from ..pattern import check_grid

DEFAULT = "redmi-9t-lime"
CALIBRATION_FIELDS = ("grid", "swipe_up", "delays", "mouse", "targets", "measured_on")


def available():
    return sorted(p.stem for p in Path(__file__).parent.glob("*.json"))


def _local_path(profile_id):
    return store.home() / "calibration" / f"{profile_id}.json"


def validate(profile):
    if profile.get("grid") is not None:
        check_grid(profile["grid"])
    if len(profile["swipe_up"]) != 4 or not all(0 <= v <= 1 for v in profile["swipe_up"]):
        raise ValueError("swipe_up must be four numbers between 0 and 1")
    for name in ("after_wake", "after_swipe"):
        if not 0 <= profile["delays"][name] <= 10:
            raise ValueError(f"delay {name} must be between 0 and 10 seconds")
    for x, y in profile["targets"].values():
        if not (0 <= x <= 1 and 0 <= y <= 1):
            raise ValueError("targets must be between 0 and 1")
    return profile


def load(profile_id):
    if profile_id not in available():
        raise ValueError(f"Unknown profile. Available: {', '.join(available())}")
    path = Path(__file__).parent / f"{profile_id}.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    for key, value in store.read_json(_local_path(profile_id), {}).items():
        if key not in CALIBRATION_FIELDS:
            raise ValueError(f"Unexpected field in local calibration: {key}")
        profile[key] = {**profile.get(key, {}), **value} if isinstance(value, dict) else value
    return validate(profile)


def save_local(profile_id, **changes):
    path = _local_path(profile_id)
    data = store.read_json(path, {})
    for key, value in changes.items():
        data[key] = {**data.get(key, {}), **value} if isinstance(value, dict) else value
    store.write_json(path, data)
