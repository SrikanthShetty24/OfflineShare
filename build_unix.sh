#!/usr/bin/env bash
# Builds a one-file Offline Share app for THIS operating system (macOS or Linux).
# Needs Python 3 and internet once (to fetch PyInstaller). Output: dist/OfflineShare
set -e
cd "$(dirname "$0")"
python3 -m pip install --upgrade pyinstaller
python3 -m PyInstaller --noconfirm --clean --onefile --name OfflineShare --add-data "index.html:." launch.py
echo
echo "Done. Your app is: $(pwd)/dist/OfflineShare"
