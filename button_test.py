"""Check the Start and Hint push button modules without running the quiz.

Run on the Raspberry Pi:   python3 button_test.py
Press each button. You should see "START pressed" / "HINT pressed".
Press Ctrl+C to stop.

Wiring (pins 1-26 are used by the LCD):
  START module:  OUT -> pin 29 (GPIO5)   GND -> pin 30   VCC -> pin 32 (GPIO12)
  HINT  module:  OUT -> pin 31 (GPIO6)   GND -> pin 34   VCC -> pin 33 (GPIO13)
"""
from signal import pause
import time

from gpiozero import Button, DigitalInputDevice, DigitalOutputDevice

BUTTONS = {          # name: (OUT pin, VCC power pin)
    "START": (5, 12),
    "HINT": (6, 13),
}

devices = []
for name, (out_pin, power_pin) in BUTTONS.items():
    devices.append(DigitalOutputDevice(power_pin, initial_value=True))
time.sleep(0.1)

for name, (out_pin, power_pin) in BUTTONS.items():
    probe = DigitalInputDevice(out_pin, pull_up=False)
    time.sleep(0.05)
    resting_high = bool(probe.value)
    probe.close()
    pressed = "LOW" if resting_high else "HIGH"
    print(f"{name}: OUT on GPIO{out_pin} rests {'HIGH' if resting_high else 'LOW'}, "
          f"so a press should read {pressed}")
    button = Button(out_pin, pull_up=resting_high, bounce_time=0.08)
    button.when_pressed = lambda n=name: print(f"{n} pressed")
    button.when_released = lambda n=name: print(f"{n} released")
    devices.append(button)

print("Press the buttons (Ctrl+C to stop)...")
try:
    pause()
except KeyboardInterrupt:
    pass
