from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
import asyncio
import math
import struct
import subprocess
import tempfile
import time

from .config import TrainerConfig
from .morse import MORSE_TABLE, farnsworth_timings_ms


@dataclass(slots=True)
class DisplayFrame:
    line1: str
    line2: str
    line3: str = ""
    line4: str = ""


class AudioBackend(Protocol):
    async def play_morse(self, text: str, *, wpm: int, farnsworth_wpm: int, tone_hz: int) -> None: ...
    def close(self) -> None: ...


class DisplayBackend(Protocol):
    def show(self, frame: DisplayFrame) -> None: ...
    def clear(self) -> None: ...
    def close(self) -> None: ...


class PaddleBackend(Protocol):
    async def wait_for_keying(self, timeout_s: float = 20.0) -> str: ...
    def close(self) -> None: ...


class MockAudioBackend:
    def __init__(self) -> None:
        self.played: list[tuple[str, int, int, int]] = []

    async def play_morse(self, text: str, *, wpm: int, farnsworth_wpm: int, tone_hz: int) -> None:
        self.played.append((text, wpm, farnsworth_wpm, tone_hz))
        await asyncio.sleep(0)

    def close(self) -> None:
        pass


class AlsaAudioBackend:
    def __init__(self, sample_rate: int = 48000, device: str = "default") -> None:
        self.sample_rate = sample_rate
        self.device = device or "default"

    def _synthesize_wav(self, text: str, *, wpm: int, farnsworth_wpm: int, tone_hz: int) -> bytes:
        timings = farnsworth_timings_ms(wpm, farnsworth_wpm)
        dit_s = timings["dit"] / 1000.0
        dah_s = timings["dah"] / 1000.0
        intra_s = timings["intra_gap"] / 1000.0
        char_s = timings["char_gap"] / 1000.0
        word_s = timings["word_gap"] / 1000.0
        ramp_s = min(0.005, dit_s * 0.2)

        samples: list[float] = []
        phase = 0.0
        sr = self.sample_rate

        def add_tone(duration_s: float) -> None:
            nonlocal phase
            n = max(1, int(sr * duration_s))
            ramp_n = min(n // 2, int(sr * ramp_s))
            for i in range(n):
                env = 1.0
                if ramp_n > 0:
                    if i < ramp_n:
                        env = i / ramp_n
                    elif i >= n - ramp_n:
                        env = (n - i) / ramp_n
                sample = math.sin(phase) * env * 0.35
                samples.append(sample)
                phase += 2.0 * math.pi * tone_hz / sr

        def add_silence(duration_s: float) -> None:
            n = max(1, int(sr * duration_s))
            samples.extend([0.0] * n)

        words = [w for w in text.upper().split(" ") if w]
        for wi, word in enumerate(words):
            for ci, ch in enumerate(word):
                code = MORSE_TABLE.get(ch)
                if not code:
                    continue
                for ei, elem in enumerate(code):
                    add_tone(dit_s if elem == "." else dah_s)
                    if ei + 1 < len(code):
                        add_silence(intra_s)
                if ci + 1 < len(word):
                    add_silence(char_s)
            if wi + 1 < len(words):
                add_silence(word_s)

        pcm = bytearray()
        for s in samples:
            val = max(-32767, min(32767, int(s * 32767)))
            pcm.extend(struct.pack("<h", val))

        data_size = len(pcm)
        header = struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            36 + data_size,
            b"WAVE",
            b"fmt ",
            16,
            1,
            1,
            sr,
            sr * 2,
            2,
            16,
            b"data",
            data_size,
        )
        return bytes(header + pcm)

    async def play_morse(self, text: str, *, wpm: int, farnsworth_wpm: int, tone_hz: int) -> None:
        wav_bytes = self._synthesize_wav(text, wpm=wpm, farnsworth_wpm=farnsworth_wpm, tone_hz=tone_hz)
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=True) as tmp:
            tmp.write(wav_bytes)
            tmp.flush()
            proc = await asyncio.create_subprocess_exec(
                "aplay",
                "-q",
                "-D",
                self.device,
                tmp.name,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await proc.communicate()

    def close(self) -> None:
        try:
            subprocess.run(["true"], check=False)
        except Exception:
            pass


class MockDisplayBackend:
    def __init__(self) -> None:
        self.frames: list[DisplayFrame] = []

    def show(self, frame: DisplayFrame) -> None:
        self.frames.append(frame)

    def clear(self) -> None:
        self.frames.append(DisplayFrame(line1="", line2=""))

    def close(self) -> None:
        pass


class NoopDisplayBackend:
    def show(self, frame: DisplayFrame) -> None:
        pass

    def clear(self) -> None:
        pass

    def close(self) -> None:
        pass


class MockPaddleBackend:
    def __init__(self, scripted_inputs: list[str] | None = None) -> None:
        self._queue: list[str] = list(scripted_inputs or [])

    def enqueue(self, text: str) -> None:
        self._queue.append(text)

    async def wait_for_keying(self, timeout_s: float = 20.0) -> str:
        if self._queue:
            return self._queue.pop(0)
        await asyncio.sleep(min(timeout_s, 0.05))
        return ""

    def close(self) -> None:
        pass


class GpioStraightKeyBackend:
    """Single-pin active-low straight key using gpiozero callbacks."""

    def __init__(self, pin: int = 17, debounce_ms: int = 15, dit_threshold_s: float = 0.14) -> None:
        try:
            from gpiozero import Button  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "gpiozero is required for MORSE_PADDLE_BACKEND=gpio"
            ) from exc

        self.pin = pin
        self.debounce_s = max(debounce_ms, 0) / 1000.0
        self.dit_threshold_s = dit_threshold_s
        self._loop: asyncio.AbstractEventLoop | None = None
        self._events: asyncio.Queue[tuple[str, float]] = asyncio.Queue()
        self._down_at: float | None = None
        self._button = Button(pin, pull_up=True, bounce_time=self.debounce_s or None)
        self._button.when_pressed = self._on_press
        self._button.when_released = self._on_release

    def _push_event(self, kind: str, ts: float) -> None:
        self._events.put_nowait((kind, ts))

    def _on_press(self) -> None:
        ts = time.monotonic()
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._push_event, "down", ts)

    def _on_release(self) -> None:
        ts = time.monotonic()
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._push_event, "up", ts)

    async def wait_for_keying(self, timeout_s: float = 20.0) -> str:
        self._loop = asyncio.get_running_loop()
        deadline = time.monotonic() + timeout_s
        tokens: list[str] = []
        last_up: float | None = None

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            idle_limit = 1.2 if tokens and self._down_at is None else remaining
            try:
                kind, ts = await asyncio.wait_for(self._events.get(), timeout=min(remaining, idle_limit))
            except TimeoutError:
                if tokens and self._down_at is None:
                    break
                continue

            if kind == "down":
                if last_up is not None and tokens:
                    gap = ts - last_up
                    if gap >= self.dit_threshold_s * 5.0:
                        tokens.append(" / ")
                    elif gap >= self.dit_threshold_s * 2.2:
                        tokens.append(" ")
                self._down_at = ts
            elif kind == "up" and self._down_at is not None:
                dur = ts - self._down_at
                self._down_at = None
                tokens.append("." if dur < self.dit_threshold_s else "-")
                last_up = ts

        return "".join(tokens).strip()

    def close(self) -> None:
        self._button.close()


@dataclass(slots=True)
class BackendBundle:
    audio: AudioBackend
    display: DisplayBackend
    paddle: PaddleBackend

    def close(self) -> None:
        self.audio.close()
        self.display.close()
        self.paddle.close()


def build_backends(config: TrainerConfig) -> BackendBundle:
    audio_mode = config.audio_backend.lower()
    if audio_mode == "alsa":
        audio: AudioBackend = AlsaAudioBackend(
            sample_rate=config.sample_rate,
            device=config.alsa_device,
        )
    else:
        audio = MockAudioBackend()

    display_mode = config.display_backend.lower()
    if display_mode in {"noop", "none", "ssd1309_disabled"}:
        display: DisplayBackend = NoopDisplayBackend()
    else:
        display = MockDisplayBackend()

    paddle_mode = config.paddle_backend.lower()
    if paddle_mode == "gpio":
        paddle: PaddleBackend = GpioStraightKeyBackend(
            pin=config.paddle_gpio_pin,
            debounce_ms=config.paddle_debounce_ms,
        )
    else:
        paddle = MockPaddleBackend()

    return BackendBundle(audio=audio, display=display, paddle=paddle)
