# Pi Morse Trainer

A standalone Morse code shadowing trainer built on a Raspberry Pi Zero 2 W. 
It displays a target character, word, or sentence on an OLED screen, plays its Morse code audio, and listens as you key it back on a paddle or straight key - advance to next target when you get it right and replaying when you miss.

## Features

- **Shadowing loop:** Plays a prompt, listens for your keyed response, and scores it automatically (retries on miss, advances on match or after max retries).
- **Paddle & straight key support:** Choose between Iambic Mode B (default), Iambic Mode A, or Straight Key, with live sidetone as you key.
- **Hands-free control:** Wake on tap. Hold both paddles for 2 seconds to start or stop a session.
- **Barge-in keying:** Start keying before playback finishes without clipping your first dit or dah.
- **128×64 OLED display:** Shows the prompt, target and live-keyed dits/dahs, round feedback, and sleep mode.
- **FastAPI WebUI:** Start/stop sessions, practice single rounds, view accuracy stats, adjust speed/tone/keyer settings, and upload custom `.txt` word or sentence lists.
- **Training modes:** Koch character progression (levels 2–40), built-in word and sentence banks, Farnsworth spacing, and custom uploaded lists.
- **Supported characters:** `A–Z`, `0–9`, and standard punctuation (`. , ? / ' ! - ( ) & : ; = + " @`).

## Materials

- **Compute:** Raspberry Pi Zero 2 W (with header)
- **Display:** 2.42" SSD1309 128×64 OLED (4-pin I2C)
- **Audio:** Mini USB Stereo Speaker (with micro-USB OTG adapter)
- **Key input:** Panel-mount 3.5mm TRS jack
- **Key:** CW Dual-Paddle Key (or any straight key using a 3.5mm plug)
- **Enclosure:** 3D-printed case (`.step` files included in `enclosure/`)

## Wiring

### OLED (2.42" SSD1309, I2C)

| OLED Pin | Raspberry Pi Pin | Function |
| :--- | :--- | :--- |
| VCC | Pin 1 | 3.3V |
| GND | Pin 6 | GND |
| SDA | Pin 3 | GPIO2 (I2C1 SDA) |
| SCL | Pin 5 | GPIO3 (I2C1 SCL) |

### Key Input (3.5mm TRS Jack)

| Jack Contact | Raspberry Pi Pin | Function |
| :--- | :--- | :--- |
| Tip | Pin 11 | GPIO17 (Dit / Straight Key) |
| Ring | Pin 13 | GPIO27 (Dah) |
| Sleeve | Pin 9 | GND |

### Audio

- Connect the **Mini USB Stereo Speaker** to the Pi Zero 2 W's micro-USB data port using a micro-USB OTG adapter.

> **Notes:**
> - Internal pull-ups are enabled on GPIO17 and GPIO27 (active-low to GND).
> - In **Straight Key** mode, Ring (GPIO27) is ignored, so a mono TS plug works safely.
> - To use different GPIO pins or a different I2C bus (e.g., software I2C), override `MORSE_OLED_I2C_BUS`, `MORSE_PADDLE_GPIO_PIN`, and `MORSE_PADDLE_DAH_GPIO_PIN` in `.env`.

## Enclosure (3D Print)

CAD files are included in `enclosure/` in `.step` format.

- `enclosure/morse-rpiz2w-top.step` — Top housing with angled OLED bezel and side 3.5mm TRS jack cutout
- `enclosure/morse-rpiz2w-bottom.step` — Bottom base housing
- `enclosure/morse-stripx2.step` — Mounting strips (print 2)

## Installation (Raspberry Pi)

Requires Python 3.13+ and [`uv`](https://docs.astral.sh/uv/).

### 1. Enable I2C and install system packages

Enable I2C via `sudo raspi-config` (**Interface Options → I2C → Enable**), then verify the OLED responds at `0x3c`:
```bash
sudo i2cdetect -y 1
```

Install the required native dependencies:
```bash
sudo apt update
sudo apt install -y libportaudio2 swig liblgpio-dev python3-dev
```

### 2. Clone and set up the project

```bash
git clone https://github.com/jhjang101/pi-morse-trainer.git
cd pi-morse-trainer
uv sync --extra pi
cp .env.example .env
```

Review `.env` if you need to change audio device, I2C bus/address, or GPIO pins.

### 3. Run manually

```bash
uv run uvicorn morse_trainer.app:app --host 0.0.0.0 --port 8000 --timeout-graceful-shutdown 1
```

Open `http://<pi-ip>:8000` in a browser on the same network.

### 4. Auto-start on boot (optional, `systemd`)

First find the uvicorn binary path inside your virtual environment:

```bash
uv run which uvicorn
```

Create `/etc/systemd/system/pi-morse-trainer.service` (replace `<user>`, `WorkingDirectory`, and `ExecStart` with your actual user and paths):
```ini
[Unit]
Description=Pi Morse Code Trainer
After=local-fs.target sound.target network.target

[Service]
Type=simple
User=<user>
SupplementaryGroups=audio gpio i2c
WorkingDirectory=/home/<user>/pi-morse-trainer
ExecStart=/path/to/venv/bin/uvicorn morse_trainer.app:app --host 0.0.0.0 --port 8000 --timeout-graceful-shutdown 1
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
```

Enable and start the service:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now pi-morse-trainer.service
sudo systemctl status pi-morse-trainer.service
```

## How to Use

### Paddle & Key Controls

- **Wake OLED:** Tab paddle to wake the screen from sleep. 
- **Start / Stop session:** Hold both paddles together for **2 seconds** and release (Iambic A/B modes).
- **Barge-in:** Start keying at any time during prompt playback—playback stops immediately without clipping your first dit or dah.
- **Auto-submit:** Pause briefly after your last element to submit automatically:
- **Retries:** On an incorrect attempt, the same item replays until `Max Retries` is reached, then the trainer advances to the next item.

### Web UI (`http://<pi-ip>:8000`)

- **Session controls:** Start/Stop a continuous shadowing session, run a Single Round, Replay the current prompt, or submit a typed/Morse response manually.
- **Settings:**
  - **Mode:** `character`, `word`, or `sentence`.
  - **Keyer Mode:** `Iambic B` (default), `Iambic A`, or `Straight Key`.
  - **WPM / Farnsworth WPM:** Character speed (dits/dahs) and effective spacing speed between letters/words in word and sentence modes.
  - **Tone Hz:** Sidetone and playback pitch (`200–1500` Hz).
  - **Koch Level:** `2–40` (controls how many characters from Koch order are included in `character` mode).
  - **Max Retries:** Attempts allowed before advancing (`1–10`).
  - **Active List:** Built-in default bank or any uploaded custom list.
  - **Show Morse Hint:** Toggles the target dit/dah bar during `SHADOW NOW` on the OLED.
- **Custom `.txt` lists:** Upload plain-text files (one character, word, or sentence per line) as `character`, `word`, or `sentence`. Selecting a custom list automatically locks **Mode** to that list's type so letter/word spacing matches.

### OLED Display (128×64)

- **`SLEEP`:** Enter sleep mode after `MORSE_OLED_IDLE_TIMEOUT_S`
- **`READY`:** Shows current mode, WPM, and start hint.
- **`PLAY`:** Displays target text, its Morse pattern, and WPM while playing audio.
- **`SHADOW NOW`:** Displays target text, optional target dit/dah row (controlled by **Show Morse Hint**), live-keyed dit/dah row directly underneath, and retry count.
- **`OK` / `RETRY`:** Displays `Target:` and `Keyed:` briefly before moving on.

### Supported Characters

- **Letters:** `A–Z`
- **Digits:** `0–9`
- **Punctuation:** `. , ? / ' ! - ( ) & : ; = + " @`

### Key Environment Variables (`.env`)

Copy `.env.example` to `.env` for Raspberry Pi defaults. (When unset, `config.py` falls back to `mock` backends so the app can run without Pi hardware.)

| Variable                    | `.env.example` | Description                                      |
| :-------------------------- | :------------- | :----------------------------------------------- |
| `MORSE_AUDIO_BACKEND`       | `sounddevice`  | Audio backend (`sounddevice`, `alsa`, or `mock`) |
| `MORSE_DISPLAY_BACKEND`     | `ssd1309`      | Display backend (`ssd1309`, `noop`, or `mock`)   |
| `MORSE_PADDLE_BACKEND`      | `gpio`         | Paddle backend (`gpio` or `mock`)                |
| `MORSE_OLED_I2C_BUS`        | `1`            | I2C bus number for SSD1309 OLED                  |
| `MORSE_OLED_I2C_ADDR`       | `0x3c`         | I2C address for SSD1309 OLED                     |
| `MORSE_PADDLE_GPIO_PIN`     | `17`           | BCM GPIO pin for Tip (Dit / Straight Key)        |
| `MORSE_PADDLE_DAH_GPIO_PIN` | `27`           | BCM GPIO pin for Ring (Dah)                      |
| `MORSE_PADDLE_DEBOUNCE_MS`  | `15`           | Software debounce window in milliseconds         |
| `MORSE_ALSA_DEVICE`         | `default`      | Audio output device name or index                |
| `MORSE_RETRY_DELAY_MS`      | `1500`         | Pause after `OK`/`RETRY` before next round (ms)  |

## How to Update

### On the Raspberry Pi

```bash
cd ~/pi-morse-trainer
git checkout -- uv.lock
git pull
uv sync --extra pi
sudo systemctl restart pi-morse-trainer
```

To check logs after restarting:
```bash
journalctl -u pi-morse-trainer -f
```

