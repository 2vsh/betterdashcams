#!/bin/bash
# macOS: double-click this file in Finder to install betterdashcams.
# (First time: right-click > Open, because it was downloaded from the internet.)
cd "$(dirname "$0")" || exit 1
bash ./install.sh
echo
read -n 1 -s -r -p "  Press any key to close this window."
echo
