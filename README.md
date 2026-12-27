# Ekransiz

Unlock an Android phone whose screen is dead, using **your own known 3×3 pattern**, over a plain USB cable. Then turn on USB debugging so `adb` and `scrcpy` work. USB debugging can be off when you start.

The computer acts as a USB touchscreen through Android Open Accessory 2.0 (AOA).

> **Status: verified on hardware.** The first profile is the Xiaomi Redmi 9T (`lime`), measured on Android 12 / MIUI V14.0.3.0.SJQTRXM (Turkish) from Windows 11. `dots` passed and `unlock` succeeded 5 times in a row (screen off, USB debugging off); enabling USB debugging through the tool and the scrcpy UHID handoff were confirmed too.

This tool does not guess or bypass a lock. Use it only on a phone you own.

## Install

You need Python 3.9+, and [scrcpy](https://github.com/Genymobile/scrcpy) (it brings `adb`, and libusb on Windows).

**Linux**

```bash
sudo apt install libusb-1.0-0 adb scrcpy
sudo cp udev/51-ekransiz.rules /etc/udev/rules.d/ && sudo udevadm control --reload && sudo udevadm trigger
pip install -e .
```

**Windows** (use PowerShell, not Git Bash)

```powershell
winget install Genymobile.scrcpy
pip install -e .
```

Then open [Zadig](https://zadig.akeo.ie/), choose *Options → List All Devices*, select the phone and install **WinUSB**.

- The phone disappears from Explorer while WinUSB is active. To undo this, uninstall the device in Device Manager with "delete the driver" ticked, then reconnect it.
- The phone's USB ID can change with its USB mode and when USB debugging turns on, and each new ID may need Zadig again. Do this for every mode on the working phone first.

If the `ekransiz` command is not found, use `python -m ekransiz`.

## 1. Rehearse on a working phone of the same model

```bash
ekransiz doctor                 # sends no input
ekransiz doctor --hid           # test-registers the virtual devices, no touches
ekransiz role reference         # this phone has a screen you can see
```

Measure the grid. Turn USB debugging on for this step only, lock the phone, swipe up so the pattern dots show, then:

```bash
ekransiz calibrate --adb
```

If that fails, measure the square around the dots (one third of the square per dot, dots centred) and use `ekransiz calibrate --set x0,y0,x1,y1` with values from 0 to 1.

Turn USB debugging off again and rehearse:

```bash
ekransiz wake                   # wake + swipe up
ekransiz dots                   # single-dot test: feel for vibration
ekransiz unlock --dry-run       # checks the route, sends nothing
ekransiz unlock --session       # draws once, then stays connected
```

In the session, record the positions the broken phone will need. `snap` writes `captures/latest.html`; click the picture to read coordinates.

```text
mark file_transfer 0.50 0.71
mark miui_version 0.50 0.42
mark warning_checkbox 0.12 0.83
mark warning_ok 0.72 0.92
```

(The numbers are examples.) Positions depend on MIUI version, language and font size, so keep them the same on both phones where you can.

## 2. The phone with the dead screen

```bash
ekransiz doctor
ekransiz dots                   # single dots are not unlock attempts
ekransiz unlock                 # one attempt, then the session opens
```

Type `steps` in the session for the checklist. When `adb-check` says *Authorized*, quit and run:

```bash
scrcpy --keyboard=uhid --mouse=uhid
```

This drives the phone as physical input, so MIUI's separate "USB debugging (Security settings)" switch should not be needed.

## Safety

- **One attempt per run, no retry, three attempts in total per phone.** Each attempt is saved before the first touch, so a crash or pulled cable still counts. There is no reset command. On a *reference* phone, a success you confirm clears the count, as Android does itself.
- **`unlock` needs a passed `dots` test** with the same grid. The test touches dots off-centre on purpose, plus empty spots, so a pass shows there is margin.
- **Knight's moves** (such as 1→6) are routed between dots. A straight line there would leave only about 5% of a cell for error.
- **The pattern** is typed invisibly, held in memory only, and never printed, saved or accepted as an argument. `unlock` refuses to run without a terminal or inside known AI agents.
- **Screenshots may show private content.** They stay in `captures/`, which git ignores. Decide yourself whether to show one to an AI.

## If something does not work

| Symptom | Try |
|---|---|
| `access denied` on Linux | Install the udev rule, reconnect the cable |
| `access denied` on Windows | `adb kill-server`: adb holds the phone while USB debugging is on |
| `no usable driver` on Windows | Zadig, for the current USB mode |
| `snap` says the phone does not answer | With the phone unlocked, type `replug` and choose File Transfer |
| No USB prompt after `replug` | MIUI does not always show it. Try `replug` again; do not turn the screen off on a phone you cannot see, because locking it costs another attempt |
| `snap` says there is no file access | Switch USB to File Transfer; close the file manager |
| `dots`: nothing vibrates | `calibrate --after-swipe 2.5`; check that touch vibration is on |
| `dots`: only some match | Recalibrate the grid |
| Touch does nothing at all | `ekransiz --backend mouse dots` |

`--backend single` is touch without a Contact ID. Stock Android 10 and 12 should treat it as a trackpad on the `lime` kernel, so expect it to fail there.

## Add a phone model

See [CONTRIBUTING.md](CONTRIBUTING.md).

## Credits

The USB, AOA and MTP engine is [android-black-screen-rescue](https://github.com/khalilgihub/android-black-screen-rescue) by khalilgihub (MIT), included unmodified in `ekransiz/_vendor` at commit `901040b`. Ekransiz is MIT licensed.
