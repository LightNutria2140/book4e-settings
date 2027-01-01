#!/usr/bin/python3
# SPDX-License-Identifier: GPL-2.0-only
"""Galaxy Book4 Edge settings: a small "Samsung Settings" for Linux.

Tray icon + window with the camera block, microphone mute, keyboard light and
battery information, and Samsung-style pop-ups. Other programs (the Fn+F10
service) show a pop-up through D-Bus:

  gdbus call --session -d io.github.book4e.Settings -o /Settings \\
      -m io.github.book4e.Settings.Popup <icon-name> <text>

Nothing here needs root: the keyboard light is set through logind, the camera
block is fn-f10/camera-block.sh (WirePlumber), the microphone through wpctl.
The performance mode and the battery charge limit are the EC driver's files, which
udev rules open to administrators.

The charge limit you choose is remembered here and sent again at login if the laptop
lost it (a BIOS reset turns it off). Samsung Settings does the same on Windows.
"""
import glob
import json
import math
import os
import re
import shutil
import socket
import struct
import subprocess
import time
import sys

from PySide6.QtCore import (ClassInfo, QEasingCurve, QEvent, QObject, QPointF, QProcess,
                            QPropertyAnimation, QRectF, QSocketNotifier, Qt, QTimer,
                            Property, Signal, Slot)
from PySide6.QtDBus import QDBusConnection, QDBusInterface
from PySide6.QtGui import (QAction, QBrush, QColor, QFont, QGuiApplication,
                           QIcon, QLinearGradient, QPainter, QPainterPath,
                           QPalette, QPen)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QAbstractButton, QApplication, QBoxLayout,
                               QButtonGroup, QFrame, QHBoxLayout, QLabel, QMenu,
                               QPushButton, QScrollArea, QStackedWidget,
                               QSystemTrayIcon, QVBoxLayout, QWidget)

APP_ID = "io.github.book4e.Settings"
DBUS_PATH = "/Settings"
HERE = os.path.dirname(os.path.realpath(__file__))
KBD_LED = "samsung-galaxybook::kbd_backlight"
EC_IRQ_NAME = "4-0064"      # the EC's interrupt in /proc/interrupts (Fn keys, fan level)
UPOWER = ["busctl", "--system", "call", "org.freedesktop.UPower"]
CAM_LED = "/sys/class/leds/blue:indicator/brightness"
BATTERY = "/sys/class/power_supply/samsung-galaxybook-battery"
LIMIT_FILE = BATTERY + "/charge_control_end_threshold"
CONFIG_HOME = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
SETTINGS = os.path.join(CONFIG_HOME, "book4e-settings/settings.json")
BLOCK_CONF = os.path.join(CONFIG_HOME,
                          "wireplumber/wireplumber.conf.d/90-camera-block.conf")
EC_DIR = "/sys/bus/i2c/drivers/samsung-galaxybook-ec"
# EC mode -> (Samsung's name, description, pop-up icon)
MODES = {
    "quiet": ("Silent", "Quiet fans, lower speed.", "battery-profile-powersave-symbolic"),
    "balanced": ("Optimized", "The laptop balances fans and speed.", "speedometer"),
    "performance": ("Performance", "Faster fans for more speed.", "battery-profile-performance-symbolic"),
}


def mode_file():
    try:
        for d in sorted(os.listdir(EC_DIR)):
            f = os.path.join(EC_DIR, d, "performance_mode")
            if os.path.exists(f):
                return f
    except OSError:
        pass
    return None


def find_camera_block():
    for p in ("/usr/local/libexec/book4e/camera-block.sh",
              os.path.join(HERE, "../fn-f10/camera-block.sh"),
              os.path.expanduser("~/linux-book4e/fn-f10/camera-block.sh"),
              os.path.join(HERE, "camera-block.sh")):
        if os.path.exists(p):
            return os.path.realpath(p)
    return None


def read(path, default=None):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def load_settings():
    try:
        with open(SETTINGS) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(d):
    try:
        os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
        with open(SETTINGS + ".new", "w") as f:
            json.dump(d, f, indent=1)
        os.replace(SETTINGS + ".new", SETTINGS)
    except OSError as e:
        print("could not save", SETTINGS, e, file=sys.stderr)


def charge_limit():
    """Percent where charging stops, 100 = no limit, None = the driver has no limit."""
    v = read(LIMIT_FILE)
    return int(v) if v and v.isdigit() and 0 < int(v) <= 100 else None


def is_dark(widget):
    return widget.palette().color(QPalette.Window).lightness() < 128


# App appearance: "system" follows the desktop's Qt palette; "light" and "dark" give the
# whole app (window, menus, pop-ups) a palette of its own, for desktops such as Hyprland
# whose Qt palette is always light.
THEMES = [("system", "System"), ("light", "Light"), ("dark", "Dark")]


def theme_palette(dark, system):
    """A light or dark palette in the app's colours, with the desktop's accent."""
    c = colors(dark)
    p = QPalette(system)
    for group in (QPalette.Active, QPalette.Inactive, QPalette.Disabled):
        off = group == QPalette.Disabled
        text = QColor(c["off"] if off else c["text"])
        for role, col in ((QPalette.Window, c["page"]), (QPalette.Base, c["card"]),
                          (QPalette.AlternateBase, c["hover"]), (QPalette.Button, c["fill"]),
                          (QPalette.ToolTipBase, c["card"]), (QPalette.Light, c["hover"]),
                          (QPalette.Midlight, c["fill"]), (QPalette.Mid, c["off"]),
                          (QPalette.Dark, c["rail"]), (QPalette.Shadow, "#000000")):
            p.setColor(group, role, QColor(col))
        for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText,
                     QPalette.ToolTipText):
            p.setColor(group, role, text)
        p.setColor(group, QPalette.PlaceholderText, QColor(c["sub"]))
        p.setColor(group, QPalette.BrightText, QColor("#FFFFFF" if dark else "#000000"))
        p.setColor(group, QPalette.HighlightedText, QColor(c["on_accent"]))
    return p


# ---------------------------------------------------------------- display colours
# Windows has four colour modes for this screen, made of ICC profiles that let the
# desktop's colours fill a chosen range: the whole panel, P3, Adobe RGB or sRGB. KWin does
# the opposite job with a profile (it expects one that describes the panel), so each mode
# is written as the panel seen through that range. For a panel in WINDOWS_MODES the result
# is what Windows shows; for others it comes from the primaries in the screen's EDID.
PROFILES = {
    "auto": ("Auto", "Calmer for videos and photos, sRGB in photo editors, AMOLED for the rest.",
             None),
    "native": ("AMOLED", "The screen's full colour range. The most vivid.", None),
    "p3": ("P3", "Cinema colours. A little calmer than AMOLED.",
           ((0.680, 0.320), (0.265, 0.690), (0.150, 0.060))),
    "adobe": ("Adobe RGB", "For photos edited in Adobe RGB. Strong greens.",
              ((0.640, 0.330), (0.210, 0.710), (0.150, 0.060))),
    "srgb": ("sRGB", "True colours for the web and most apps. The most natural.",
             ((0.640, 0.330), (0.300, 0.600), (0.150, 0.060))),
}
# What Windows does to linear RGB on its way to the panel, from the matrices in Samsung's
# profiles for it. The key is the maker and product code in the EDID.
WINDOWS_MODES = {
    b"\x4c\x83\x88\x41": {       # SDC4188 (ATNA60CL07), the 16-inch Book4 Edge
        "p3": ((0.8814, 0.0949, 0.0237),
               (-0.0015, 0.9793, 0.0223),
               (-0.0, 0.0074, 0.9925)),
        "adobe": ((1.0209, -0.0418, 0.0211),
                  (0.0535, 0.9263, 0.0202),
                  (0.0298, 0.0362, 0.934)),
        "srgb": ((0.7327, 0.2484, 0.019),
                 (0.0404, 0.9393, 0.0202),
                 (0.0221, 0.0757, 0.9022)),
        # Auto's setting for video players and photo viewers, from Samsung's Color Engine
        "video": ((0.8684, 0.1083, 0.0234),
                  (-0.0015, 0.9771, 0.0244),
                  (0.0, 0.0080, 0.9921)),
    },
}
# Auto looks for these words in the window's app name (org.kde.gwenview, mpv, gimp-3.0).
# Samsung's lists hold Windows apps; these are the same kinds of app on Linux.
AUTO_APPS = {
    "video": {"vlc", "mpv", "haruna", "kodi", "celluloid", "totem", "showtime", "smplayer",
              "dragonplayer", "clapper", "jellyfin", "jellyfinmediaplayer", "plex", "stremio",
              "freetube", "netflix", "disney", "primevideo",
              "gwenview", "loupe", "eog", "gthumb", "qimgv", "imv", "nomacs", "koko",
              "shotwell", "feh", "geeqie", "qview", "xnview", "digikam"},
    "srgb": {"gimp", "krita", "darktable", "rawtherapee", "ansel", "inkscape", "photoshop",
             "photopea", "lightroom", "illustrator", "affinity"},
}
D65 = (0.3127, 0.3290)
D50 = (0.9642, 1.0, 0.8249)
BRADFORD = ((0.8951, 0.2664, -0.1614), (-0.7502, 1.7135, 0.0367), (0.0389, -0.0685, 1.0296))
ICC_DIR = os.path.join(os.environ.get("XDG_DATA_HOME") or
                       os.path.expanduser("~/.local/share"), "icc")


def mat_mul(a, b):
    return tuple(tuple(sum(a[i][k] * b[k][j] for k in range(3)) for j in range(len(b[0])))
                 for i in range(3))


def mat_inv(m):
    (a, b, c), (d, e, f), (g, h, i) = m
    n = a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g)
    return tuple(tuple(v / n for v in r) for r in (
        (e * i - f * h, c * h - b * i, b * f - c * e),
        (f * g - d * i, a * i - c * g, c * d - a * f),
        (d * h - e * g, b * g - a * h, a * e - b * d)))


def xyz(xy):
    return xy[0] / xy[1], 1.0, (1 - xy[0] - xy[1]) / xy[1]


def adapt(src, dst):
    """Bradford matrix that turns the white src into the white dst (both XYZ)."""
    s = mat_mul(BRADFORD, tuple((v,) for v in src))
    d = mat_mul(BRADFORD, tuple((v,) for v in dst))
    scale = tuple(tuple(d[i][0] / s[i][0] if i == j else 0.0 for j in range(3)) for i in range(3))
    return mat_mul(mat_inv(BRADFORD), mat_mul(scale, BRADFORD))


def rgb_to_xyz(primaries, white):
    """Matrix from linear RGB to XYZ, with the white adapted to D50."""
    cols = tuple(zip(*(xyz(p) for p in primaries)))
    gain = mat_mul(mat_inv(cols), tuple((v,) for v in xyz(white)))
    m = tuple(tuple(cols[i][j] * gain[j][0] for j in range(3)) for i in range(3))
    return mat_mul(adapt(xyz(white), D50), m)


def edid_colors(edid):
    """Red, green, blue and white (x, y) of a screen."""
    if len(edid) < 128 or edid[:8] != b"\x00" + b"\xff" * 6 + b"\x00":
        return None
    low = edid[25] << 8 | edid[26]
    v = [(edid[27 + i] << 2 | low >> (14 - 2 * i) & 3) / 1024 for i in range(8)]
    r, g, b, w = zip(v[::2], v[1::2])
    return ((r, g, b), w) if all(y > 0.01 for _, y in (r, g, b, w)) else None


def panel_matrix(mode, edid):
    """What a mode does to linear RGB on its way to the screen with this EDID."""
    if mode == "native":
        return (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)
    windows = WINDOWS_MODES.get(edid[8:12])
    if windows:
        return windows[mode]
    wanted = PROFILES["p3" if mode == "video" else mode][2]
    return mat_mul(mat_inv(rgb_to_xyz(*edid_colors(edid))), rgb_to_xyz(wanted, D65))


def icc_profile(mode, edid):
    """The ICC file (bytes) that gives a mode on the screen with this EDID."""
    m = mat_mul(rgb_to_xyz(PROFILES["srgb"][2], D65), mat_inv(panel_matrix(mode, edid)))

    def num(*values):
        return b"".join(struct.pack(">i", round(v * 65536)) for v in values)

    def text(s):
        s = s.encode("utf-16-be")
        return b"mluc" + struct.pack(">IIIHHII", 0, 1, 12, 0x656E, 0x5553, len(s), 28) + s

    gamma = b"para" + struct.pack(">IHH", 0, 0, 0) + num(2.2)
    tags = [(b"desc", text(f"Galaxy Book {mode}")),
            (b"cprt", text("No copyright")),
            (b"wtpt", b"XYZ \0\0\0\0" + num(*D50)),
            (b"chad", b"sf32\0\0\0\0" + num(*(v for r in adapt(xyz(D65), D50) for v in r)))]
    for j, c in enumerate(b"rgb"):
        tags.append((bytes([c]) + b"XYZ", b"XYZ \0\0\0\0" + num(*(m[i][j] for i in range(3)))))
        tags.append((bytes([c]) + b"TRC", gamma))
    table, data = struct.pack(">I", len(tags)), b""
    for name, body in tags:
        table += struct.pack(">4sII", name, 128 + 4 + 12 * len(tags) + len(data), len(body))
        data += body + b"\0" * (-len(body) % 4)
    head = (struct.pack(">I4sI4s4s4s", 132 + 12 * len(tags) + len(data), b"\0" * 4, 0x04300000,
                        b"mntr", b"RGB ", b"XYZ ")
            + struct.pack(">6H", 2026, 1, 1, 0, 0, 0) + b"acsp" + b"\0" * 28 + num(*D50))
    return head.ljust(128, b"\0") + table + data


def screen_shader(mode, edid, output_id):
    """The same mode as a Hyprland screen shader, for one output only."""
    m = panel_matrix(mode, edid)
    cells = ", ".join(f"{m[i][j]:.5f}" for j in range(3) for i in range(3))    # by column
    return f"""#version 300 es
// {mode} colours, made by Galaxy Book settings
precision highp float;
in vec2 v_texcoord;
layout(location = 0) out vec4 fragColor;
uniform sampler2D tex;
uniform int wl_output;
const mat3 MODE = mat3({cells});

void main() {{
    vec4 c = texture(tex, v_texcoord);
    if (wl_output == {output_id}) {{
        vec3 light = pow(clamp(c.rgb, 0.0, 1.0), vec3(2.2));
        c.rgb = pow(clamp(MODE * light, 0.0, 1.0), vec3(1.0 / 2.2));
    }}
    fragColor = c;
}}
"""


def auto_mode(app_name):
    """The mode Auto uses for a window's app name."""
    words = set(re.split(r"[^a-z0-9]+", app_name.lower()))
    return next((mode for mode, apps in AUTO_APPS.items() if words & apps), "native")


def run(args, timeout=2):
    """subprocess.run that gives up after `timeout` s (a hung PipeWire or D-Bus service must
    not freeze the app); a failed or timed-out program reads as an empty failed result."""
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return subprocess.CompletedProcess(args, 1, "", "")


def command(*args):
    """Output of a program, or None if it failed."""
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def screen_edid(name):
    for f in glob.glob(f"/sys/class/drm/card*-{name}/edid"):
        with open(f, "rb") as fh:
            edid = fh.read()
        if edid_colors(edid):
            return edid
    return None


def write_mode_file(folder, name, data):
    """Returns (path, error text)."""
    path = f"{folder}/{name}"
    try:
        os.makedirs(folder, exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)
    except OSError as e:
        return None, f"Could not save the colour mode: {e.strerror}."
    return path, ""


class NoScreen(QObject):
    """A desktop this app can't switch colours on. The others have the same methods."""

    activated = Signal(str)     # app name of the window that got the focus
    reset = Signal()            # the desktop forgot the mode
    NOTE = "Switching colours works on KDE Plasma 6.1 or newer (Wayland) and on Hyprland."
    REMEMBERS = False           # the desktop itself keeps the mode after a restart

    def state(self):
        """A mode, "custom" for something the user set up, None if it can't be switched."""
        return None

    def apply(self, mode):
        """Returns an error text or ""."""
        return self.NOTE

    def watch(self, on):
        """Start or stop reporting the active window."""


class KdeScreen(NoScreen):
    NOTE = "KDE remembers the choice."
    REMEMBERS = True
    SCRIPT = "book4e-settings-active-window"

    def look(self):
        """(output name, mode) of the built-in screen."""
        out = command("kscreen-doctor", "-o") or ""
        for part in re.split(r"(?m)^Output: ", re.sub(r"\x1b\[[0-9;]*m", "", out))[1:]:
            name = part.split()[1]
            if not name.startswith("eDP"):
                continue
            path = re.search(r"(?m)^\s*ICC profile: *(.*)$", part)
            source = re.search(r"(?m)^\s*Color profile source: *(\w+)", part)
            if not path or not source or path[1] == "incapable":
                return name, None
            if source[1] == "sRGB":     # KWin sends colours to the panel unchanged
                return name, "native"
            ours = re.fullmatch(re.escape(ICC_DIR) + r"/book4e-(\w+)\.icc", path[1])
            return name, ours[1] if source[1] == "ICC" and ours else "custom"
        return None, None

    def state(self):
        return self.look()[1]

    def apply(self, mode):
        name, now = self.look()
        if now is None:
            return NoScreen.NOTE
        args = [f"output.{name}.colorProfileSource.sRGB"]
        if mode != "native":
            edid = screen_edid(name)
            if not edid:
                return "The screen doesn't report its colours."
            path, err = write_mode_file(ICC_DIR, f"book4e-{mode}.icc", icc_profile(mode, edid))
            if err:
                return err
            args = [f"output.{name}.iccprofile.{path}", f"output.{name}.colorProfileSource.ICC"]
        return "The desktop didn't accept it." if command("kscreen-doctor", *args) is None else ""

    def watch(self, on):
        # only KWin knows the active window; a small script in it calls ActiveWindow (DBusApi)
        kwin = QDBusInterface("org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting",
                              QDBusConnection.sessionBus())
        kwin.call("unloadScript", self.SCRIPT)
        if on:
            code = f"""function report(w) {{
    if (w && w.normalWindow)
        callDBus("{APP_ID}", "{DBUS_PATH}", "{APP_ID}", "ActiveWindow", String(w.resourceClass));
}}
workspace.windowActivated.connect(report);
report(workspace.activeWindow);
"""
            path, err = write_mode_file(os.path.dirname(SETTINGS), "active-window.js",
                                        code.encode())
            if not err:
                kwin.call("loadScript", path, self.SCRIPT)
                kwin.call("start")


class HyprlandScreen(NoScreen):
    """Hyprland can load ICC profiles too, but its table for them is so coarse that dark
    greys turn nearly black (seen in 0.57). A screen shader does the exact sum instead."""

    NOTE = "This app sets the choice again when you log in."
    OPTION = "decoration:screen_shader"

    def __init__(self):
        super().__init__()
        self.sock = self.notifier = None
        self.buffer = b""

    def state(self):
        try:
            path = json.loads(command("hyprctl", "-j", "getoption", self.OPTION)).get("str", "")
        except (TypeError, ValueError, AttributeError):
            return None
        if path in ("", "[[EMPTY]]"):
            return "native"
        ours = re.fullmatch(re.escape(os.path.dirname(SETTINGS)) + r"/colours-(\w+)\.frag", path)
        return ours[1] if ours else "custom"

    def apply(self, mode):
        path = ""
        if self.state() == "custom":
            return "Hyprland already uses another screen shader (decoration:screen_shader)."
        if mode != "native":
            try:
                out = next(m for m in json.loads(command("hyprctl", "-j", "monitors"))
                           if m["name"].startswith("eDP"))
            except (StopIteration, TypeError, ValueError, KeyError):
                return "The built-in screen is off."
            edid = screen_edid(out["name"])
            if not edid:
                return "The screen doesn't report its colours."
            path, err = write_mode_file(os.path.dirname(SETTINGS), f"colours-{mode}.frag",
                                        screen_shader(mode, edid, out["id"]).encode())
            if err:
                return err
        quoted = path.replace("\\", "\\\\").replace('"', '\\"')
        # a Lua config takes eval, an older one takes keyword
        for args in (("eval", f'hl.config({{ decoration = {{ screen_shader = "{quoted}" }} }})'),
                     ("keyword", self.OPTION, path or "[[EMPTY]]")):
            if (command("hyprctl", *args) or "").strip() == "ok":
                return ""
        return "Hyprland didn't accept it."

    def watch(self, on):
        if self.sock:
            self.notifier.setEnabled(False)
            self.notifier.deleteLater()
            self.sock.close()
            self.sock = self.notifier = None
        if not on:
            return
        folder = os.environ.get("XDG_RUNTIME_DIR", "") + "/hypr/" + \
            os.environ.get("HYPRLAND_INSTANCE_SIGNATURE", "")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_NONBLOCK)
        self.buffer = b""
        self.notifier = QSocketNotifier(self.sock.fileno(), QSocketNotifier.Read, self)
        self.notifier.activated.connect(self.read_events)
        try:
            self.sock.connect(folder + "/.socket2.sock")
        except OSError as e:
            print("no window events from Hyprland:", e, file=sys.stderr)
            self.watch(False)
            return
        try:
            now = json.loads(command("hyprctl", "-j", "activewindow"))["class"]
        except (TypeError, ValueError, KeyError):
            return
        self.activated.emit(now)

    def read_events(self):
        try:
            data = self.sock.recv(65536)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            self.watch(False)
            return
        *lines, self.buffer = (self.buffer + data).split(b"\n")
        for line in lines:
            event, _, value = line.decode(errors="replace").partition(">>")
            if event == "activewindow" and value.partition(",")[0]:
                self.activated.emit(value.partition(",")[0])
            elif event == "configreloaded":
                self.reset.emit()


def find_screen():
    if os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") and shutil.which("hyprctl"):
        return HyprlandScreen()
    if "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "") and shutil.which("kscreen-doctor"):
        return KdeScreen()
    return NoScreen()


# ---------------------------------------------------------------- look
# Laid out like GalaxyBudsClient (Galaxy Buds Manager): icons on the left, the device with
# its readings on top, and grouped rows with an icon, a name and an arrow below. The
# accent is the desktop's own; green only ever means charge.
def colors(dark):
    c = {
        "rail": "#191C23", "page": "#22262F", "card": "#2D323D", "hover": "#373D4A",
        "fill": "#3A414F", "text": "#FFFFFF", "sub": "#AEB6C6", "off": "#6B7487",
        "body": "#4A5978", "edge": "#7183A8", "key": "#262F42", "lit": "#E8F0FF",
        "charge": "#3CBF92",
    } if dark else {
        "rail": "#E3E8F0", "page": "#F1F4F8", "card": "#FFFFFF", "hover": "#F5F7FB",
        "fill": "#E6EAF2", "text": "#151B28", "sub": "#566075", "off": "#A3ACBD",
        "body": "#6A7FA8", "edge": "#465A82", "key": "#35456A", "lit": "#FFFFFF",
        "charge": "#1F9E76",
    }
    accent = QGuiApplication.palette().color(QPalette.Accent)
    if contrast(accent, QColor(c["card"])) < 1.8:     # a theme without a usable accent
        accent = QColor("#3C6FE8")
    c["accent"] = accent.name()
    c["on_accent"] = "#000000" if luminance(accent) > 0.36 else "#FFFFFF"
    # as a line or icon on a card the accent has to stand out from it
    t = 0.0
    while contrast(mix(accent, c["text"], t), QColor(c["card"])) < 3 and t < 1:
        t += 0.1
    c["accent_line"] = mix(accent, c["text"], t).name()
    return c


def mix(a, b, t):
    a, b = QColor(a), QColor(b)
    return QColor.fromRgbF(*(min(max(x + (y - x) * t, 0.0), 1.0) for x, y in
                             zip(a.getRgbF()[:3], b.getRgbF()[:3])))


def luminance(c):
    r, g, b = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
               for v in QColor(c).getRgbF()[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    a, b = sorted((luminance(a), luminance(b)), reverse=True)
    return (a + 0.05) / (b + 0.05)


ICONS = {   # 24 x 24, drawn with a line of 1.6
    "theme": "M15 4 A8.5 8.5 0 1 0 20 15 A7 7 0 0 1 15 4 Z",
    "home": "M4 11 L12 4 L20 11 V19.5 H14.5 V14 H9.5 V19.5 H4 Z",
    "display": "M3 5 H21 V16 H3 Z M12 16 V19.5 M8 19.5 H16",
    "auto": "M12 3.5 L14 10 L20.5 12 L14 14 L12 20.5 L10 14 L3.5 12 L10 10 Z",
    "full": "M12 4 L20.5 19 H3.5 Z",
    "film": "M4 5 H20 V19 H4 Z M8 5 V19 M16 5 V19 M4 9.7 H8 M4 14.3 H8 M16 9.7 H20 M16 14.3 H20",
    "photo": "M4 5 H20 V19 H4 Z M4 16 L9 11 L13 15 L15.5 12.5 L20 17 M15.5 9 h.01",
    "globe": "M12 3.5 A8.5 8.5 0 1 1 12 20.5 A8.5 8.5 0 1 1 12 3.5 M3.5 12 H20.5 "
             "M12 3.5 C7.5 8 7.5 16 12 20.5 C16.5 16 16.5 8 12 3.5",
    "battery": "M3 8.5 H18.5 V15.5 H3 Z M21 10.8 V13.2 M6 11 V13 M9 11 V13 M12 11 V13",
    "performance": "M4.6 17.5 A9 9 0 1 1 19.4 17.5 M12 13.5 L16 8.5 M12 13.5 h.01",
    "keyboard": "M3 7 H21 V17.5 H3 Z M6.5 10.5 h.01 M10 10.5 h.01 M14 10.5 h.01 "
                "M17.5 10.5 h.01 M8 14 H16",
    "privacy": "M3 7.5 H15 V16.5 H3 Z M15 11 L21 8 V16 L15 13",
    "system": "M7 7 H17 V17 H7 Z M10 10 H14 V14 H10 Z M9.5 7 V4 M14.5 7 V4 M9.5 20 V17 "
              "M14.5 20 V17 M7 9.5 H4 M7 14.5 H4 M20 9.5 H17 M20 14.5 H17",
    "shield": "M12 3.5 L19 6 V11.5 C19 16 16 19 12 20.5 C8 19 5 16 5 11.5 V6 Z "
              "M9 12 L11.3 14.3 L15.3 9.8",
    "stop": "M4 4.5 V19.5 M20 4.5 V19.5 M7 12 H16.5 M13 8.5 L16.5 12 L13 15.5",
    "bolt": "M13 3.5 L6 13.5 H11.5 L10.5 20.5 L18 10 H12.2 Z",
    "cycles": "M19 12 A7 7 0 1 1 16.5 6.6 M16.8 3.5 V7 H13.3",
    "voltage": "M3 12 C6 4 9 4 12 12 C15 20 18 20 21 12",
    "silent": "M19 14.5 A8 8 0 1 1 9.5 5 A6.5 6.5 0 0 0 19 14.5 Z",
    "balanced": "M12 4 V20 M7 20 H17 M5 7 H19 M5 7 L2.5 13 H7.5 Z M19 7 L16.5 13 H21.5 Z",
    "fan": "M12 12 C9 9 9.5 4 13 4 C15.5 4 15 9 12 12 M12 12 C16.1 10.9 20.2 13.8 18.5 16.8 "
           "C17.2 19 13.1 16 12 12 M12 12 C10.9 16.1 6.3 18.2 4.5 15.2 C3.3 13 7.9 10.9 12 12",
    "light": "M12 8 A4 4 0 1 1 12 16 A4 4 0 1 1 12 8 M12 3 V5 M12 19 V21 M3 12 H5 M19 12 H21 "
             "M5.6 5.6 L7 7 M17 17 L18.4 18.4 M5.6 18.4 L7 17 M17 7 L18.4 5.6",
    "mic": "M9 11 V6.5 A3 3 0 0 1 15 6.5 V11 A3 3 0 0 1 9 11 M6 11.5 A6 6 0 0 0 18 11.5 "
           "M12 17.5 V20.5",
    "laptop": "M5 6 H19 V15.5 H5 Z M2.5 18.5 H21.5",
    "arrow": "M9.5 6 L15.5 12 L9.5 18",
    "check": "M5 12.5 L10 17.5 L19.5 7",
}


def draw_icon(p, name, rect, color, fill=False):
    color = QColor(color).name()
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24"><path '
           f'd="{ICONS[name]}" fill="{color if fill else "none"}" stroke="{color}" '
           f'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>')
    QSvgRenderer(svg.encode()).render(p, rect)


class Switch(QAbstractButton):
    """On/off switch; the knob slides when the state changes."""

    def __init__(self, name, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.TabFocus)
        self.setAccessibleName(name)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(50, 30)
        self._pos = 0.0
        self._anim = QPropertyAnimation(self, b"knob", self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.InOutCubic)
        self.toggled.connect(self._animate)

    def _animate(self, on):
        self._anim.stop()
        self._anim.setEndValue(1.0 if on else 0.0)
        self._anim.start()

    def setCheckedNoAnim(self, on):
        if on == self.isChecked() and self._anim.state() == QPropertyAnimation.Running:
            return      # let the slide finish
        self.blockSignals(True)
        self.setChecked(on)
        self.blockSignals(False)
        self._pos = 1.0 if on else 0.0
        self.update()

    def getKnob(self):
        return self._pos

    def setKnob(self, v):
        self._pos = v
        self.update()

    knob = Property(float, getKnob, setKnob)

    def paintEvent(self, _):
        c = colors(is_dark(self))
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setOpacity(1.0 if self.isEnabled() else 0.4)
        if self.hasFocus():
            p.setPen(QPen(QColor(c["accent_line"]), 2))
            p.drawRoundedRect(QRectF(1, 1, 48, 28), 14, 14)
        p.setPen(QPen(mix(c["off"], c["accent"], self._pos), 1.5))
        p.setBrush(mix(c["card"], c["accent"], self._pos))
        p.drawRoundedRect(QRectF(4.5, 4.5, 41, 21), 10.5, 10.5)
        p.setPen(Qt.NoPen)
        p.setBrush(mix(c["sub"], c["on_accent"], self._pos))
        p.drawEllipse(QRectF(9 + self._pos * 20, 9, 12, 12))


class Laptop(QWidget):
    """The whole laptop, open and laid flat, with the base see-through. Every part shows
    its real state, and clicking a part opens its settings."""

    picked = Signal(str)
    hinted = Signal(str)
    HINTS = {"display": "Display colours", "privacy": "Camera and microphone",
             "performance": "Performance and fans", "keyboard": "Keyboard light",
             "battery": "Battery"}

    def __init__(self):
        super().__init__()
        self.setFixedSize(284, 360)
        self.setMouseTracking(True)
        self.setAccessibleName("Laptop overview")
        self.hovered = None
        self.charge, self.limit, self.charging = None, None, False
        self.kbd, self.fan = 0, 0
        self.cam_blocked = self.cam_on = False
        self.profile = ""
        w = self.width() - 4
        self.areas = {      # the camera sits inside the lid, so it comes first
            "privacy": QRectF(self.width() / 2 - 46, 3, 92, 19),
            "display": QRectF(2, 2, w, 186),
            "performance": QRectF(2, 194, w, 40),
            "keyboard": QRectF(2, 234, w, 68),
            "battery": QRectF(2, 302, w, 56),
        }

    def put(self, **state):
        if any(getattr(self, k) != v for k, v in state.items()):
            for k, v in state.items():
                setattr(self, k, v)
            self.update()

    def part_at(self, pos):
        return next((n for n, r in self.areas.items() if r.contains(pos)), None)

    def hover(self, part):
        if part != self.hovered:
            self.put(hovered=part)
            self.setCursor(Qt.PointingHandCursor if part else Qt.ArrowCursor)
            self.hinted.emit(self.HINTS.get(part, ""))

    def mousePressEvent(self, e):
        part = self.part_at(e.position())
        if part and e.button() == Qt.LeftButton:
            self.picked.emit(part)

    def mouseMoveEvent(self, e):
        self.hover(self.part_at(e.position()))

    def leaveEvent(self, _):
        self.hover(None)

    def paintEvent(self, _):
        c = {k: QColor(v) for k, v in colors(is_dark(self)).items()}
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        self.paint_lid(p, c)
        self.paint_base(p, c)
        if self.hovered:        # what a click opens
            p.setPen(QPen(c["accent_line"], 2.5))
            p.setBrush(Qt.NoBrush)
            r = self.areas[self.hovered]
            if self.hovered == "privacy":
                p.setPen(QPen(QColor("white"), 2))
                p.drawRoundedRect(r.adjusted(1, 1, -1, -2), 8, 8)
            elif self.hovered == "display":
                p.drawRoundedRect(r.adjusted(1, 1, -1, -1), 10, 10)
            else:
                p.setPen(QPen(QColor("white"), 2))
                p.drawRoundedRect(r.adjusted(5, 2, -5, -3), 7, 7)

    def paint_lid(self, p, c):
        lid = self.areas["display"]
        p.setPen(QPen(c["edge"], 1))
        p.setBrush(QColor("#0B0D12"))
        p.drawRoundedRect(lid, 10, 10)

        # strong colours, so a change of profile shows in the picture itself
        screen = QRectF(lid.x() + 7, lid.y() + 19, lid.width() - 14, lid.height() - 27)
        clip = QPainterPath()
        clip.addRoundedRect(screen, 4, 4)
        p.save()
        p.setClipPath(clip)
        sky = QLinearGradient(screen.topLeft(), screen.bottomRight())
        for at, col in ((0, "#0024D8"), (0.45, "#7A00E0"), (0.75, "#FF0060"), (1, "#FF8A00")):
            sky.setColorAt(at, QColor(col))
        p.fillRect(screen, sky)
        p.setPen(Qt.NoPen)
        for dx, dy, rx, ry, col in ((0.18, 1.12, 0.48, 0.55, "#00C853"),
                                    (0.62, 1.22, 0.50, 0.55, "#00B8D4")):
            p.setBrush(QColor(col))
            p.drawEllipse(QPointF(screen.x() + dx * screen.width(),
                                  screen.y() + dy * screen.height()),
                          rx * screen.width(), ry * screen.height())
        p.restore()
        if self.profile:
            f = self.font()
            f.setPixelSize(20)
            f.setBold(True)
            p.setFont(f)
            p.setPen(QColor("white"))
            p.drawText(screen.adjusted(0, 0, 0, -50), Qt.AlignCenter, self.profile)

        # camera
        cam = self.areas["privacy"].center()
        p.setPen(QPen(QColor("#5A6478"), 1))
        p.setBrush(QColor("#1D2430"))
        p.drawEllipse(cam, 3.5, 3.5)
        p.setPen(Qt.NoPen)
        if self.cam_on:
            p.setBrush(QColor("#4FA3FF"))
            p.drawEllipse(cam + QPointF(11, 0), 2.5, 2.5)
        if self.cam_blocked:
            p.setPen(QPen(QColor("white"), 2, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(cam + QPointF(-6, 5), cam + QPointF(6, -5))

    def paint_base(self, p, c):
        x, w = 2, self.width() - 4
        # hinge and base
        p.setPen(Qt.NoPen)
        p.setBrush(c["edge"])
        p.drawRect(QRectF(x + 26, 187, w - 52, 8))
        p.setPen(QPen(c["edge"], 1))
        p.setBrush(c["body"])
        p.drawRoundedRect(QRectF(x, 194, w, 164), 10, 10)

        # two fans by the hinge, brighter the faster they turn
        speed = min((self.fan or 0) / 4700, 1.0)
        for cx in (x + 42, x + w - 42):
            m = QPointF(cx, 215)
            p.setPen(Qt.NoPen)
            p.setBrush(c["key"])
            p.drawEllipse(m, 14, 14)
            p.setPen(QPen(mix(c["edge"], c["lit"], speed), 2, Qt.SolidLine, Qt.RoundCap))
            for i in range(7):
                a = i * 2 * math.pi / 7
                p.drawLine(m + QPointF(math.cos(a) * 4.5, math.sin(a) * 4.5),
                           m + QPointF(math.cos(a + 0.55) * 10.5, math.sin(a + 0.55) * 10.5))
        p.setPen(QPen(c["edge"], 1.5, Qt.SolidLine, Qt.RoundCap))
        for i in range(5):      # vent
            p.drawLine(QPointF(x + 78, 207 + i * 4), QPointF(x + w - 78, 207 + i * 4))

        # keys, lit to the real level
        glow = self.kbd / 3
        p.setPen(QPen(mix(c["key"], c["lit"], glow * 0.85), 1.1))
        p.setBrush(mix(c["key"], c["lit"], glow * 0.45))
        rows = ([1] * 14, [1.4] + [1] * 11 + [1.6], [1.7] + [1] * 10 + [2.3],
                [2.2] + [1] * 9 + [2.8], [1.2, 1, 1, 5.4, 1, 1.2, 1.2, 2])
        unit = (w - 32) / 14
        for r, keys in enumerate(rows):
            kx = x + 16
            for k in keys:
                p.drawRoundedRect(QRectF(kx + 1, 238 + r * 12, unit * k - 2, 9.5), 2, 2)
                kx += unit * k

        # battery under the palm rest, with the mark where charging stops
        b = QRectF(x + 16, 308, w - 32, 40)
        p.setPen(Qt.NoPen)
        p.setBrush(c["key"])
        p.drawRoundedRect(b, 7, 7)
        if self.charge is not None:
            inner = b.adjusted(3, 3, -3, -3)
            clip = QPainterPath()
            clip.addRoundedRect(inner, 4.5, 4.5)
            p.save()
            p.setClipPath(clip)
            p.fillRect(QRectF(inner.x(), inner.y(), inner.width() * self.charge / 100,
                              inner.height()), c["charge"])
            p.restore()
            if self.limit and self.limit < 100:
                lx = inner.x() + inner.width() * self.limit / 100
                p.setPen(QPen(QColor("white"), 2))
                p.drawLine(QPointF(lx, b.y() - 2), QPointF(lx, b.bottom() + 2))
        # touchpad on top of it
        p.setPen(QPen(QColor(255, 255, 255, 150), 1.2))
        p.setBrush(QColor(255, 255, 255, 28))
        p.drawRoundedRect(QRectF(b.center().x() - 42, b.y() - 1, 84, b.height() + 5), 5, 5)
        if self.charging:
            draw_icon(p, "bolt", QRectF(b.center().x() - 12, b.center().y() - 11, 24, 24),
                      "white", fill=True)


class Swatches(QWidget):
    """Strong colours and a portrait tone; the screen shows them through the chosen
    profile, so they change when it does."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(72)
        self.setAccessibleName("Colour sample")

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        shape = QPainterPath()
        shape.addRoundedRect(QRectF(self.rect()), 6, 6)
        p.setClipPath(shape)
        sample = ("#FF0000", "#FF8A00", "#FFD600", "#00C853", "#00B8D4", "#0040FF",
                  "#E0007A", "#E3A88A", "#8A5A44", "#9A9A9A")
        w = self.width() / len(sample)
        for i, col in enumerate(sample):
            p.fillRect(QRectF(i * w, 0, w + 1, self.height()), QColor(col))


class ChargeBar(QWidget):
    """Charge from 0 to 100% with the part that stays empty hatched."""

    def __init__(self):
        super().__init__()
        self.setFixedHeight(50)
        self.charge, self.limit = None, None

    def put(self, charge, limit):
        if (charge, limit) != (self.charge, self.limit):
            self.charge, self.limit = charge, limit
            self.setAccessibleName(f"Charge {charge}%, charging stops at {limit or 100}%")
            self.update()

    def paintEvent(self, _):
        c = {k: QColor(v) for k, v in colors(is_dark(self)).items()}
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        h = 22
        bar = QRectF(0, 4, self.width(), h)
        shape = QPainterPath()
        shape.addRoundedRect(bar, 6, 6)
        p.fillPath(shape, c["fill"])
        p.save()
        p.setClipPath(shape)
        limited = self.limit is not None and self.limit < 100
        lx = bar.width() * (self.limit or 100) / 100
        if limited:
            p.fillRect(QRectF(lx, 4, bar.width() - lx, h), QBrush(c["off"], Qt.BDiagPattern))
        p.fillRect(QRectF(0, 4, bar.width() * (self.charge or 0) / 100, h), c["charge"])
        p.restore()
        if limited:
            p.setPen(QPen(c["text"], 2, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(QPointF(lx, 1), QPointF(lx, 29))
            f = self.font()
            f.setPixelSize(13)
            p.setFont(f)
            text = f"Stops at {self.limit}%"
            tw = p.fontMetrics().horizontalAdvance(text)
            p.setPen(c["sub"])
            p.drawText(QPointF(min(max(lx - tw / 2, 0), self.width() - tw), 45), text)


def label(text="", name="rowSub", wrap=True):
    w = QLabel(text)
    w.setObjectName(name)
    w.setWordWrap(wrap)
    return w


class Row(QAbstractButton):
    """A line in a group: icon, name, explanation, and a value or control on the right.
    With opens=True it is a button with an arrow, with pick=True one of several choices."""

    def __init__(self, icon, title, control=None, opens=False, pick=False):
        super().__init__()
        self.icon, self.opens, self.pick = icon, opens, pick
        self.first = self.last = False
        self.name = title
        self.live = opens or pick
        self.setCheckable(pick)
        self.setAutoExclusive(pick)
        self.setAccessibleName(title)
        self.setFocusPolicy(Qt.TabFocus if self.live else Qt.NoFocus)
        if self.live:
            self.setCursor(Qt.PointingHandCursor)
        self.wide_control = control if isinstance(control, Choices) else None
        h = QBoxLayout(QBoxLayout.LeftToRight, self)
        h.setContentsMargins(58 if icon else 18, 9, 48 if self.live else 16, 9)
        h.setSpacing(16)
        v = QVBoxLayout()
        v.setSpacing(1)
        self.title = label(title, "rowTitle", False)
        self.sub = label()
        self.sub.setMinimumWidth(90)    # wrap further rather than widen the page
        self.sub.hide()
        v.addStretch(1)
        v.addWidget(self.title)
        v.addWidget(self.sub)
        v.addStretch(1)
        h.addLayout(v, 1)
        self.value = label("", "rowValue", False)
        h.addWidget(self.value)
        self.value.hide()
        if control is not None:
            h.addWidget(control, 0, Qt.AlignVCenter)
        for w in (self.title, self.sub, self.value):
            w.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setMinimumHeight(54)

    def sizeHint(self):
        return self.layout().sizeHint()

    def set_narrow(self, narrow):
        """Put a row of choices under the name when there is no room beside it."""
        if self.wide_control:
            self.layout().setDirection(QBoxLayout.TopToBottom if narrow
                                       else QBoxLayout.LeftToRight)
            self.layout().setSpacing(8 if narrow else 16)

    def describe(self, text):
        self.sub.setText(text)
        self.sub.setVisible(bool(text))
        return self

    def put(self, text):
        self.value.setText(text)
        self.value.setVisible(bool(text))
        self.setAccessibleName(f"{self.name}: {text}")

    def enterEvent(self, e):
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _):
        c = colors(is_dark(self))
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect())
        # rounded only at the ends of the group
        path = QPainterPath()
        path.setFillRule(Qt.WindingFill)
        path.addRoundedRect(r, 8, 8)
        if not self.first:
            path.addRect(QRectF(0, 0, r.width(), 8))
        if not self.last:
            path.addRect(QRectF(0, r.height() - 8, r.width(), 8))
        hot = self.live and self.isEnabled() and self.underMouse()
        p.fillPath(path.simplified(), QColor(c["hover" if hot else "card"]))
        p.setOpacity(1.0 if self.isEnabled() else 0.5)
        mid = r.height() / 2
        chosen = self.pick and self.isChecked()
        if self.icon:
            draw_icon(p, self.icon, QRectF(17, mid - 12, 24, 24),
                      c["accent_line" if chosen else "text"])
        if self.opens or chosen:
            draw_icon(p, "check" if chosen else "arrow", QRectF(r.width() - 38, mid - 11, 22, 22),
                      c["accent_line" if chosen else "sub"])
        if self.hasFocus():
            p.setPen(QPen(QColor(c["accent_line"]), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(r.adjusted(2, 2, -2, -2), 7, 7)


class Group(QWidget):
    """Rows that belong together, joined into one card."""

    def __init__(self, *rows):
        super().__init__()
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(1)
        self.rows = rows
        for r in rows:
            v.addWidget(r)
        self.arrange()

    def arrange(self):
        """Round the first and last row that is shown."""
        shown = [r for r in self.rows if not r.isHidden()]
        for r in self.rows:
            r.first, r.last = r is shown[0], r is shown[-1]
            r.update()


class Choices(QWidget):
    """One choice out of a few, side by side."""

    chosen = Signal(object)

    def __init__(self, options):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        self.group = QButtonGroup(self)
        self.buttons = {}
        for value, text in options:
            b = QPushButton(text)
            b.setObjectName("choice")
            b.setCheckable(True)
            b.setFocusPolicy(Qt.TabFocus)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, v=value: self.chosen.emit(v))
            self.group.addButton(b)
            self.buttons[value] = b
            h.addWidget(b)

    def show_value(self, value):
        self.group.setExclusive(False)
        for v, b in self.buttons.items():
            b.setChecked(v == value)
        self.group.setExclusive(True)


class RailButton(QAbstractButton):
    """An icon in the bar on the left."""

    def __init__(self, icon, text):
        super().__init__()
        self.icon = icon
        self.setCheckable(True)
        self.setAutoExclusive(True)
        self.setFocusPolicy(Qt.TabFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(text)
        self.setToolTip(text)
        self.setFixedSize(64, 54)

    def enterEvent(self, e):
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self.update()
        super().leaveEvent(e)

    def paintEvent(self, _):
        c = colors(is_dark(self))
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        on = self.isChecked()
        if on or self.underMouse():
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c["card"]))
            p.setOpacity(1.0 if on else 0.6)
            p.drawRoundedRect(QRectF(self.rect()), 8, 8)
            p.setOpacity(1.0)
        if on:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c["accent_line"]))
            p.drawRoundedRect(QRectF(0, 17, 3, 20), 1.5, 1.5)
        draw_icon(p, self.icon, QRectF(19, 14, 26, 26),
                  c["accent_line"] if on else c["text"] if self.underMouse() else c["sub"],
                  fill=on and self.icon == "home")
        if self.hasFocus():
            p.setPen(QPen(QColor(c["accent_line"]), 2))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 7, 7)


# ---------------------------------------------------------------- pop-up
class Popup(QWidget):
    """Samsung-style pop-up: a dark rounded pill with an icon and a line of text."""

    def __init__(self):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint |
                         Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setWindowTitle("Galaxy Book pop-up")
        h = QHBoxLayout(self)
        h.setContentsMargins(28, 18, 34, 18)
        h.setSpacing(16)
        self.icon = QLabel()
        self.icon.setFixedSize(36, 36)
        self.text = QLabel()
        f = QFont()
        f.setPointSizeF(f.pointSizeF() * 1.25)
        f.setWeight(QFont.DemiBold)
        self.text.setFont(f)
        self.text.setStyleSheet("color: white;")
        h.addWidget(self.icon)
        h.addWidget(self.text)
        self.hide_timer = QTimer(self, singleShot=True, timeout=self.fade_out)
        self.fade = QPropertyAnimation(self, b"windowOpacity", self)
        self.fade.setDuration(250)
        self.fade.finished.connect(self._faded)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        path.addRoundedRect(r, r.height() / 2, r.height() / 2)
        if is_dark(self):       # lighter than the dark window behind it, with an edge
            p.fillPath(path, QColor(62, 62, 66, 245))
            p.setPen(QColor(255, 255, 255, 50))
            p.drawPath(path)
        else:
            p.fillPath(path, QColor(28, 28, 30, 235))

    def show_message(self, icon_name, text):
        icon = QIcon.fromTheme(icon_name)
        if icon.isNull():
            icon = QIcon.fromTheme("dialog-information")
        self.icon.setPixmap(icon.pixmap(36, 36))
        self.text.setText(text)
        self.adjustSize()
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.move(screen.center().x() - self.width() // 2,
                  screen.bottom() - self.height() - int(screen.height() * 0.12))
        self.fade.stop()
        self.setWindowOpacity(1.0)
        self.show()
        self.raise_()
        self.hide_timer.start(1800)

    def fade_out(self):
        self.fade.setStartValue(1.0)
        self.fade.setEndValue(0.0)
        self.fade.start()

    def _faded(self):
        if self.windowOpacity() == 0.0:
            self.hide()


# ---------------------------------------------------------------- D-Bus
@ClassInfo({"D-Bus Interface": APP_ID})
class DBusApi(QObject):
    def __init__(self, app):
        super().__init__()
        self.app = app

    @Slot(str, str)
    def Popup(self, icon, text):
        self.app.popup.show_message(icon, text)
        QTimer.singleShot(1500, self.app.window.refresh)

    @Slot(str)
    def ActiveWindow(self, app_name):       # from the script in KWin, see KdeScreen
        self.app.window.screen.activated.emit(app_name)

    @Slot()
    def Activate(self):
        self.app.window.show_window()


# ---------------------------------------------------------------- window
class Window(QWidget):
    PARTS = [("home", "Home"), ("display", "Display"), ("battery", "Battery"), ("performance", "Performance"),
             ("keyboard", "Keyboard light"), ("privacy", "Camera and microphone"),
             ("system", "Drivers")]
    HINT = "Click a part to change it"

    def __init__(self, app):
        super().__init__()
        self.app = app
        self.setWindowTitle("Galaxy Book settings")
        self.setWindowIcon(QIcon.fromTheme("computer-laptop"))
        self.setFocusPolicy(Qt.ClickFocus)
        self.setMinimumSize(480, 420)
        self.resize(760, 870)
        self.cam_script = find_camera_block()
        self.cam_busy = False
        self.mode_last = None
        self.settings = load_settings()
        self.screen = find_screen()
        self.screen.activated.connect(self.window_activated)
        self.screen.reset.connect(self.restore_screen)
        self.auto_wanted = "native"
        # switching through several windows quickly changes the colours once
        self.auto_timer = QTimer(self, singleShot=True, interval=300, timeout=self.apply_auto)
        self.limit_last = None      # None until the driver's limit was seen once
        self.limit_error = ""

        rail = QWidget()
        rail.setObjectName("rail")
        v = QVBoxLayout(rail)
        v.setContentsMargins(4, 14, 4, 10)
        v.setSpacing(4)
        self.rail = {}
        self.nav = {}               # the home page's rows, by part
        self.pages = QStackedWidget()
        self.page_no = {}
        for key, text in self.PARTS:
            b = RailButton(key, text)
            b.clicked.connect(lambda _=False, k=key: self.open_part(k))
            self.rail[key] = b
            if key == "system":
                v.addStretch(1)     # at the bottom, away from the everyday parts
            v.addWidget(b)
            self.page_no[key] = self.pages.addWidget(getattr(self, "page_" + key)())

        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        h.addWidget(rail)
        h.addWidget(self.pages, 1)

        self.apply_style()
        self.open_part("home")
        self.timer = QTimer(self, interval=5000, timeout=self.refresh)
        self.kbd_level = None   # last known keyboard light level
        self.ec_irqs = None     # first fast_refresh reads the level once
        self.cam_timer = QTimer(self, interval=1000, timeout=self.fast_refresh)

    # ---- pages
    def page(self, title, *parts):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        body = QWidget()
        body.setObjectName("page")
        scroll.setWidget(body)
        v = QVBoxLayout(body)
        v.setContentsMargins(22, 24, 22, 22)
        v.setSpacing(10)
        v.addWidget(label(title, "pageTitle"))
        v.addSpacing(6)
        for part in parts:
            v.addWidget(part)
        v.addStretch(1)
        return scroll

    def page_home(self):
        # the laptop in the middle, its readings on both sides
        card = QFrame()
        card.setObjectName("card")
        h = QHBoxLayout(card)
        h.setContentsMargins(16, 20, 16, 14)
        h.setSpacing(22)
        self.facts = {}
        self.sides = []
        for side, align in ((("charge", "state", "power", "voltage"), Qt.AlignRight),
                            (("mode", "fan", "light", "colours", "camera"), Qt.AlignLeft)):
            box = QWidget()
            v = QVBoxLayout(box)
            v.setContentsMargins(0, 0, 0, 0)
            v.setSpacing(5)
            v.addStretch(1)
            for i, key in enumerate(side):
                self.facts[key] = label("", "fact" if i else "factBig", False)
                self.facts[key].setAlignment(align)
                v.addWidget(self.facts[key])
            v.addStretch(1)
            self.sides.append(box)
        self.laptop = Laptop()
        self.laptop.picked.connect(self.open_part)
        hint = label(self.HINT, "rowSub", False)
        hint.setAlignment(Qt.AlignCenter)
        self.laptop.hinted.connect(lambda text: hint.setText(text or self.HINT))
        middle = QVBoxLayout()
        middle.setSpacing(8)
        middle.addWidget(self.laptop, 0, Qt.AlignCenter)
        middle.addWidget(hint)
        h.addWidget(self.sides[0], 1)
        h.addLayout(middle)
        h.addWidget(self.sides[1], 1)

        for key, text in self.PARTS[1:]:
            self.nav[key] = Row(key, text, opens=True)
            self.nav[key].clicked.connect(lambda _=False, k=key: self.open_part(k))
        self.theme_choices = Choices(THEMES)
        self.theme_choices.show_value(self.app.theme)
        self.theme_choices.chosen.connect(self.set_theme)
        theme_row = Row("theme", "Appearance", self.theme_choices)
        model = read("/sys/firmware/devicetree/base/model", "").rstrip("\x00")
        return self.page(model.removeprefix("Samsung ") or "Galaxy Book", card,
                         Group(*self.nav.values()), Group(theme_row))

    def set_theme(self, theme):
        self.app.set_theme(theme)
        self.theme_choices.show_value(self.app.theme)
        self.settings["appearance"] = self.app.theme
        save_settings(self.settings)
        self.apply_style()

    def page_display(self):
        card = QFrame()
        card.setObjectName("card")
        v = QVBoxLayout(card)
        v.setContentsMargins(16, 16, 16, 12)
        v.setSpacing(8)
        v.addWidget(Swatches())
        v.addWidget(label("These colours change with the profile."))
        icons = {"auto": "auto", "native": "full", "p3": "film", "adobe": "photo", "srgb": "globe"}
        self.screen_btns = {}
        for key, (name, text, _) in PROFILES.items():
            r = Row(icons[key], name, pick=True).describe(text)
            r.clicked.connect(lambda _=False, k=key: self.set_screen(k))
            self.screen_btns[key] = r
        self.screen_sub = label()
        return self.page("Display", card, Group(*self.screen_btns.values()), self.screen_sub)

    def page_battery(self):
        card = QFrame()
        card.setObjectName("card")
        v = QVBoxLayout(card)
        v.setContentsMargins(18, 14, 18, 12)
        v.setSpacing(6)
        h = QHBoxLayout()
        h.setSpacing(14)
        self.bat_pct = label("", "big", False)
        self.bat_state = label("", "state")
        h.addWidget(self.bat_pct)
        h.addWidget(self.bat_state, 1, Qt.AlignVCenter)
        self.bar = ChargeBar()
        v.addLayout(h)
        v.addWidget(self.bar)

        self.limit_switch = Switch("Protect battery")
        self.limit_switch.toggled.connect(
            lambda on: self.set_limit(self.settings.get("last_limit", 80) if on else 100))
        self.limit_row = Row("shield", "Protect battery", self.limit_switch)
        self.limit_choices = Choices([(n, f"{n}%") for n in (60, 70, 80, 90)])
        self.limit_choices.chosen.connect(self.set_limit)
        self.limit_box = Row("stop", "Stop charging at", self.limit_choices)
        self.limit_group = Group(self.limit_row, self.limit_box)

        self.bat_rows = {
            "Power": Row("bolt", "Power"),
            "Capacity": Row("battery", "Capacity").describe(
                "The laptop always reports the same full capacity, so wear can't be shown."),
            "Charge cycles": Row("cycles", "Charge cycles"),
            "Voltage": Row("voltage", "Voltage"),
        }
        return self.page("Battery", card, self.limit_group, Group(*self.bat_rows.values()))

    def page_performance(self):
        icons = {"quiet": "silent", "balanced": "balanced", "performance": "bolt"}
        self.mode_btns = {}
        for key, (name, text, _) in MODES.items():
            r = Row(icons[key], name, pick=True).describe(text)
            r.clicked.connect(lambda _=False, k=key: self.set_mode(k))
            self.mode_btns[key] = r
        self.fan_row = Row("fan", "Fans")
        self.mode_sub = label()
        return self.page("Performance", Group(*self.mode_btns.values()), self.mode_sub,
                         Group(self.fan_row))

    def page_keyboard(self):
        self.kbd_max = 3
        self.kbd_choices = Choices([(0, "Off"), (1, "Low"), (2, "Medium"), (3, "High")])
        self.kbd_choices.chosen.connect(self.set_kbd)
        self.kbd_row = Row("light", "Brightness", self.kbd_choices)
        return self.page("Keyboard light", Group(self.kbd_row))

    def page_privacy(self):
        self.cam_switch = Switch("Block camera")
        self.cam_switch.toggled.connect(self.set_camera_block)
        self.cam_row = Row("privacy", "Block camera", self.cam_switch)
        self.mic_switch = Switch("Mute microphone")
        self.mic_switch.toggled.connect(self.set_mic_mute)
        self.mic_row = Row("mic", "Mute microphone", self.mic_switch)
        return self.page("Camera and microphone", Group(self.cam_row, self.mic_row),
                         label("Fn+F10 does both at once."))

    def page_system(self):
        self.drv = {
            "ec": Row("system", "Samsung controller driver"),
            "limit": Row("shield", "Battery charge limit"),
            "svc": Row("keyboard", "Fn+F1 and Fn+F10 key service"),
            "led": Row("privacy", "Camera light"),
        }
        model = read("/sys/firmware/devicetree/base/model", "").rstrip("\x00")
        return self.page("Drivers", Group(*self.drv.values()),
                         Group(Row("laptop", model or "Unknown model").describe(
                             "Kernel " + os.uname().release)))

    def open_part(self, key):
        self.rail[key].setChecked(True)
        self.pages.setCurrentIndex(self.page_no[key])

    # ---- style
    def resizeEvent(self, e):
        """A narrow window (tiling) keeps the laptop; the rows below have its readings."""
        for side in self.sides:
            side.setVisible(self.width() >= 680)
        for r in self.findChildren(Row):
            r.set_narrow(self.width() < 600)
        super().resizeEvent(e)

    def changeEvent(self, e):
        # the desktop switched between light and dark, or its accent colour changed
        if e.type() == QEvent.PaletteChange and hasattr(self, "styled") \
                and colors(is_dark(self)) != self.styled:
            self.apply_style()
        super().changeEvent(e)

    def apply_style(self):
        c = self.styled = colors(is_dark(self))
        self.setStyleSheet(f"""
            #rail {{ background: {c["rail"]}; }}
            #page, QScrollArea {{ background: {c["page"]}; }}
            #card {{ background: {c["card"]}; border-radius: 8px; }}
            #pageTitle {{ color: {c["text"]}; font-size: 26px; font-weight: 700; }}
            #rowTitle {{ color: {c["text"]}; font-size: 15px; }}
            #rowSub {{ color: {c["sub"]}; font-size: 13px; }}
            #rowValue {{ color: {c["sub"]}; font-size: 14px; }}
            #state {{ color: {c["sub"]}; font-size: 15px; }}
            #big {{ color: {c["text"]}; font-size: 38px; }}
            #factBig {{ color: {c["text"]}; font-size: 21px; }}
            #fact {{ color: {c["text"]}; font-size: 14px; }}
            #choice {{ border: 2px solid transparent; border-radius: 6px; padding: 5px 12px;
                background: {c["fill"]}; color: {c["text"]}; font-size: 14px; }}
            #choice:hover {{ background: {c["hover"]}; }}
            #choice:checked {{ background: {c["accent"]}; color: {c["on_accent"]}; }}
            #choice:focus {{ border-color: {c["accent_line"]}; }}
            #choice:disabled {{ color: {c["off"]}; background: {c["fill"]}; }}
            QScrollBar:vertical {{ background: {c["page"]}; width: 10px; margin: 2px; }}
            QScrollBar::handle:vertical {{ background: {c["fill"]}; border-radius: 3px;
                min-height: 32px; }}
            QScrollBar::handle:vertical:hover {{ background: {c["off"]}; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: none; }}
        """)

    # ---- show / hide
    def show_window(self):
        self.refresh(read_kbd=True)
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus()

    def showEvent(self, e):
        self.timer.start()
        super().showEvent(e)

    def hideEvent(self, e):
        self.timer.stop()
        super().hideEvent(e)

    def closeEvent(self, e):
        e.ignore()          # keep running in the tray
        self.hide()

    # ---- data
    def refresh(self, read_kbd=False):
        self.refresh_mode()
        self.refresh_fan()
        self.refresh_camera()
        self.refresh_mic()
        if read_kbd:
            self.refresh_kbd()
        self.refresh_battery()
        self.refresh_screen()
        self.refresh_drivers()

    def camera_blocked(self):
        return os.path.exists(BLOCK_CONF)

    def refresh_camera(self):
        if self.cam_busy:
            return
        blocked = self.camera_blocked()
        self.cam_switch.setCheckedNoAnim(blocked)
        self.cam_switch.setEnabled(self.cam_script is not None)
        if self.cam_script is None:
            self.cam_row.describe("Needs camera-block.sh from linux-book4e's fn-f10 folder.")
        else:
            self.refresh_camera_led()

    # ---- display colours
    def refresh_screen(self, error=""):
        mode = self.screen.state()
        if mode and self.settings.get("screen_mode") == "auto":
            mode = "auto"
        for key, b in self.screen_btns.items():
            b.setEnabled(mode is not None)
            b.setAutoExclusive(False)       # none is checked for a profile of one's own
            b.setChecked(key == mode)
            b.setAutoExclusive(True)
        text = PROFILES[mode][0] if mode in PROFILES else "Own colours" if mode else "–"
        self.nav["display"].put(text if mode else "Not available")
        self.facts["colours"].setText(f"{text} colours" if mode in PROFILES else
                                      text if mode else "")
        self.laptop.put(profile=text if mode in PROFILES else "")
        self.screen_sub.setText(
            error or ("Your desktop uses colour settings of your own." if mode == "custom" else
                      self.screen.NOTE))

    def set_screen(self, mode):
        err = self.screen.apply("native" if mode == "auto" else mode)
        if not err:
            self.settings["screen_mode"] = mode
            save_settings(self.settings)
            self.watch_windows()
            self.app.popup.show_message("video-display", f"{PROFILES[mode][0]} colours")
            # KWin can take a moment to report the change
            QTimer.singleShot(600, self.refresh_screen)
        self.refresh_screen(err)

    def watch_windows(self):
        """Auto follows the active window; Hyprland also tells when it was reloaded."""
        mode = self.settings.get("screen_mode")
        self.auto_timer.stop()
        self.auto_wanted = "native"
        self.screen.watch(mode == "auto" or
                          (mode in PROFILES and mode != "native" and not self.screen.REMEMBERS))

    def restore_screen(self):
        """At login, and when Hyprland reloaded its config."""
        mode = self.settings.get("screen_mode")
        if mode == "auto":
            self.apply_auto()
        elif mode in PROFILES and mode != "native" and not self.screen.REMEMBERS:
            err = self.screen.apply(mode)
            if err:
                print("display colours:", err, file=sys.stderr)

    def window_activated(self, app_name):
        if self.settings.get("screen_mode") == "auto":
            self.auto_wanted = auto_mode(app_name)
            self.auto_timer.start()

    def apply_auto(self):
        if self.settings.get("screen_mode") == "auto" and self.screen.state() != self.auto_wanted:
            err = self.screen.apply(self.auto_wanted)
            if err:
                print("display colours:", err, file=sys.stderr)

    def leave_auto(self):
        """Nobody would switch back after quitting."""
        if self.settings.get("screen_mode") == "auto":
            self.screen.watch(False)
            if self.screen.state() not in (None, "native", "custom"):
                self.screen.apply("native")

    # ---- battery protection
    def sync_limit(self):
        """Send the remembered limit once at start if the laptop lost it; afterwards
        remember changes made elsewhere (KDE's battery settings, for example)."""
        now = charge_limit()
        if now is None or now == self.limit_last:
            return
        first, self.limit_last = self.limit_last is None, now
        saved = self.settings.get("charge_limit")
        if first and saved in range(50, 101) and saved != now:
            if self.write_limit(saved):
                self.app.popup.show_message("battery-full-charged",
                                            self.limit_popup_text(saved))
        elif not first:
            self.remember_limit(now)
        self.refresh_battery()

    def remember_limit(self, percent):
        self.settings["charge_limit"] = percent
        if percent < 100:
            self.settings["last_limit"] = percent
        save_settings(self.settings)

    def write_limit(self, percent):
        self.limit_error = ""
        try:
            with open(LIMIT_FILE, "w") as f:
                f.write(str(percent))
        except PermissionError:
            self.limit_error = ("This user can't change it. It needs this app's "
                                "udev rules and an administrator account.")
        except OSError as e:
            self.limit_error = f"The laptop didn't accept it: {e.strerror}."
        now = charge_limit()
        if now is not None:
            self.limit_last = now
        return not self.limit_error and now == percent

    @staticmethod
    def limit_popup_text(percent):
        return "Battery protection off" if percent == 100 else \
            f"Charging stops at {percent}%"

    def set_limit(self, percent):
        if self.write_limit(percent):
            self.remember_limit(percent)
            self.app.popup.show_message("battery-full-charged", self.limit_popup_text(percent))
        self.refresh_battery()

    def fast_refresh(self):
        self.sync_limit()
        self.refresh_camera_led()
        self.refresh_mode()
        if self.isVisible():
            self.refresh_fan()
        # Fn+F9 changes the light inside the EC. The kernel can't announce that
        # (no LEDS_BRIGHTNESS_HW_CHANGED), so re-read the level when the EC has
        # raised an interrupt since last time.
        n = ec_irq_count()
        if n is not None and n != self.ec_irqs:
            self.ec_irqs = n
            self.refresh_kbd(from_key=True)

    def refresh_camera_led(self):
        if self.cam_busy or self.cam_script is None:
            return
        blocked, in_use = self.camera_blocked(), read(CAM_LED) == "1"
        self.laptop.put(cam_blocked=blocked, cam_on=in_use and not blocked)
        self.nav["privacy"].put("Camera blocked" if blocked else
                                "Camera in use" if in_use else "Allowed")
        self.facts["camera"].setText("Camera blocked" if blocked else
                                     "Camera in use" if in_use else "Camera allowed")
        self.cam_row.describe("Apps can't use the camera." if blocked else
                             "An app is using the camera now." if in_use else
                             "Apps can use the camera.")

    def refresh_mode(self):
        """Reads the driver's cached mode (no EC traffic); pops up when Fn+F11 changed it."""
        f = mode_file()
        mode = read(f) if f else None
        for b in self.mode_btns.values():
            b.setEnabled(mode in MODES)
        if mode not in MODES:
            self.mode_sub.setText("Needs the newer Samsung controller driver.")
            self.nav["performance"].put("Not available")
            self.facts["mode"].setText("–")
            return
        self.mode_btns[mode].setChecked(True)
        self.nav["performance"].put(MODES[mode][0])
        self.facts["mode"].setText(MODES[mode][0])
        self.mode_sub.setText("Fn+F11 switches to the next mode." +
                              ("" if os.access(f, os.W_OK) else
                               " Changing it here needs this app's udev rules."))
        first = self.mode_last is None
        saved = self.settings.get("performance_mode")
        if first and saved in MODES and saved != mode and os.access(f, os.W_OK):
            # The driver starts in balanced at every boot; put back the last choice,
            # as Samsung Settings does on Windows.
            try:
                with open(f, "w") as fh:
                    fh.write(saved)
                mode = read(f) or mode
            except OSError as e:
                print("could not restore the performance mode:", e, file=sys.stderr)
            if mode == saved:
                self.mode_btns[mode].setChecked(True)
                self.nav["performance"].put(MODES[mode][0])
                self.facts["mode"].setText(MODES[mode][0])
                self.app.popup.show_message(MODES[mode][2], MODES[mode][0] + " mode")
        elif not first and mode != self.mode_last:
            self.app.popup.show_message(MODES[mode][2], MODES[mode][0] + " mode")
            self.settings["performance_mode"] = mode    # remembered for the next start
            save_settings(self.settings)
        self.mode_last = mode

    def refresh_fan(self):
        """The EC runs the fan itself and reports its level; the driver shows it as rpm."""
        rpm, found = None, False
        for d in glob.glob("/sys/class/hwmon/hwmon*"):
            if read(d + "/name") == "samsung_galaxybook_ec":
                found, rpm = True, read(d + "/fan1_input")
                break
        if not found:
            self.fan_row.describe("Fan speed needs the newer Samsung controller driver.")
        elif rpm is None:
            # the EC only reports changes; none since boot means it is still idle
            self.fan_row.describe("Off or slow. The laptop hasn't reported a change since it started.")
        elif rpm == "0":
            self.fan_row.describe("Off.")
        else:
            self.fan_row.describe(f"About {rpm} rpm. The laptop sets the speed to suit the mode.")
        self.laptop.put(fan=int(rpm or 0))
        self.facts["fan"].setText(f"Fans {rpm} rpm" if rpm and rpm != "0" else "Fans quiet"
                                  if found else "Fans unknown")

    def set_mode(self, key):
        f = mode_file()
        try:
            with open(f, "w") as fh:
                fh.write(key)
        except (OSError, TypeError) as e:
            self.mode_sub.setText(f"Could not change it: {getattr(e, 'strerror', e)}")
            self.refresh_mode()
            return
        self.refresh_mode()

    def mic_state(self):
        """True = muted, False = not muted, None = no microphone."""
        if not shutil.which("wpctl"):
            return None
        if time.monotonic() < getattr(self, "mic_skip_until", 0):
            return None     # PipeWire didn't answer just now; don't wait on it again yet
        started = time.monotonic()
        r = run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"])
        if r.returncode != 0 and time.monotonic() - started >= 1.9:
            self.mic_skip_until = time.monotonic() + 30
        if r.returncode != 0 or "Volume" not in r.stdout:
            return None
        return "MUTED" in r.stdout

    def refresh_mic(self):
        m = self.mic_state()
        self.mic_switch.setEnabled(m is not None)
        self.mic_switch.setCheckedNoAnim(bool(m))
        self.mic_row.describe("No microphone found." if m is None else
                             "Muted for all apps." if m else "Apps can use the microphone.")

    def refresh_kbd(self, from_key=False):
        # reading asks the EC: on window open and after EC interrupts only
        val = read(f"/sys/class/leds/{KBD_LED}/brightness")
        mx = read(f"/sys/class/leds/{KBD_LED}/max_brightness")
        ok = val is not None and val.isdigit()
        self.kbd_choices.setEnabled(ok)
        if ok:
            self.kbd_max = int(mx or 3)
            v = int(val)
            self.show_kbd(v)
            if from_key and self.kbd_level is not None and v != self.kbd_level:
                self.app.popup.show_message("input-keyboard-brightness",
                                            self.kbd_popup_text(v))
                upower_set_kbd(v)   # same level again; makes KDE's slider follow
            self.kbd_level = v
        else:
            self.kbd_row.describe("Needs the Samsung controller driver.")
            self.nav["keyboard"].put("Not available")

    def kbd_popup_text(self, v):
        return "Keyboard light off" if v == 0 else \
            f"Keyboard light {v} of {self.kbd_max}"

    def show_kbd(self, v):
        self.kbd_choices.show_value(v)
        self.kbd_row.describe("Fn+F9 changes it too.")
        b = self.kbd_choices.buttons.get(v)
        self.nav["keyboard"].put(b.text() if b else str(v))
        self.facts["light"].setText("Keys " + (("not lit" if v == 0 else b.text().lower())
                                               if b else str(v)))
        self.laptop.put(kbd=v)

    def refresh_battery(self):
        def num(name):
            v = read(f"{BATTERY}/{name}")
            return int(v) if v and re.fullmatch(r"-?\d+", v) else None
        cap = num("capacity")
        if cap is None:
            self.bat_pct.setText("–")
            self.bat_state.setText("No battery found. This needs the Samsung controller driver.")
            self.nav["battery"].put("Not found")
            self.limit_switch.setEnabled(False)
            self.limit_box.hide()
            self.limit_group.arrange()
            self.facts["charge"].setText("–")
            return
        status = read(f"{BATTERY}/status", "")
        limit = charge_limit()
        holding = status == "Not charging" and limit is not None and limit < 100 \
            and cap >= limit - 1
        self.bat_pct.setText(f"{cap}%")
        self.bat_state.setText({
            "Charging": "Charging",
            "Discharging": "On battery",
            "Full": "Full",
            "Not charging": "Plugged in, holding to protect the battery" if holding
                            else "Plugged in, not charging"}.get(status, status))
        self.nav["battery"].put(f"{cap}%")
        self.laptop.put(charge=cap, limit=limit, charging=status == "Charging")
        self.bar.put(cap, limit)
        self.facts["charge"].setText(f"{cap}%")
        self.facts["state"].setText("Protected" if holding else {
            "Discharging": "On battery", "Not charging": "Plugged in"}.get(status, status))

        # with no limit from the driver, the switch would only guess
        on = limit is not None and limit < 100
        self.limit_switch.setEnabled(limit is not None)
        self.limit_switch.setCheckedNoAnim(on)
        self.limit_box.setVisible(on)
        self.limit_group.arrange()
        self.limit_choices.show_value(limit)
        self.limit_row.describe(
            "Changing this needs the newer Samsung controller driver." if limit is None else
            self.limit_error or
            (f"Charging stops at {limit}% to slow battery wear." if on else
             "Off. The battery charges to 100%."))
        volt, cur = num("voltage_now"), num("current_now")
        full, design = num("charge_full"), num("charge_full_design")
        self.bat_rows["Power"].put(
            "–" if not volt or cur is None else
            f"{volt * cur / 1e12:+.1f} W" if cur else "0 W")
        self.bat_rows["Capacity"].put(
            f"{full // 1000} mAh (rated {design // 1000})" if full and design else "–")
        self.bat_rows["Charge cycles"].put(str(num("cycle_count") or "–"))
        self.bat_rows["Voltage"].put(f"{volt / 1e6:.2f} V" if volt else "–")
        self.facts["power"].setText(self.bat_rows["Power"].value.text())
        self.facts["voltage"].setText(self.bat_rows["Voltage"].value.text())

    def refresh_drivers(self):
        ec = os.path.isdir(BATTERY)
        hot = "Samsung Galaxy Book EC hotkeys" in read("/proc/bus/input/devices", "")
        svc = run(["systemctl", "is-active", "book4e-camera-block-key.service"]).stdout.strip() == "active"
        limit = charge_limit() is not None
        led = os.path.exists(CAM_LED)
        self.drv["ec"].describe("Working, with Fn keys." if hot else
                               "Working, but too old for the Fn keys." if ec else "Not loaded.")
        self.drv["limit"].describe("Working." if limit else "Needs the newer controller driver.")
        self.drv["svc"].describe("Running." if svc else "Not running.")
        self.drv["led"].describe("Working." if led else "Needs the newer device tree.")
        missing = [hot, limit, svc, led].count(False)
        self.nav["system"].put(f"{missing} missing" if missing else "All working")

    # ---- actions
    def set_camera_block(self, on):
        if not self.cam_script or self.cam_busy:
            return
        self.cam_busy = True
        self.cam_switch.setEnabled(False)
        self.cam_row.describe("Blocking…" if on else "Unblocking…")
        proc = QProcess(self)
        proc.finished.connect(lambda *_: self._camera_done(proc))
        proc.start("bash", [self.cam_script, "block" if on else "unblock"])

    def _camera_done(self, proc):
        self.cam_busy = False
        self.cam_switch.setEnabled(True)
        self.refresh_camera()
        proc.deleteLater()

    def set_mic_mute(self, on):
        run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "1" if on else "0"])
        self.app.popup.show_message("microphone-sensitivity-muted" if on else
                                    "audio-input-microphone",
                                    "Microphone muted" if on else "Microphone on")
        self.refresh_mic()

    def set_kbd(self, v):
        if upower_set_kbd(v):       # UPower also tells KDE
            ok, err = True, ""
        else:
            r = run(["busctl", "call", "org.freedesktop.login1",
                     "/org/freedesktop/login1/session/auto",
                     "org.freedesktop.login1.Session", "SetBrightness",
                     "ssu", "leds", KBD_LED, str(v)])
            ok, err = r.returncode == 0, r.stderr
        if ok:
            self.kbd_level = v
            self.show_kbd(v)
            self.app.popup.show_message("input-keyboard-brightness",
                                        self.kbd_popup_text(v))
        else:
            self.kbd_row.describe("Could not set: " + err.strip()[:80])


def ec_irq_count():
    """EC interrupts so far; reading /proc/interrupts causes no EC traffic."""
    try:
        with open("/proc/interrupts") as f:
            for line in f:
                if line.rstrip().endswith(" " + EC_IRQ_NAME):
                    return sum(int(x) for x in line.split()[1:] if x.isdigit())
    except OSError:
        pass
    return None


def upower_kbd_path():
    """UPower's object for the EC keyboard light (UPower may list others too)."""
    r = run(UPOWER + ["/org/freedesktop/UPower", "org.freedesktop.UPower",
                      "EnumerateKbdBacklights"])
    for tok in r.stdout.split():
        tok = tok.strip('"')
        if "samsung_galaxybook" in tok:
            return tok
    return None


def upower_set_kbd(v):
    """Set the level through UPower, which tells KDE (its slider follows)."""
    path = upower_kbd_path()
    if not path:
        return False
    r = run(UPOWER + [path, "org.freedesktop.UPower.KbdBacklight",
                      "SetBrightness", "i", str(v)])
    return r.returncode == 0


# ---------------------------------------------------------------- app
class App(QApplication):
    def __init__(self, argv):
        super().__init__(argv)
        self.setApplicationName("Galaxy Book settings")
        self.setDesktopFileName("io.github.book4e.Settings")
        self.setQuitOnLastWindowClosed(False)
        self.system_palette = QPalette(self.palette())
        self.theme = "system"
        self.set_theme(load_settings().get("appearance", "system"))
        self.popup = Popup()
        self.window = Window(self)

        self.tray = QSystemTrayIcon(QIcon.fromTheme("computer-laptop"), self)
        self.tray.setToolTip("Galaxy Book settings")
        menu = QMenu()
        menu.addAction(QAction("Open", menu, triggered=self.window.show_window))
        self.block_act = QAction("Block camera", menu, checkable=True)
        self.block_act.triggered.connect(lambda on: self.window.cam_switch.setChecked(on))
        menu.addAction(self.block_act)
        menu.addSeparator()
        menu.addAction(QAction("Quit", menu, triggered=self.quit))
        menu.aboutToShow.connect(
            lambda: self.block_act.setChecked(self.window.camera_blocked()))
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self.tray_clicked)
        self.tray.show()
        self.window.cam_timer.start()

    def set_theme(self, theme):
        if theme not in dict(THEMES):
            theme = "system"
        if theme == self.theme == "system":
            return          # keep following the desktop's palette as it changes
        self.theme = theme
        if theme == "system":
            self.setPalette(self.system_palette)
        else:
            self.setPalette(theme_palette(theme == "dark", self.system_palette))
        for w in self.allWidgets():     # pick the colours up in custom painting too
            w.update()

    def tray_clicked(self, reason):
        if reason == QSystemTrayIcon.Trigger:
            if self.window.isVisible():
                self.window.hide()
            else:
                self.window.show_window()


def main():
    bus = QDBusConnection.sessionBus()
    if bus.isConnected() and bus.interface().isServiceRegistered(APP_ID).value():
        # already running: bring its window up (a second autostart stays quiet)
        if "--hidden" not in sys.argv:
            QDBusInterface(APP_ID, DBUS_PATH, APP_ID, bus).call("Activate")
        return
    app = App(sys.argv)
    api = DBusApi(app)
    if bus.isConnected():
        bus.registerService(APP_ID)
        bus.registerObject(DBUS_PATH, api, QDBusConnection.ExportAllSlots)
    app.window.restore_screen()
    app.window.watch_windows()
    app.aboutToQuit.connect(app.window.leave_auto)
    if "--hidden" not in sys.argv:
        app.window.show_window()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
