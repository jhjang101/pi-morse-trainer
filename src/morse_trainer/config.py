from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _default_data_dir() -> Path:
    return _repo_root() / "data"


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


@dataclass(slots=True)
class TrainerConfig:
    db_path: Path
    wpm: int = 15
    farnsworth_wpm: int = 15
    tone_hz: int = 650
    sample_rate: int = 48000
    audio_backend: str = "mock"
    alsa_device: str = "default"
    display_backend: str = "mock"
    paddle_backend: str = "mock"
    keyer_mode: str = "iambic_b"
    show_morse_hint: bool = True
    paddle_gpio_pin: int = 17
    paddle_dah_gpio_pin: int = 27
    paddle_debounce_ms: int = 15
    oled_i2c_bus: int = 1
    oled_i2c_addr: int = 0x3C
    oled_contrast: int = 80
    oled_idle_timeout_s: int = 60
    default_mode: str = "character"
    koch_level: int = 2
    max_retries: int = 3
    retry_delay_ms: int = 1500
    allowed_charset: str = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.,?/'!-()&:;=\"+@ "

    @classmethod
    def from_env(cls) -> TrainerConfig:
        _load_dotenv(_repo_root() / ".env")
        data_dir = Path(os.getenv("MORSE_DATA_DIR", str(_default_data_dir())))
        db_path = Path(os.getenv("MORSE_DB_PATH", str(data_dir / "morse_trainer.db")))
        d = cls(db_path=db_path)
        return cls(
            db_path=db_path,
            wpm=int(os.getenv("MORSE_WPM", str(d.wpm))),
            farnsworth_wpm=int(os.getenv("MORSE_FARNSWORTH_WPM", str(d.farnsworth_wpm))),
            tone_hz=int(os.getenv("MORSE_TONE_HZ", str(d.tone_hz))),
            sample_rate=int(os.getenv("MORSE_SAMPLE_RATE", str(d.sample_rate))),
            audio_backend=os.getenv("MORSE_AUDIO_BACKEND", d.audio_backend).strip().lower(),
            alsa_device=os.getenv("MORSE_ALSA_DEVICE", d.alsa_device).strip() or d.alsa_device,
            display_backend=os.getenv("MORSE_DISPLAY_BACKEND", d.display_backend).strip().lower(),
            paddle_backend=os.getenv("MORSE_PADDLE_BACKEND", d.paddle_backend).strip().lower(),
            keyer_mode=os.getenv("MORSE_KEYER_MODE", d.keyer_mode).strip().lower(),
            show_morse_hint=os.getenv("MORSE_SHOW_MORSE_HINT", "1" if d.show_morse_hint else "0").strip().lower()
            not in {"0", "false", "no", "off"},
            paddle_gpio_pin=int(os.getenv("MORSE_PADDLE_GPIO_PIN", str(d.paddle_gpio_pin))),
            paddle_dah_gpio_pin=int(os.getenv("MORSE_PADDLE_DAH_GPIO_PIN", str(d.paddle_dah_gpio_pin))),
            paddle_debounce_ms=int(os.getenv("MORSE_PADDLE_DEBOUNCE_MS", str(d.paddle_debounce_ms))),
            oled_i2c_bus=int(os.getenv("MORSE_OLED_I2C_BUS", str(d.oled_i2c_bus))),
            oled_i2c_addr=int(os.getenv("MORSE_OLED_I2C_ADDR", hex(d.oled_i2c_addr)), 0),
            oled_contrast=int(os.getenv("MORSE_OLED_CONTRAST", str(d.oled_contrast))),
            oled_idle_timeout_s=int(os.getenv("MORSE_OLED_IDLE_TIMEOUT_S", str(d.oled_idle_timeout_s))),
            default_mode=os.getenv("MORSE_DEFAULT_MODE", d.default_mode).strip().lower(),
            koch_level=int(os.getenv("MORSE_KOCH_LEVEL", str(d.koch_level))),
            max_retries=int(os.getenv("MORSE_MAX_RETRIES", str(d.max_retries))),
            retry_delay_ms=int(os.getenv("MORSE_RETRY_DELAY_MS", str(d.retry_delay_ms))),
        )