#!/bin/bash
# Build the noarch RPM from the files git tracks (working-tree versions) into dist/.
#   bash packaging/build-rpm.sh [version]     needs: sudo dnf install rpm-build desktop-file-utils systemd-rpm-macros
# With a version (e.g. from a release tag "v0.2.0"), the spec's Version is replaced for this build.
set -euo pipefail
cd "$(dirname "$0")/.."
command -v rpmbuild >/dev/null || { echo "needs rpmbuild: sudo dnf install rpm-build desktop-file-utils systemd-rpm-macros"; exit 1; }
VER=${1:-$(awk '/^Version:/{print $2}' packaging/book4e-settings.spec)}; VER=${VER#v}
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
mkdir -p "$T"/{SOURCES,SPECS,BUILD,RPMS,SRPMS} dist
sed "s/^Version:.*/Version:        $VER/" packaging/book4e-settings.spec > "$T/SPECS/book4e-settings.spec"
git ls-files -z --cached --others --exclude-standard | tar --null -T - -czf "$T/SOURCES/book4e-settings-$VER.tar.gz" \
	--transform "s|^|book4e-settings-$VER/|"
rpmbuild --define "_topdir $T" -ba "$T/SPECS/book4e-settings.spec"
cp "$T"/RPMS/noarch/*.rpm "$T"/SRPMS/*.rpm dist/
ls -la dist/
