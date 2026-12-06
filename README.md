# Tablet Math Quiz

A touchscreen maths quiz for kids, made for a Raspberry Pi with an IR touch frame
(it also runs on a Windows laptop for testing). Kids answer by writing with a finger,
pen or marker, and a friendly mascot called Zip reads the questions out loud.

## Features

- 10 mixed questions (+ − × ÷) that get harder: Easy, Medium, Hard, Very hard
- **Handwriting reader** built in (pure Python, no Tesseract): reads messy digits quickly
- **Live reading**: the "?" box shows what is being read while the child writes
- Write anywhere on the screen; the ink lands in the answer pad
- **Scribble to erase**: scratch back and forth over the writing to clear it
- Correct answers stay on the pad (faded) until scribbled away, like ink on the glass
- Broken marker strokes are joined automatically
- 3-2-1-Go countdown, and the question voice starts together with the question
- Quiz clock that pauses while answers are being read and checked
- Hints, rocket progress bar, confetti and a star rating at the end
- **Record board**: after the 10th question the player writes their name with a
  finger, one capital letter at a time, like the answers (or taps **ABC keys** for big
  letter keys, or uses a keyboard). If a letter is read wrong, tap one of the
  "Not right?" letters to swap it. On the pad you can also draw `_` for a space,
  a check mark to save, three dots `. . .` to skip, and scribble to delete. The fastest 10 are shown on the board.
  The last name is filled in already, so the same child just taps Save; typing
  a new letter replaces it
- Voice: espeak-ng on the Pi, the built-in Windows voice on a laptop
- Optional physical Start / Hint / Clear push buttons on the Pi's GPIO pins
- Two-finger swipe to clear (multi-touch frames), touchpad swipe or Delete key on a laptop

## mathtablet.py (Tagalog)

A second version of the quiz for Filipino kids. Same game as `Tab.py`, but:

- everything on screen and everything the voice says is in **Tagalog**
  ("Simula", "Tulong", "Tama ba?", "Ilan ang 8 dagdag 5?"),
- **easier hints**: the first press says how to start, the second shows the
  counting or the first step with real numbers ("Bilangin pataas: 9, 10, 11, 12, ?",
  "47 + 30 = 77. Ngayon, 77 + 8 = ?"); a wrong answer gets the easy hint straight away,
- **no name entry and no record board**.

Run it with `python mathtablet.py` (Windows) or `python3 mathtablet.py` (Pi).
The voice uses espeak-ng's Indonesian voice, which reads Tagalog well, and says the
numbers in Tagalog. On Windows install espeak-ng for this voice; without it the
built-in English voice is used and the Tagalog sounds odd.

## Get the app

- **Windows:** download `TabletMath.exe` from the
  [app release page](https://github.com/zowie2l/Tablet-Math/releases/tag/app) and
  double-click it. It is rebuilt by GitHub automatically every time `Tab.py` changes.
  If Windows says it protected your PC, click **More info → Run anyway** (the app is not signed).
- **Raspberry Pi:** `bash ~/Tablet-Math/pi/install_app.sh` puts a Tablet Math icon in
  the menu (Education) and on the desktop. It still updates itself from GitHub.
- **Phone / tablet:** open the web version (below) and choose **Install app**
  (Android, Chrome, Edge) or **Share → Add to Home Screen** (iPhone, iPad). It then
  opens full screen from its own icon and works with no internet.

Where records are kept: Windows `%APPDATA%\TabletMath\records.json`, Pi
`~/.local/share/tablet-math/records.json` (outside the code folder, so updates never
wipe them), web version in the browser on that device.

## Play it in a browser

`index.html` is a web version of the quiz: write answers with a finger, pen or mouse
on a phone, tablet or computer. Same handwriting reader, live reading, scribble to
erase, hints, timer and voice (the browser's own voice). It is one file with nothing
to install.

To put it online for free: on GitHub open **Settings → Pages**, set the source to
**Deploy from a branch**, choose `main` and `/ (root)`, and save. After a minute it
is live at `https://<your-username>.github.io/tablet-math/`.

## Files

| File | What it does |
|---|---|
| `Tab.py` | The quiz app (Raspberry Pi / Windows) |
| `mathtablet.py` | Tagalog version, easier hints, no record board |
| `index.html` | The quiz as a web page (GitHub Pages) |
| `manifest.webmanifest`, `sw.js`, `icons/` | Make the web page installable and work offline |
| `.github/workflows/windows-app.yml` | Builds `TabletMath.exe` on GitHub |
| `pi/install_app.sh` | Menu and desktop icon on the Pi |
| `button_test.py` | Checks the GPIO push buttons |
| `touch_calibrate.py`, `touch_check.py`, `touch_probe.py` | Touchscreen calibration and checks on the Pi |
| `touch_test_win.py` | Windows: shows exactly what the IR touch frame sends |

## Run it

**Raspberry Pi**

```
sudo apt install python3-tk espeak-ng alsa-utils python3-gpiozero python3-lgpio python3-evdev
python3 Tab.py
```

**Auto-update and auto-start on the Pi** (gets the newest code from GitHub at every boot)

```
git clone https://github.com/zowie2l/Tablet-Math.git ~/Tablet-Math
bash ~/Tablet-Math/pi/install_autostart.sh
```

After that, push changes to GitHub and simply restart the Pi (or run
`~/Tablet-Math/pi/start_quiz.sh`). With no internet it starts the copy it already has.

**Windows laptop**

```
python Tab.py
```

## Controls

- Write the answer, then tap **Check** (or press Enter). You can also type digits.
- **Hint** gives a bigger clue each time. **Clear**, a scribble, or Delete clears the pad.
- Keyboard: S = start, H = hint, Q = quit, Esc = leave full screen.
  On the name screen every key types a letter; Enter saves.

## Push button wiring (optional)

| Button | OUT | GND | VCC |
|---|---|---|---|
| Start | pin 29 (GPIO5) | pin 30 | pin 32 (GPIO12) |
| Hint | pin 31 (GPIO6) | pin 34 | pin 33 (GPIO13) |
| Clear | pin 37 (GPIO26) | pin 39 | pin 35 (GPIO19) |

For the Clear button set `CLEAR_PIN = 26` and `CLEAR_POWER_PIN = 19` near the top of `Tab.py`.
Other settings (scribble sensitivity, stroke joining, keeping correct answers) are
also at the top of `Tab.py`.
