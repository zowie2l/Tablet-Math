#!/bin/bash
# Run once on the Pi: starts Tablet Math automatically when the desktop starts.
DIR="$(cd "$(dirname "$0")" && pwd)"
chmod +x "$DIR/start_quiz.sh"
mkdir -p "$HOME/.config/autostart"
cat > "$HOME/.config/autostart/tablet-math.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Tablet Math
Exec=$DIR/start_quiz.sh
Icon=$DIR/../icons/icon-192.png
Terminal=false
DESKTOP
echo "Done. Tablet Math will update and start every time the Pi boots."
echo "To stop it starting automatically: rm ~/.config/autostart/tablet-math.desktop"
