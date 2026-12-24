#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
root="$PWD"
app="$root/TG Scope.app"
bundle_id=io.github.nikita-quartz.TGScope
if [[ ! -x .venv/bin/python ]]; then
    echo 'Выполни uv sync --locked --extra broker --python 3.12' >&2
    exit 1
fi
if [[ -e "$app" ]] && { [[ -L "$app" ]] || [[ "$(plutil -extract CFBundleIdentifier raw "$app/Contents/Info.plist")" != "$bundle_id" ]]; }; then
    echo 'Путь TG Scope.app уже занят другим приложением' >&2
    exit 1
fi
if [[ -z "${DEVELOPER_DIR:-}" && -x /Library/Developer/CommandLineTools/usr/bin/swiftc ]]; then
    export DEVELOPER_DIR=/Library/Developer/CommandLineTools
fi
sdk="$(xcrun --sdk macosx --show-sdk-path)"
work="$(mktemp -d "${TMPDIR:-/tmp}/tg-scope.XXXXXXXX")"
trap 'rm -rf "$work"' EXIT
contents="$work/TG Scope.app/Contents"
mkdir -p "$contents/MacOS" "$contents/Resources" "$work/AppIcon.iconset"
.venv/bin/python -I - "$contents/Info.plist" "$bundle_id" <<'PY'
import plistlib
import sys
import tomllib
from pathlib import Path

import tg_scope

root = Path.cwd()
if not Path(tg_scope.__file__).resolve().is_relative_to(root / "src"):
    sys.exit("Подготовь окружение через uv sync в папке проекта")
info = {
    "CFBundleName": "TG Scope",
    "CFBundleIdentifier": sys.argv[2],
    "CFBundleExecutable": "TGScope",
    "CFBundleIconFile": "AppIcon",
    "CFBundlePackageType": "APPL",
    "CFBundleVersion": "1",
    "CFBundleShortVersionString": tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"],
    "LSMinimumSystemVersion": "13.0",
    "LSUIElement": True,
    "LSMultipleInstancesProhibited": True,
    "NSHighResolutionCapable": True,
    "NSDocumentsFolderUsageDescription": "TG Scope запускает локальную службу из папки проекта",
    "TGScopeRoot": str(root),
}
Path(sys.argv[1]).write_bytes(plistlib.dumps(info))
PY
plutil -lint "$contents/Info.plist"
cache="${TG_SCOPE_BUILD_CACHE:-$work/cache}"
xcrun swiftc -module-cache-path "$cache" -swift-version 5 -sdk "$sdk" -target "$(uname -m)-apple-macos13.0" -O \
    -framework AppKit deploy/macos/TGScope.swift -o "$contents/MacOS/TGScope"
xcrun swift -module-cache-path "$cache" -sdk "$sdk" deploy/macos/Icon.swift "$work/AppIcon.iconset"
iconutil -c icns "$work/AppIcon.iconset" -o "$contents/Resources/AppIcon.icns"
codesign --force --sign - "$work/TG Scope.app"
codesign --verify --strict "$work/TG Scope.app"
ditto "$work/TG Scope.app" "$app"
codesign --verify --strict "$app"
echo "Готово  $app"
