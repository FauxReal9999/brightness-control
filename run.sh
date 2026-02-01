#!/bin/bash
# Launch Brightness Control App

DIR="$(cd "$(dirname "$0")" && pwd)"
"$DIR/venv/bin/python3" "$DIR/brightness_app.py"
