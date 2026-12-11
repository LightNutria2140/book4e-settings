#!/bin/bash
# Install the Galaxy Book settings app for the current user (no sudo):
#   bash install-settings-app.sh install   app menu entry + start hidden in the tray at login
#   bash install-settings-app.sh remove
set -eu
[ "$(id -u)" != 0 ] || { echo "run as your normal user, not with sudo"; exit 1; }
D=$(cd "$(dirname "$0")" && pwd)
APP=${XDG_DATA_HOME:-$HOME/.local/share}/book4e-settings
BIN=$HOME/.local/bin/book4e-settings
DESK=${XDG_DATA_HOME:-$HOME/.local/share}/applications/io.github.book4e.Settings.desktop
AUTO=${XDG_CONFIG_HOME:-$HOME/.config}/autostart/io.github.book4e.Settings.desktop
# lets Fn+F1 (via the linux-book4e key service) start the app when it isn't running
DBUSSVC=${XDG_DATA_HOME:-$HOME/.local/share}/dbus-1/services/io.github.book4e.Settings.service

case "${1:-}" in
install)
	python3 -c 'import PySide6.QtWidgets, PySide6.QtDBus' 2>/dev/null || {
		echo "needs PySide6: sudo dnf install python3-pyside6   (Debian/Ubuntu: python3-pyside6.qtwidgets python3-pyside6.qtdbus; Arch: pyside6)"; exit 1; }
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
	echo "== installed: 'Galaxy Book settings' in the app menu, tray icon now and at every login" ;;
remove)
	pkill -f "python3 ($BIN|$APP/book4e-settings.py)( |$)" 2>/dev/null || true
	rm -f "$BIN" "$DESK" "$AUTO" "$DBUSSVC"; rm -rf "$APP"
	echo "== removed" ;;
*) echo "usage: bash $0 install|remove"; exit 1 ;;
esac
