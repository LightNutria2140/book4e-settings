# Galaxy Book settings

A small "Samsung Settings" for the Galaxy Book4 Edge on Linux: a tray icon, a
settings window and Samsung-style pop-ups (a rounded pill with an icon and a
line of text).

| Card | What it shows / does | How (no root needed) |
|---|---|---|
| Privacy | Block camera, with "camera is in use" from the blue light; mute microphone | `fn-f10/camera-block.sh` from linux-book4e (WirePlumber); `wpctl` |
| Performance mode | Silent / Optimized / Performance (the fan and speed modes); pop-up when Fn+F11 changes it | the EC driver's `performance_mode` file (needs its udev rule to change it without sudo) |
| Fan | Fan speed (about 2800–4700 rpm; the laptop runs the fan itself) | the EC driver's hwmon `fan1_input`, from the EC's fan-level reports (none until the first change after boot) |
| Keyboard | Keyboard light, off and levels 1–3; follows Fn+F9 with a pop-up and keeps KDE's slider in step | UPower `KbdBacklight` (logind `SetBrightness` as fallback) on `samsung-galaxybook::kbd_backlight`; Fn+F9 is noticed from the EC's interrupt count, as the kernel has no `LEDS_BRIGHTNESS_HW_CHANGED` |
| Battery | Charge, state, power, capacity, cycles, voltage (no health: the EC reports a fixed capacity, not wear) | `/sys/class/power_supply/samsung-galaxybook-battery`, read-only |
| Drivers | Whether the EC driver with Fn+F10, the Fn+F10 service and the camera-light dts are in use | `/proc/bus/input/devices`, `systemctl`, `/sys/class/leds` |

Battery charge limits are only shown, never changed.

**Fn+F1** (the Samsung Settings key) opens the window, as on Windows. That needs the
key service from linux-book4e's `fn-f10/` and its EC driver; the installer and the
package register the app with D-Bus so the key also starts it when it isn't running.

## Install

**AppImage (any distribution):** download `book4e-settings-*-aarch64.AppImage`
(x86_64 also available) from the
[releases](https://github.com/LightNutria2140/book4e-settings/releases), then

```
chmod +x book4e-settings-*.AppImage
./book4e-settings-*.AppImage
```

It bundles Python and PySide6, so nothing else needs installing. To have it
start in the tray at login, add it in your desktop's autostart settings with
`--hidden`.

**Fedora package:** download `book4e-settings-*.noarch.rpm` from the
[releases](https://github.com/LightNutria2140/book4e-settings/releases), then

```
sudo dnf install ./book4e-settings-*.noarch.rpm
```

It puts `book4e-settings` in `/usr/bin`, adds "Galaxy Book settings" to the app
menu and starts it hidden in the tray at every login (log out and in, or start
it from the menu). `sudo dnf remove book4e-settings` undoes it.

**Without the package** (any distribution, just for your user):

```
bash install-settings-app.sh install     # as your user, no sudo
```

Needs Python 3 with PySide6 (`sudo dnf install python3-pyside6`; Debian/Ubuntu:
`python3-pyside6.qtwidgets python3-pyside6.qtdbus`; Arch: `pyside6`). It
installs to `~/.local/share/book4e-settings/`, adds "Galaxy Book settings" to
the app menu and starts it hidden in the tray at login. Closing the window keeps
it in the tray; quit from the tray menu. `install-settings-app.sh remove` undoes
it.

Needs the Galaxy Book4 Edge kernel work from the linux-book4e repo: the
`samsung-galaxybook-ec` driver (Fn keys, performance modes, fan speed, keyboard
light) and its device tree. For Fn+F10 to block the camera as well, install the
service in linux-book4e's `fn-f10/`; its pop-ups then come from this app. The app
finds `camera-block.sh` in `/usr/local/libexec/book4e/` (the service's copy) or
`~/linux-book4e/fn-f10/`.

## Pop-ups from other programs

```
gdbus call --session -d io.github.book4e.Settings -o /Settings \
    -m io.github.book4e.Settings.Popup camera-off "Camera blocked"
```

The first argument is an icon name from the icon theme. `camera-block.sh` uses
this when the app is running and falls back to KDE's pop-up or a notification.

On Wayland the compositor decides where windows go, so on KDE the pop-up shows
in the middle of the screen. Tested on Fedora 45, KDE Plasma 6, dark and light
themes are both supported.

## How it was worked out

The Samsung side was worked out by Claude (Anthropic's AI assistant) from the
Samsung Windows files on this laptop's own Windows partition, copied read-only:

- **EC2.sys**, Samsung's embedded-controller driver: the event packets the
  controller sends (Fn keys, and type `04` packets carrying the fan level).
- **Samsung.Firmware.dll**, from Samsung Settings: the firmware (SABI) calls
  for performance and fan modes.
- **The BIOS update file** (`NX16_PAKX.cap`): its ACPI table (DSDT), unpacked
  and decompiled with `iasl`, shows what each Samsung Settings mode sends to
  the controller (`PRF3`: Silent `0x0a`, Optimized `0x00`, Performance `0x15`)
  and the fan speed for each level (`FAN0`: 2800/3300/3700/4700 rpm).

The findings went into the `samsung-galaxybook-ec` kernel driver in the
linux-book4e repo; this app reads what that driver exposes. No Samsung files
are included in either repo.

## Building the packages

```
bash packaging/appimage/build-appimage.sh   # AppImage for this machine's architecture, in dist/
sudo dnf install rpm-build desktop-file-utils
bash packaging/build-rpm.sh                 # RPMs, in dist/
```

Publishing a release on GitHub (tag such as `v0.1.0`) runs
`.github/workflows/release.yml`, which builds the AppImages (x86_64 and aarch64)
and the RPM and attaches them to the release.

## Licence

MIT, see [LICENSE](LICENSE).
