Name:           book4e-settings
Version:        1.0
Release:        1%{?dist}
Summary:        Samsung Settings-style tray app for the Galaxy Book4 Edge
License:        MIT
URL:            https://github.com/LightNutria2140/book4e-settings
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

BuildRequires:  desktop-file-utils
Requires:       python3
Requires:       python3-pyside6
# busctl (logind keyboard light fallback)
Requires:       systemd
# wpctl (microphone mute)
Recommends:     wireplumber
# keyboard light that KDE's slider follows
Recommends:     upower

%description
Tray icon, settings window and Samsung-style pop-ups for the Samsung Galaxy
Book4 Edge running Linux: camera block, microphone mute, performance modes,
fan speed, keyboard light and battery information. Needs the
samsung-galaxybook-ec driver and device tree from the linux-book4e project.

%prep
%autosetup

%build
# nothing to build: a single Python script

%install
install -Dm755 book4e-settings.py %{buildroot}%{_bindir}/book4e-settings
install -Dm644 io.github.book4e.Settings.desktop \
    %{buildroot}%{_datadir}/applications/io.github.book4e.Settings.desktop
install -d %{buildroot}%{_sysconfdir}/xdg/autostart
sed -e 's|^Exec=.*|Exec=book4e-settings --hidden|' -e '$a X-GNOME-Autostart-enabled=true' \
    io.github.book4e.Settings.desktop \
    > %{buildroot}%{_sysconfdir}/xdg/autostart/io.github.book4e.Settings.desktop

install -d %{buildroot}%{_datadir}/dbus-1/services
printf '[D-BUS Service]\nName=io.github.book4e.Settings\nExec=%{_bindir}/book4e-settings\n' \
    > %{buildroot}%{_datadir}/dbus-1/services/io.github.book4e.Settings.service

%check
desktop-file-validate %{buildroot}%{_datadir}/applications/io.github.book4e.Settings.desktop
desktop-file-validate %{buildroot}%{_sysconfdir}/xdg/autostart/io.github.book4e.Settings.desktop

%files
%license LICENSE
%doc README.md
%{_bindir}/book4e-settings
%{_datadir}/applications/io.github.book4e.Settings.desktop
%{_datadir}/dbus-1/services/io.github.book4e.Settings.service
%config(noreplace) %{_sysconfdir}/xdg/autostart/io.github.book4e.Settings.desktop

%changelog
* Fri Dec 11 2026 LightNutria2140 <LightNutria2140@users.noreply.github.com> - 1.0-1
- First package: tray app, pop-ups, camera block, mic mute, performance modes,
  fan speed, keyboard light, battery info
