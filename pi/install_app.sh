#!/bin/bash
# Run once on the Pi: puts a Tablet Math icon in the app menu (Education)
# and on the desktop. Tapping it gets the newest version from GitHub, then starts the quiz.
DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$DIR")"
chmod +x "$DIR/start_quiz.sh"
mkdir -p "$HOME/.local/share/applications"
TAGALOG="[Desktop Entry]
Type=Application
Name=Math Tablet (Tagalog)
Comment=Math quiz sa Tagalog
Exec=$DIR/start_quiz.sh mathtablet.py
Icon=$ROOT/icons/icon-192.png
Terminal=false
Categories=Education;Game;"
echo "$TAGALOG" > "$HOME/.local/share/applications/math-tablet-tagalog.desktop"
ENTRY="[Desktop Entry]
Type=Application
Name=Tablet Math
Comment=Maths quiz with handwriting
Exec=$DIR/start_quiz.sh
Icon=$ROOT/icons/icon-192.png
Terminal=false
Categories=Education;Game;"
echo "$ENTRY" > "$HOME/.local/share/applications/tablet-math.desktop"
if [ -d "$HOME/Desktop" ]; then
  echo "$ENTRY" > "$HOME/Desktop/tablet-math.desktop"
  chmod +x "$HOME/Desktop/tablet-math.desktop"
  # Trust it so the desktop doesn't ask every time (ignored if not supported).
  gio set "$HOME/Desktop/tablet-math.desktop" metadata::trusted true 2>/dev/null || true
  echo "$TAGALOG" > "$HOME/Desktop/math-tablet-tagalog.desktop"
  chmod +x "$HOME/Desktop/math-tablet-tagalog.desktop"
  gio set "$HOME/Desktop/math-tablet-tagalog.desktop" metadata::trusted true 2>/dev/null || true
fi
echo "Done. Tablet Math and Math Tablet (Tagalog) are in the menu (Education) and on the desktop."
