from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import os


def _default_data_dir() -> Path:
    repo_root = Path(__file__).resolve().parents[2]
    return repo_root / "data"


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
    paddle_gpio_pin: int = 17
    paddle_dah_gpio_pin: int = 22
    paddle_debounce_ms: int = 15
    oled_i2c_bus: int = 3
    oled_i2c_addr: int = 0x3C
    default_mode: str = "character"
    koch_level: int = 2
    max_retries: int = 3
    retry_delay_ms: int = 1500
    allowed_charset: str = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.,?/'!-()&:;=\"+@ "
    show_morse_hint: bool = True

    @classmethod
    def from_env(cls) -> TrainerConfig:
        data_dir = Path(os.getenv("MORSE_DATA_DIR", _default_data_dir()))
        db_path = Path(os.getenv("MORSE_DB_PATH", data_dir / "morse_trainer.db"))
        return cls(
            db_path=db_path,
            wpm=int(os.getenv("MORSE_WPM", "15")),
            farnsworth_wpm=int(os.getenv("MORSE_FARNSWORTH_WPM", "15")),
            tone_hz=int(os.getenv("MORSE_TONE_HZ", "650")),
            sample_rate=int(os.getenv("MORSE_SAMPLE_RATE", "48000")),
            audio_backend=os.getenv("MORSE_AUDIO_BACKEND", "mock").strip().lower(),
            alsa_device=os.getenv("MORSE_ALSA_DEVICE", "default").strip() or "default",
            display_backend=os.getenv("MORSE_DISPLAY_BACKEND", "mock"),
            paddle_backend=os.getenv("MORSE_PADDLE_BACKEND", "mock").strip().lower(),
            keyer_mode=os.getenv("MORSE_KEYER_MODE", "iambic_b").strip().lower(),
            paddle_gpio_pin=int(os.getenv("MORSE_PADDLE_GPIO_PIN", "17")),
            paddle_dah_gpio_pin=int(os.getenv("MORSE_PADDLE_DAH_GPIO_PIN", "22")),
            paddle_debounce_ms=int(os.getenv("MORSE_PADDLE_DEBOUNCE_MS", "15")),
            oled_i2c_bus=int(os.getenv("MORSE_OLED_I2C_BUS", "3")),
            oled_i2c_addr=int(os.getenv("MORSE_OLED_I2C_ADDR", "0x3c"), 0),
            default_mode=os.getenv("MORSE_DEFAULT_MODE", "character"),
            koch_level=int(os.getenv("MORSE_KOCH_LEVEL", "2")),
            max_retries=int(os.getenv("MORSE_MAX_RETRIES", "3")),
            retry_delay_ms=int(os.getenv("MORSE_RETRY_DELAY_MS", "1500")),
            show_morse_hint=os.getenv("MORSE_SHOW_MORSE_HINT", "1").strip().lower() not in {"0", "false", "no", "off"},
        )