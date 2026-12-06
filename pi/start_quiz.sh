#!/bin/bash
# Tablet Math launcher for the Raspberry Pi.
# Gets the newest code from GitHub (when there is internet), then starts the quiz.
# With no internet it simply starts the copy that is already on the Pi.
cd "$(dirname "$0")/.." || exit 1

# Give Wi-Fi up to ~20 seconds to come up after boot.
for _ in $(seq 1 10); do
  getent hosts github.com >/dev/null && break
  sleep 2
done

if timeout 30 git fetch --quiet origin main; then
  if [ "$(git rev-parse HEAD)" != "$(git rev-parse origin/main)" ]; then
    echo "Updating Tablet Math to the newest version..."
    git reset --quiet --hard origin/main   # GitHub's version wins over local edits
  fi
else
  echo "No internet: starting the version already on this Pi."
fi

# Which quiz: Tab.py (default) or mathtablet.py (Tagalog), e.g. start_quiz.sh mathtablet.py
exec python3 "${1:-Tab.py}"
