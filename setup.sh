#!/bin/sh
# Installs the two tools the researcher needs. Python 3.11 or later must be present.
set -e
need=""
command -v yt-dlp >/dev/null 2>&1 || need="$need yt-dlp"
command -v ffmpeg >/dev/null 2>&1 || need="$need ffmpeg"
if [ -z "$need" ]; then echo "yt-dlp and ffmpeg are present."; exit 0; fi
if command -v brew >/dev/null 2>&1; then brew install $need
else echo "Install these tools, then run this again:$need (macOS: install Homebrew from https://brew.sh first)"; exit 1; fi
