# Galaxy Book settings

A small "Samsung Settings" for the Galaxy Book4 Edge on Linux: a tray icon, a
settings window and Samsung-style pop-ups (a rounded pill with an icon and a
line of text).

The home page shows the whole laptop with its real state (display colours, camera
light, fans, keyboard light, charge and where charging stops). Click a part of it, a row below it
or an icon on the left to open its settings. The layout follows
[GalaxyBudsClient](https://github.com/timschneeb/GalaxyBudsClient) (Galaxy Buds
Manager), and the accent colour is your desktop's.

| Part | What it shows / does | How (no root needed) |
|---|---|---|
| Camera and mic | Block camera, with "camera is in use" from the blue light; mute microphone | `fn-f10/camera-block.sh` from linux-book4e (WirePlumber); `wpctl` |
| Performance | Silent / Optimized / Performance (the fan and speed modes); pop-up when Fn+F11 changes it | the EC driver's `performance_mode` file (changed through the udev rules below) |
| Fans (under Performance) | Fan speed (about 2800–4700 rpm; the laptop runs the fan itself) | the EC driver's hwmon `fan1_input`, from the EC's fan-level reports (none until the first change after boot) |
| Keyboard light | Off, low, medium, high; follows Fn+F9 with a pop-up and keeps KDE's slider in step | UPower `KbdBacklight` (logind `SetBrightness` as fallback) on `samsung-galaxybook::kbd_backlight`; Fn+F9 is noticed from the EC's interrupt count, as the kernel has no `LEDS_BRIGHTNESS_HW_CHANGED` |
| Display | Samsung's colour modes: Auto, AMOLED (the panel's full range), P3, Adobe RGB, sRGB | `kscreen-doctor` on KDE Plasma 6.1 or newer (Wayland); a screen shader on Hyprland; see below |
| Battery | Protect battery on/off, stopping at 60, 70, 80 or 90%; charge, state, power, capacity, cycles, voltage (no health: the EC reports a fixed capacity, not wear) | `/sys/class/power_supply/samsung-galaxybook-battery`; the limit is its `charge_control_end_threshold` (needs the newer EC driver and the udev rules below) |
| Drivers | Whether the EC driver with Fn+F10, the Fn+F10 service and the camera-light dts are in use | `/proc/bus/input/devices`, `systemctl`, `/sys/class/leds` |

### Display colours

On Windows, Samsung Settings switches between these modes. On the 16-inch model's screen
(SDC4188) this app uses the same correction numbers as Windows; on other screens they are
worked out from the colours the screen reports (its EDID). AMOLED sends colours to the
panel unchanged, which is also what desktops do by default. White and grey stay the same
in every mode.

**Auto** looks at the active window. Video players and photo viewers get the calmer
setting Samsung made for them, photo editors get sRGB, and everything else AMOLED. The
whole screen changes, not just that window. The app lists are `AUTO_APPS` in
`book4e-settings.py`. Which apps Samsung gives sRGB to wasn't clear, so that part is a guess.

| Desktop | How |
|---|---|
| KDE Plasma 6.1 or newer (Wayland) | ICC profiles in `~/.local/share/icc/book4e-*.icc`, set with `kscreen-doctor`; KDE remembers them. For Auto, a small script in KWin tells the app which window is active |
| Hyprland | a screen shader (`decoration:screen_shader`) for the laptop's own screen, set with `hyprctl`; your config file isn't changed, and the app sets it again at login and after a reload. If you already use a screen shader, the app leaves it alone. Not Hyprland's `icc` option: its table is too coarse and turns dark greys nearly black (0.57) |
| Others | not available yet; the rest of the app works |

To undo it, pick AMOLED.

### Protect battery

The laptop's controller stops the charge at the limit by itself, also when this app
isn't running. Resetting the BIOS turns the limit off. So the app remembers your
choice (`~/.config/book4e-settings/settings.json`) and sends it again at login if it
was lost, which is also how Samsung Settings does it on Windows. Until you choose
something in the app, it never changes the limit.

### Changing things without sudo

The performance mode and the charge limit belong to root. The udev rules in
[`udev/70-book4e-settings.rules`](udev/70-book4e-settings.rules) let administrators
(members of `wheel`, or `sudo` on Debian and Ubuntu) change them. The Fedora package and
`install-settings-app.sh` install them for you; with the AppImage, see below.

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

It bundles Python and PySide6. An AppImage can't install udev rules, so to change the
performance mode and the charge limit, also download `70-book4e-settings.rules` from the
same release (on Debian and Ubuntu, change `wheel` to `sudo` in it) and run

```
sudo cp 70-book4e-settings.rules /etc/udev/rules.d/
sudo udevadm control --reload
sudo udevadm trigger
```

To have it
start in the tray at login, add it in your desktop's autostart settings with
`--hidden`.

**Fedora package:** download `book4e-settings-*.noarch.rpm` from the
[releases](https://github.com/LightNutria2140/book4e-settings/releases), then

```
sudo dnf install ./book4e-settings-*.noarch.rpm
```

It puts `book4e-settings` in `/usr/bin`, adds "Galaxy Book settings" to the app
menu, installs the udev rules and starts it hidden in the tray at every login (log out and in, or start
it from the menu). `sudo dnf remove book4e-settings` undoes it.

**Without the package** (any distribution, just for your user):

```
bash install-settings-app.sh install     # as your user; asks for sudo once, for the udev rules
```

Needs Python 3 with PySide6 (`sudo dnf install python3-pyside6`; Debian/Ubuntu:
`python3-pyside6.qtwidgets python3-pyside6.qtdbus python3-pyside6.qtsvg`; Arch: `pyside6`). It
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
- **SamsungSystemSupportEngine.exe**, the Samsung Settings service: controller
  command `0xe9` reads (`0x91`) and sets (`0x90`, percent, 0 = off) the charge limit.
  The service keeps the choice in the Windows registry and sends it at every start.
- **Samsung's panel driver and Color Engine**: the four colour profiles (panel, `P`, `A`
  and `S` for P3, Adobe RGB and sRGB) with the correction each one applies, and the
  automatic mode's app lists and its video and photo setting.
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
sudo dnf install rpm-build desktop-file-utils systemd-rpm-macros
bash packaging/build-rpm.sh                 # RPMs, in dist/
```

Publishing a release on GitHub (tag such as `v0.1.0`) runs
`.github/workflows/release.yml`, which builds the AppImages (x86_64 and aarch64)
and the RPM and attaches them to the release.

## Licence

MIT, see [LICENSE](LICENSE).
