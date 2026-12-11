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
Battery charge limits are shown read-only and never changed.
"""
import glob
import os
import re
import shutil
import subprocess
import sys

from PySide6.QtCore import (ClassInfo, QEasingCurve, QObject, QProcess,
                            QPropertyAnimation, QRectF, QSize, Qt, QTimer,
                            Property, Signal, Slot)
from PySide6.QtDBus import QDBusConnection, QDBusInterface
from PySide6.QtGui import (QAction, QColor, QFont, QGuiApplication, QIcon,
                           QPainter, QPainterPath, QPalette)
from PySide6.QtWidgets import (QAbstractButton, QApplication, QButtonGroup,
                               QFrame, QHBoxLayout, QLabel, QMenu,
                               QPushButton, QScrollArea,
                               QSizePolicy, QSlider, QSystemTrayIcon,
                               QVBoxLayout, QWidget)

APP_ID = "io.github.book4e.Settings"
DBUS_PATH = "/Settings"
HERE = os.path.dirname(os.path.realpath(__file__))
KBD_LED = "samsung-galaxybook::kbd_backlight"
EC_IRQ_NAME = "4-0064"      # the EC's interrupt in /proc/interrupts (Fn keys, fan level)
UPOWER = ["busctl", "--system", "call", "org.freedesktop.UPower"]
CAM_LED = "/sys/class/leds/blue:indicator/brightness"
BATTERY = "/sys/class/power_supply/samsung-galaxybook-battery"
BLOCK_CONF = os.path.join(os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")),
                          "wireplumber/wireplumber.conf.d/90-camera-block.conf")
ACCENT = QColor("#3E7BFA")          # One UI blue
EC_DIR = "/sys/bus/i2c/drivers/samsung-galaxybook-ec"
# EC mode -> (Samsung's name, description, pop-up icon)
MODES = {
    "quiet": ("Silent", "Quiet fans, lower speed", "battery-profile-powersave-symbolic"),
    "balanced": ("Optimized", "Fans and speed balanced automatically", "speedometer"),
    "performance": ("Performance", "Fans run faster for more speed", "battery-profile-performance-symbolic"),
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


def is_dark(widget):
    return widget.palette().color(QPalette.Window).lightness() < 128


# ---------------------------------------------------------------- widgets
class Switch(QAbstractButton):
    """One UI style on/off switch."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(52, 30)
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
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        off = QColor("#5A5A5E") if is_dark(self) else QColor("#C8C8CC")
        track = QColor(off)
        track.setRedF(off.redF() + (ACCENT.redF() - off.redF()) * self._pos)
        track.setGreenF(off.greenF() + (ACCENT.greenF() - off.greenF()) * self._pos)
        track.setBlueF(off.blueF() + (ACCENT.blueF() - off.blueF()) * self._pos)
        if not self.isEnabled():
            track.setAlphaF(0.4)
        p.setPen(Qt.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(0, 3, 52, 24), 12, 12)
        x = 3 + self._pos * 22
        p.setBrush(QColor("white"))
        p.drawEllipse(QRectF(x, 6, 18, 18))

    def sizeHint(self):
        return QSize(52, 30)


class Card(QFrame):
    """Rounded card, like the groups in Samsung Settings."""

    def __init__(self, title=None):
        super().__init__()
        self.setObjectName("card")
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(20, 16, 20, 16)
        self.box.setSpacing(12)
        if title:
            t = QLabel(title)
            t.setObjectName("cardTitle")
            self.box.addWidget(t)


def row(title, subtitle_label, control):
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(0, 0, 0, 0)
    v = QVBoxLayout()
    v.setSpacing(2)
    t = QLabel(title)
    t.setObjectName("rowTitle")
    v.addWidget(t)
    if subtitle_label is not None:
        subtitle_label.setObjectName("rowSub")
        subtitle_label.setWordWrap(True)
        v.addWidget(subtitle_label)
    h.addLayout(v, 1)
    if control is not None:
        h.addWidget(control, 0, Qt.AlignVCenter)
    return w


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

    @Slot()
    def Activate(self):
        self.app.window.show_window()


# ---------------------------------------------------------------- window
class Window(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self.setWindowTitle("Galaxy Book settings")
        self.setWindowIcon(QIcon.fromTheme("computer-laptop"))
        self.resize(460, 720)
        self.cam_script = find_camera_block()
        self.cam_busy = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        outer.addWidget(scroll)
        body = QWidget()
        body.setObjectName("body")
        scroll.setWidget(body)
        v = QVBoxLayout(body)
        v.setContentsMargins(18, 22, 18, 22)
        v.setSpacing(16)

        head = QLabel("Galaxy Book4 Edge")
        head.setObjectName("head")
        model = read("/sys/firmware/devicetree/base/model", "").rstrip("\x00")
        sub = QLabel(model or "")
        sub.setObjectName("rowSub")
        v.addWidget(head)
        v.addWidget(sub)

        # privacy
        c = Card("Privacy")
        self.cam_sub = QLabel()
        self.cam_switch = Switch()
        self.cam_switch.toggled.connect(self.set_camera_block)
        c.box.addWidget(row("Block camera", self.cam_sub, self.cam_switch))
        self.mic_sub = QLabel()
        self.mic_switch = Switch()
        self.mic_switch.toggled.connect(self.set_mic_mute)
        c.box.addWidget(row("Mute microphone", self.mic_sub, self.mic_switch))
        hint = QLabel("Fn+F10 does both.")
        hint.setObjectName("rowSub")
        c.box.addWidget(hint)
        v.addWidget(c)

        # performance / fans
        c = Card("Performance mode")
        self.mode_sub = QLabel()
        self.mode_sub.setObjectName("rowSub")
        self.mode_sub.setWordWrap(True)
        seg = QHBoxLayout()
        seg.setSpacing(8)
        self.mode_group = QButtonGroup(self)
        self.mode_btns = {}
        for key, (name, _, _) in MODES.items():
            b = QPushButton(name)
            b.setCheckable(True)
            b.setObjectName("seg")
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.set_mode(k))
            self.mode_group.addButton(b)
            self.mode_btns[key] = b
            seg.addWidget(b)
        c.box.addLayout(seg)
        c.box.addWidget(self.mode_sub)
        self.fan_sub = QLabel()
        c.box.addWidget(row("Fan", self.fan_sub, None))
        v.addWidget(c)
        self.mode_last = None

        # keyboard
        c = Card("Keyboard")
        self.kbd_sub = QLabel()
        c.box.addWidget(row("Keyboard light", self.kbd_sub, None))
        self.kbd_slider = QSlider(Qt.Horizontal)
        self.kbd_slider.setRange(0, 3)
        self.kbd_slider.setPageStep(1)
        self.kbd_slider.setTickPosition(QSlider.TicksBelow)
        self.kbd_slider.valueChanged.connect(self.set_kbd)
        c.box.addWidget(self.kbd_slider)
        v.addWidget(c)

        # battery
        c = Card("Battery")
        top = QHBoxLayout()
        self.bat_pct = QLabel()
        self.bat_pct.setObjectName("big")
        self.bat_state = QLabel()
        self.bat_state.setObjectName("rowSub")
        top.addWidget(self.bat_pct)
        top.addWidget(self.bat_state, 1, Qt.AlignBottom)
        c.box.addLayout(top)
        self.bat_rows = {}
        for key in ("Power", "Capacity", "Charge cycles", "Voltage"):
            val = QLabel()
            val.setObjectName("rowValue")
            self.bat_rows[key] = val
            c.box.addWidget(row(key, None, val))
        note = QLabel("Battery health isn't shown: the EC reports a fixed full capacity "
                      "(typical 4000 mAh vs rated 3900 mAh) and the charge in steps of 1%, "
                      "not a measured wear level. Charging stops at 80% by the laptop's own "
                      "battery protection; this app only shows it.")
        note.setObjectName("rowSub")
        note.setWordWrap(True)
        c.box.addWidget(note)
        v.addWidget(c)

        # status
        c = Card("Drivers")
        self.drv = QLabel()
        self.drv.setObjectName("rowSub")
        self.drv.setWordWrap(True)
        c.box.addWidget(self.drv)
        v.addWidget(c)
        v.addStretch(1)

        self.apply_style()
        self.timer = QTimer(self, interval=5000, timeout=self.refresh)
        self.kbd_level = None   # last known keyboard light level
        self.ec_irqs = None     # first fast_refresh reads the level once
        self.cam_timer = QTimer(self, interval=1000, timeout=self.fast_refresh)

    # ---- style
    def apply_style(self):
        dark = is_dark(self)
        bg = "#000000" if dark else "#F2F2F7"
        card = "#1C1C1E" if dark else "#FFFFFF"
        fg = "#FFFFFF" if dark else "#000000"
        sub = "#9A9AA0" if dark else "#6B6B70"
        self.setStyleSheet(f"""
            #body {{ background: {bg}; }}
            QScrollArea {{ background: {bg}; }}
            #card {{ background: {card}; border-radius: 24px; }}
            #head {{ color: {fg}; font-size: 26px; font-weight: 600; }}
            #cardTitle {{ color: {ACCENT.name()}; font-size: 13px; font-weight: 600; }}
            #rowTitle {{ color: {fg}; font-size: 15px; }}
            #rowSub {{ color: {sub}; font-size: 12px; }}
            #rowValue {{ color: {sub}; font-size: 14px; }}
            #big {{ color: {fg}; font-size: 40px; font-weight: 600; }}
            #seg {{ border: none; border-radius: 16px; padding: 9px 6px;
                background: {"#2C2C2E" if dark else "#E9E9EE"}; color: {fg}; font-size: 13px; }}
            #seg:checked {{ background: {ACCENT.name()}; color: white; font-weight: 600; }}
            #seg:disabled {{ color: {sub}; }}
            QSlider::groove:horizontal {{ height: 6px; border-radius: 3px;
                background: {"#3A3A3C" if dark else "#D1D1D6"}; }}
            QSlider::sub-page:horizontal {{ border-radius: 3px; background: {ACCENT.name()}; }}
            QSlider::handle:horizontal {{ width: 22px; height: 22px; margin: -8px 0;
                border-radius: 11px; background: white;
                border: 1px solid {"#3A3A3C" if dark else "#C7C7CC"}; }}
        """)

    # ---- show / hide
    def show_window(self):
        self.refresh(read_kbd=True)
        self.show()
        self.raise_()
        self.activateWindow()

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
        self.refresh_camera()
        self.refresh_mic()
        if read_kbd:
            self.refresh_kbd()
        self.refresh_battery()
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
            self.cam_sub.setText("camera-block.sh not found (install fn-f10/)")
        else:
            self.refresh_camera_led()

    def fast_refresh(self):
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
        if self.camera_blocked():
            self.cam_sub.setText("Apps can't use the camera")
        elif read(CAM_LED) == "1":
            self.cam_sub.setText("● Camera is in use now")
        else:
            self.cam_sub.setText("Apps can use the camera")

    def refresh_mode(self):
        """Reads the driver's cached mode (no EC traffic); pops up when Fn+F11 changed it."""
        f = mode_file()
        mode = read(f) if f else None
        for b in self.mode_btns.values():
            b.setEnabled(mode in MODES)
        if mode not in MODES:
            self.mode_sub.setText("Not available: needs the EC driver with performance modes")
            return
        self.mode_btns[mode].setChecked(True)
        writable = os.access(f, os.W_OK)
        self.mode_sub.setText(MODES[mode][1] + ("" if writable else
                              "  (to change it here: install fan-mode with its udev rule)"))
        if self.mode_last is not None and mode != self.mode_last:
            self.app.popup.show_message(MODES[mode][2], MODES[mode][0] + " mode")
        self.mode_last = mode

    def refresh_fan(self):
        """The EC runs the fan itself and reports its level; the driver shows it as rpm."""
        rpm, found = None, False
        for d in glob.glob("/sys/class/hwmon/hwmon*"):
            if read(d + "/name") == "samsung_galaxybook_ec":
                found, rpm = True, read(d + "/fan1_input")
                break
        if not found:
            self.fan_sub.setText("Fan speed needs the newer EC driver")
        elif rpm is None:
            # the EC only reports changes; none since boot means it is still idle
            self.fan_sub.setText("Off or slow (no change since startup)")
        elif rpm == "0":
            self.fan_sub.setText("Off")
        else:
            self.fan_sub.setText(f"About {rpm} rpm (set by the laptop, follows the mode)")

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
        r = subprocess.run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"],
                           capture_output=True, text=True)
        if r.returncode != 0 or "Volume" not in r.stdout:
            return None
        return "MUTED" in r.stdout

    def refresh_mic(self):
        m = self.mic_state()
        self.mic_switch.setEnabled(m is not None)
        self.mic_switch.setCheckedNoAnim(bool(m))
        self.mic_sub.setText("No microphone found" if m is None else
                             ("Muted" if m else "On"))

    def refresh_kbd(self, from_key=False):
        # reading asks the EC: on window open and after EC interrupts only
        val = read(f"/sys/class/leds/{KBD_LED}/brightness")
        mx = read(f"/sys/class/leds/{KBD_LED}/max_brightness")
        ok = val is not None and val.isdigit()
        self.kbd_slider.setEnabled(ok)
        if ok:
            self.kbd_slider.setMaximum(int(mx or 3))
            self.kbd_slider.blockSignals(True)
            self.kbd_slider.setValue(int(val))
            self.kbd_slider.blockSignals(False)
            self.kbd_sub.setText(self.kbd_text(int(val)))
            v = int(val)
            if from_key and self.kbd_level is not None and v != self.kbd_level:
                self.app.popup.show_message("input-keyboard-brightness",
                                            self.kbd_popup_text(v))
                upower_set_kbd(v)   # same level again; makes KDE's slider follow
            self.kbd_level = v
        else:
            self.kbd_sub.setText("Not available (samsung-galaxybook-ec not loaded)")

    def kbd_popup_text(self, v):
        return "Keyboard light off" if v == 0 else \
            f"Keyboard light {v} of {self.kbd_slider.maximum()}"

    def kbd_text(self, v):
        return "Off" if v == 0 else f"Level {v} of {self.kbd_slider.maximum()}"

    def refresh_battery(self):
        def num(name):
            v = read(f"{BATTERY}/{name}")
            return int(v) if v and re.fullmatch(r"-?\d+", v) else None
        cap = num("capacity")
        if cap is None:
            self.bat_pct.setText("–")
            self.bat_state.setText("Battery not found")
            return
        status = read(f"{BATTERY}/status", "")
        self.bat_pct.setText(f"{cap}%")
        self.bat_state.setText(status)
        volt, cur = num("voltage_now"), num("current_now")
        full, design = num("charge_full"), num("charge_full_design")
        self.bat_rows["Power"].setText(
            f"{volt * cur / 1e12:+.1f} W" if volt and cur is not None else "–")
        self.bat_rows["Capacity"].setText(
            f"{full // 1000} mAh (rated {design // 1000})" if full and design else "–")
        self.bat_rows["Charge cycles"].setText(str(num("cycle_count") or "–"))
        self.bat_rows["Voltage"].setText(f"{volt / 1e6:.2f} V" if volt else "–")

    def refresh_drivers(self):
        devs = read("/proc/bus/input/devices", "")
        hot = "Samsung Galaxy Book EC hotkeys" in devs
        svc = subprocess.run(["systemctl", "is-active", "book4e-camera-block-key.service"],
                             capture_output=True, text=True).stdout.strip() == "active"
        led = os.path.exists(CAM_LED)
        lines = [("✓" if hot else "✗") + " EC driver with Fn+F10",
                 ("✓" if svc else "✗") + " Fn+F10 camera-block service",
                 ("✓" if led else "✗") + " camera light (device tree)"]
        self.drv.setText("\n".join(lines))

    # ---- actions
    def set_camera_block(self, on):
        if not self.cam_script or self.cam_busy:
            return
        self.cam_busy = True
        self.cam_switch.setEnabled(False)
        self.cam_sub.setText("Blocking…" if on else "Unblocking…")
        proc = QProcess(self)
        proc.finished.connect(lambda *_: self._camera_done(proc))
        proc.start("bash", [self.cam_script, "block" if on else "unblock"])

    def _camera_done(self, proc):
        self.cam_busy = False
        self.cam_switch.setEnabled(True)
        self.refresh_camera()
        proc.deleteLater()

    def set_mic_mute(self, on):
        subprocess.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "1" if on else "0"])
        self.app.popup.show_message("microphone-sensitivity-muted" if on else
                                    "audio-input-microphone",
                                    "Microphone muted" if on else "Microphone on")
        self.refresh_mic()

    def set_kbd(self, v):
        if upower_set_kbd(v):       # UPower also tells KDE
            ok, err = True, ""
        else:
            r = subprocess.run(["busctl", "call", "org.freedesktop.login1",
                                "/org/freedesktop/login1/session/auto",
                                "org.freedesktop.login1.Session", "SetBrightness",
                                "ssu", "leds", KBD_LED, str(v)],
                               capture_output=True, text=True)
            ok, err = r.returncode == 0, r.stderr
        if ok:
            self.kbd_level = v
            self.kbd_sub.setText(self.kbd_text(v))
            self.app.popup.show_message("input-keyboard-brightness",
                                        self.kbd_popup_text(v))
        else:
            self.kbd_sub.setText("Could not set: " + err.strip()[:80])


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
    r = subprocess.run(UPOWER + ["/org/freedesktop/UPower", "org.freedesktop.UPower",
                                 "EnumerateKbdBacklights"],
                       capture_output=True, text=True)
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
    r = subprocess.run(UPOWER + [path, "org.freedesktop.UPower.KbdBacklight",
                                 "SetBrightness", "i", str(v)],
                       capture_output=True, text=True)
    return r.returncode == 0


# ---------------------------------------------------------------- app
class App(QApplication):
    def __init__(self, argv):
        super().__init__(argv)
        self.setApplicationName("Galaxy Book settings")
        self.setDesktopFileName("io.github.book4e.Settings")
        self.setQuitOnLastWindowClosed(False)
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
    if "--hidden" not in sys.argv:
        app.window.show_window()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
