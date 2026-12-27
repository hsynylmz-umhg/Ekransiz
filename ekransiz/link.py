"""USB link to exactly one phone, on top of the vendored AOA/MTP engine."""

import ctypes
import threading
import time
from dataclasses import dataclass, field

from . import store
from ._vendor import phone_bridge as pb

AOA_GET_PROTOCOL = 51
NO_DRIVER = "no usable driver (Windows: bind WinUSB to the phone with Zadig)"
LIBUSB_ERRORS = {
    -1: "I/O error",
    -3: "access denied (Windows: adb may hold the phone, run 'adb kill-server'; "
        "Linux: install udev/51-ekransiz.rules)",
    -4: "device disconnected",
    # Windows' own MTP driver sits on WinUSB, so opening works but no interface is usable.
    -5: NO_DRIVER,
    -6: "busy: another program holds the phone",
    -9: "request refused by the phone",
    -12: NO_DRIVER,
}


class LinkError(RuntimeError):
    pass


def describe(code):
    return LIBUSB_ERRORS.get(code, f"libusb error {code}")


@dataclass
class Phone:
    vid: int
    pid: int
    error: str = ""
    aoa: int = 0
    interfaces: tuple = ()
    serial: str = field(default="", repr=False)  # never printed

    @property
    def key(self):
        return store.device_key(self.serial)


def load_libusb(path=None):
    lib = pb.load_libusb(pb.find_libusb(path))
    lib.libusb_get_string_descriptor_ascii.argtypes = [
        ctypes.c_void_p, ctypes.c_uint8, ctypes.c_char_p, ctypes.c_int,
    ]
    lib.libusb_get_string_descriptor_ascii.restype = ctypes.c_int
    return lib


def _interfaces(config):
    """List (class, subclass, protocol) from a raw configuration descriptor."""
    found, i = [], 0
    while i + 1 < len(config) and config[i] >= 2:
        if config[i + 1] == 4 and i + 9 <= len(config):
            found.append(tuple(config[i + 5 : i + 8]))
        i += config[i]
    return tuple(found)


def mtp_endpoints(config):
    """Find MTP that uses the vendor class -> (interface, bulk in, bulk out) or None.

    Android may describe MTP as ff/ff/00 instead of the standard 06/01/01. The
    accessory interface has the same class but no interrupt endpoint.
    """
    groups, i = [], 0
    while i + 1 < len(config) and config[i] >= 2:
        d = config[i : i + config[i]]
        if d[1] == 4 and len(d) >= 9:
            groups.append((d[2], tuple(d[5:8]), {}))
        elif d[1] == 5 and len(d) >= 4 and groups:
            groups[-1][2][(d[3] & 3, d[2] & 0x80)] = d[2]
        i += config[i]
    for number, kind, ends in groups:
        if kind == (255, 255, 0) and {(2, 0x80), (2, 0), (3, 0x80)} <= set(ends):
            return number, ends[(2, 0x80)], ends[(2, 0)]
    return None


class Bridge(pb.PhoneBridge):
    """The vendored engine, plus support for vendor-class MTP."""

    def _discover_mtp_endpoints(self):
        super()._discover_mtp_endpoints()
        if self.ep_in and self.ep_out:
            return
        buf = ctypes.create_string_buffer(512)
        n = self.lib.libusb_control_transfer(self.h, 0x80, 6, 0x0200, 0, buf, 512, 1000)
        found = mtp_endpoints(buf.raw[: max(n, 0)])
        if found:
            self.mtp_iface, self.ep_in, self.ep_out = found


def scan(lib):
    """Return every connected phone-like USB device. Sends no input."""
    ctx = ctypes.c_void_p()
    if lib.libusb_init(ctypes.byref(ctx)) != 0:
        raise LinkError("libusb could not start")
    phones = []
    devs = ctypes.POINTER(ctypes.c_void_p)()
    try:
        count = lib.libusb_get_device_list(ctx, ctypes.byref(devs))
        for i in range(max(count, 0)):
            desc = pb.DeviceDescriptor()
            if lib.libusb_get_device_descriptor(devs[i], ctypes.byref(desc)) != 0:
                continue
            if desc.idVendor not in pb.ANDROID_VIDS:
                continue
            phone = Phone(desc.idVendor, desc.idProduct)
            phones.append(phone)
            handle = ctypes.c_void_p()
            code = lib.libusb_open(devs[i], ctypes.byref(handle))
            if code != 0:
                phone.error = describe(code)
                continue
            try:
                buf = ctypes.create_string_buffer(256)
                n = lib.libusb_get_string_descriptor_ascii(handle, desc.iSerialNumber, buf, 256)
                if desc.iSerialNumber and n > 0:
                    phone.serial = buf.raw[:n].decode("ascii", "replace")
                cfg = ctypes.create_string_buffer(512)
                n = lib.libusb_control_transfer(handle, 0x80, 6, 0x0200, 0, cfg, 512, 1000)
                phone.interfaces = _interfaces(cfg.raw[: max(n, 0)])
                ver = ctypes.create_string_buffer(2)
                n = lib.libusb_control_transfer(handle, 0xC0, AOA_GET_PROTOCOL, 0, 0, ver, 2, 1000)
                if n == 2:
                    phone.aoa = int.from_bytes(ver.raw[:2], "little")
                else:
                    phone.error = f"AOA query failed: {describe(n)}"
            finally:
                lib.libusb_close(handle)
        if count >= 0:
            lib.libusb_free_device_list(devs, 1)
    finally:
        lib.libusb_exit(ctx)
    return phones


def pick(phones, key=None):
    """Choose the only phone present. Two phones is always an error."""
    if not phones:
        raise LinkError("No phone found on USB. Run 'ekransiz doctor'.")
    if len(phones) > 1:
        raise LinkError("More than one phone is connected. Leave only one plugged in.")
    phone = phones[0]
    if phone.error:
        raise LinkError(f"Phone found but not usable: {phone.error}")
    if phone.aoa < 2:
        raise LinkError("This phone does not report AOA 2.0, so HID input cannot work.")
    if key and phone.key != key:
        raise LinkError("A different phone is connected now. Stopping.")
    return phone


class Link:
    """Open phone plus its virtual HID devices. All USB traffic is serialized."""

    def __init__(self, lib, scanner=scan, bridge_factory=Bridge):
        self.lib, self._scan, self._bridge_factory = lib, scanner, bridge_factory
        self.lock = threading.RLock()
        self.phone = pick(self._scan(lib))
        self.key = self.phone.key
        self.bridge = self.hid = None
        self._registered = {}
        self._open()

    def _open(self):
        self.bridge = self._bridge_factory(self.lib, self.phone.vid, self.phone.pid)
        self.hid = pb.HidSession(self.bridge._ctrl)

    def register(self, devices):
        """Register {hid_id: descriptor}, skipping ones already active."""
        with self.lock:
            for hid_id, descriptor in devices.items():
                if hid_id not in self._registered:
                    self.hid.register(hid_id, descriptor)
                    self._registered[hid_id] = descriptor
            self.hid.wait_ready()

    def send(self, hid_id, report):
        with self.lock:
            self.hid.send(hid_id, report)

    def close(self):
        with self.lock:
            if self.bridge:
                self.hid.close()
                self.bridge.close()
                self.bridge = None

    def reconnect(self, timeout=60, gone_first=False):
        """Wait for the *same* phone to come back, then restore its HID devices."""
        with self.lock:
            self.close()
            deadline = time.monotonic() + timeout
            gone = not gone_first
            last = "phone did not come back"
            while time.monotonic() < deadline:
                try:
                    phones = self._scan(self.lib)
                    if not phones:
                        gone = True
                    elif gone:
                        self.phone = pick(phones, self.key)
                        self._open()
                        devices, self._registered = self._registered, {}
                        try:
                            self.register(devices)
                        except RuntimeError:
                            self._registered = devices
                            raise
                        return
                except RuntimeError as exc:
                    last = str(exc)
                    self.close()
                time.sleep(0.5)
            if not gone:
                last = "the phone never disconnected; check that you unplugged the right cable"
            raise LinkError(f"Reconnect timed out: {last}")
