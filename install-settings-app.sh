#!/bin/bash
# Install the Galaxy Book settings app for the current user:
#   bash install-settings-app.sh install   app menu entry + start hidden in the tray at login
#   bash install-settings-app.sh remove
# Run it as your normal user. It asks for your sudo password for one file, the udev rules that
# let administrators change the performance mode and the charge limit without sudo.
# Add --no-udev to leave that out (or to keep the rules when removing).
set -eu
[ "$(id -u)" != 0 ] || { echo "run as your normal user, not with sudo"; exit 1; }
D=$(cd "$(dirname "$0")" && pwd)
APP=${XDG_DATA_HOME:-$HOME/.local/share}/book4e-settings
BIN=$HOME/.local/bin/book4e-settings
DESK=${XDG_DATA_HOME:-$HOME/.local/share}/applications/io.github.book4e.Settings.desktop
AUTO=${XDG_CONFIG_HOME:-$HOME/.config}/autostart/io.github.book4e.Settings.desktop
# lets Fn+F1 (via the linux-book4e key service) start the app when it isn't running
DBUSSVC=${XDG_DATA_HOME:-$HOME/.local/share}/dbus-1/services/io.github.book4e.Settings.service

RULES=/etc/udev/rules.d/70-book4e-settings.rules
UDEV=1; [ "${2:-}" != --no-udev ] || UDEV=0

install_rules() {
	local grp=wheel new
	getent group wheel >/dev/null || grp=sudo	# Debian and Ubuntu
	new=$(sed "s/wheel/$grp/g" "$D/udev/70-book4e-settings.rules")
	if [ "$(cat "$RULES" 2>/dev/null)" = "$new" ]; then echo "== udev rules already installed"; return; fi
	echo "== installing the udev rules (sudo): $RULES"
	if printf '%s\n' "$new" | sudo sh -c "cat > $RULES && chmod 644 $RULES &&
		{ ! command -v restorecon >/dev/null || restorecon $RULES; } &&
		udevadm control --reload &&
		udevadm trigger --action=change --subsystem-match=power_supply --sysname-match=samsung-galaxybook-battery &&
		udevadm trigger --action=change --subsystem-match=i2c --attr-match=performance_mode"; then
		id -nG | tr ' ' '\n' | grep -qx "$grp" ||
			echo "   note: you are not in the group $grp, so the app can only show these two settings"
	else
		echo "!! udev rules not installed: the app can only show the performance mode and charge limit."
		echo "   Run this again to retry."
	fi
}

case "${1:-}" in
install)
	python3 -c 'import PySide6.QtWidgets, PySide6.QtDBus, PySide6.QtSvg' 2>/dev/null || {
		echo "needs PySide6: sudo dnf install python3-pyside6   (Debian/Ubuntu: python3-pyside6.qtwidgets python3-pyside6.qtdbus python3-pyside6.qtsvg; Arch: pyside6)"; exit 1; }
	install -d "$APP" "$(dirname "$BIN")" "$(dirname "$DESK")" "$(dirname "$AUTO")" "$(dirname "$DBUSSVC")"
	install -m755 "$D/book4e-settings.py" "$APP/"
	ln -sfn "$APP/book4e-settings.py" "$BIN"
	sed "s#^Exec=.*#Exec=$BIN#" "$D/io.github.book4e.Settings.desktop" > "$DESK"
	sed -e "s#^Exec=.*#Exec=$BIN --hidden#" -e '$a X-GNOME-Autostart-enabled=true' \
		"$D/io.github.book4e.Settings.desktop" > "$AUTO"
	printf '[D-BUS Service]\nName=io.github.book4e.Settings\nExec=%s\n' "$BIN" > "$DBUSSVC"
	gdbus call --session --dest org.freedesktop.DBus --object-path /org/freedesktop/DBus \
		--method org.freedesktop.DBus.ReloadConfig >/dev/null 2>&1 || true
	command -v update-desktop-database >/dev/null && update-desktop-database "$(dirname "$DESK")" 2>/dev/null || true
	pkill -f "python3 ($BIN|$APP/book4e-settings.py)( |$)" 2>/dev/null || true
	setsid "$BIN" --hidden >/dev/null 2>&1 < /dev/null &
	[ $UDEV = 0 ] || install_rules
	echo "== installed: 'Galaxy Book settings' in the app menu, tray icon now and at every login" ;;
remove)
	pkill -f "python3 ($BIN|$APP/book4e-settings.py)( |$)" 2>/dev/null || true
	rm -f "$BIN" "$DESK" "$AUTO" "$DBUSSVC"; rm -rf "$APP"
	if [ $UDEV = 1 ] && [ -e "$RULES" ]; then
		echo "== removing the udev rules (sudo)"
		sudo sh -c "rm -f $RULES && udevadm control --reload" || echo "!! still there: $RULES"
	fi
	echo "== removed" ;;
*) echo "usage: bash $0 install|remove [--no-udev]"; exit 1 ;;
esac
