from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol
import asyncio
import math
import struct
import tempfile
import threading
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
    def set_tone(self, active: bool, *, tone_hz: int | None = None) -> None: ...
    def close(self) -> None: ...


class DisplayBackend(Protocol):
    def show(self, frame: DisplayFrame) -> None: ...
    def clear(self) -> None: ...
    def close(self) -> None: ...


class PaddleBackend(Protocol):
    async def wait_for_keying(
        self,
        timeout_s: float = 20.0,
        *,
        wpm: int = 15,
        mode: str = "character",
        keyer_mode: str = "iambic_b",
        tone_hz: int = 650,
        on_progress: Callable[[str], None] | None = None,
    ) -> str: ...
    def drain(self) -> None: ...
    def close(self) -> None: ...


class MockAudioBackend:
    def __init__(self) -> None:
        self.played: list[tuple[str, int, int, int]] = []
        self.tone_active: bool = False

    async def play_morse(self, text: str, *, wpm: int, farnsworth_wpm: int, tone_hz: int) -> None:
        self.played.append((text, wpm, farnsworth_wpm, tone_hz))
        await asyncio.sleep(0)

    def set_tone(self, active: bool, *, tone_hz: int | None = None) -> None:
        self.tone_active = active

    def close(self) -> None:
        self.tone_active = False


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

    def set_tone(self, active: bool, *, tone_hz: int | None = None) -> None:
        pass

    def close(self) -> None:
        pass

class SoundDeviceAudioBackend:
    """Continuous low-latency sine sidetone & Morse playback via PortAudio (no numpy)."""

    def __init__(self, sample_rate: int = 48000, device: str = "default", blocksize: int = 512) -> None:
        try:
            import sounddevice as sd  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("sounddevice is required for MORSE_AUDIO_BACKEND=sounddevice") from exc

        self.sample_rate = sample_rate
        self._phase = 0.0
        self._env = 0.0
        self._target_amp = 0.0
        self._tone_hz = 650
        self._ramp_step = 1.0 / max(1, int(sample_rate * 0.004))
        self._buf = bytearray(blocksize * 2)

        dev: int | str | None = None
        if device and device != "default":
            dev = int(device) if device.isdigit() else device

        self._stream = sd.RawOutputStream(
            samplerate=sample_rate,
            blocksize=blocksize,
            channels=1,
            dtype="int16",
            device=dev,
            callback=self._callback,
        )
        self._stream.start()

    def _callback(self, outdata, frames: int, _time_info, _status) -> None:
        needed = frames * 2
        if len(self._buf) != needed:
            self._buf = bytearray(needed)
        buf = self._buf
        phase = self._phase
        env = self._env
        target = self._target_amp
        step = self._ramp_step
        phase_inc = (2.0 * math.pi * self._tone_hz) / self.sample_rate
        two_pi = 2.0 * math.pi
        pack = struct.pack_into

        for i in range(frames):
            if env < target:
                env = min(target, env + step)
            elif env > target:
                env = max(target, env - step)

            if env > 0.0:
                val = int(math.sin(phase) * env * 0.35 * 32767)
                phase += phase_inc
                if phase >= two_pi:
                    phase -= two_pi
            else:
                val = 0

            pack("<h", buf, i * 2, val)

        self._phase = phase
        self._env = env
        outdata[:] = buf

    def set_tone(self, active: bool, *, tone_hz: int | None = None) -> None:
        if tone_hz is not None:
            self._tone_hz = tone_hz
        self._target_amp = 1.0 if active else 0.0

    async def play_morse(self, text: str, *, wpm: int, farnsworth_wpm: int, tone_hz: int) -> None:
        timings = farnsworth_timings_ms(wpm, farnsworth_wpm)
        dit_s = timings["dit"] / 1000.0
        dah_s = timings["dah"] / 1000.0
        intra_s = timings["intra_gap"] / 1000.0
        char_s = timings["char_gap"] / 1000.0
        word_s = timings["word_gap"] / 1000.0

        deadline = time.monotonic()

        async def wait_for(duration_s: float) -> None:
            nonlocal deadline
            deadline += duration_s
            remaining = deadline - time.monotonic()
            if remaining > 0:
                await asyncio.sleep(remaining)

        words = [w for w in text.upper().split(" ") if w]
        try:
            for wi, word in enumerate(words):
                for ci, ch in enumerate(word):
                    code = MORSE_TABLE.get(ch)
                    if not code:
                        continue
                    for ei, elem in enumerate(code):
                        self.set_tone(True, tone_hz=tone_hz)
                        await wait_for(dit_s if elem == "." else dah_s)
                        self.set_tone(False)
                        if ei + 1 < len(code):
                            await wait_for(intra_s)
                    if ci + 1 < len(word):
                        await wait_for(char_s)
                if wi + 1 < len(words):
                    await wait_for(word_s)
        finally:
            self.set_tone(False)

    def close(self) -> None:
        self.set_tone(False)
        try:
            self._stream.stop()
            self._stream.close()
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

class Ssd1309DisplayBackend:
    """128x64 I2C SSD1309 OLED backend using luma.oled."""

    def __init__(self, bus: int = 3, addr: int = 0x3C) -> None:
        try:
            from luma.core.interface.serial import i2c  # type: ignore[import-not-found]
            from luma.oled.device import ssd1309  # type: ignore[import-not-found]
            from PIL import ImageFont  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("luma.oled is required for MORSE_DISPLAY_BACKEND=ssd1309") from exc

        serial = i2c(port=bus, address=addr)
        self._device = ssd1309(serial, width=128, height=64)
        self._font_sm = ImageFont.load_default(size=9)
        self._font_md = ImageFont.load_default(size=10)
        self._font_lg = ImageFont.load_default(size=12)

    @staticmethod
    def _is_morse_line(text: str) -> bool:
        stripped = text.strip()
        return bool(stripped) and all(ch in ".- /" for ch in stripped)

    @staticmethod
    def _morse_segments(text: str) -> list[tuple[int, bool]]:
        segments: list[tuple[int, bool]] = []
        for ch in text:
            if ch == ".":
                if segments and segments[-1][1]:
                    segments.append((3, False))
                segments.append((3, True))
            elif ch == "-":
                if segments and segments[-1][1]:
                    segments.append((3, False))
                segments.append((9, True))
            elif ch == "/":
                if segments and not segments[-1][1]:
                    segments[-1] = (10, False)
                elif segments:
                    segments.append((10, False))
            elif ch == " ":
                if segments and segments[-1][1]:
                    segments.append((6, False))
        return segments

    def _draw_morse(self, draw, text: str, y: int) -> None:
        segments = self._morse_segments(text)
        total_w = sum(width for width, _ in segments)
        x = 128 - total_w if total_w > 128 else 0
        for width, is_mark in segments:
            if is_mark and x + width > 0 and x < 128:
                draw.rectangle((x, y, x + width - 1, y + 2), fill="white")
            x += width

    def show(self, frame: DisplayFrame) -> None:
        from luma.core.render import canvas  # type: ignore[import-not-found]

        line2_font = self._font_md if len(frame.line2) > 14 else self._font_lg
        with canvas(self._device) as draw:
            draw.fontmode = "1"
            draw.text((0, 0), frame.line1, fill="white", font=self._font_md)
            draw.text((0, 14), frame.line2, fill="white", font=line2_font)
            if frame.line3:
                if self._is_morse_line(frame.line3):
                    self._draw_morse(draw, frame.line3, y=37)
                else:
                    draw.text((0, 34), frame.line3, fill="white", font=self._font_md)
            if frame.line4:
                draw.text((0, 51), frame.line4, fill="white", font=self._font_sm)

    def clear(self) -> None:
        self._device.clear()

    def close(self) -> None:
        try:
            self._device.cleanup()
        except Exception:
            pass

class MockPaddleBackend:
    def __init__(self, scripted_inputs: list[str] | None = None) -> None:
        self._queue: list[str] = list(scripted_inputs or [])

    def enqueue(self, text: str) -> None:
        self._queue.append(text)

    def drain(self) -> None:
        pass

    async def wait_for_keying(
        self,
        timeout_s: float = 20.0,
        *,
        wpm: int = 15,
        mode: str = "character",
        keyer_mode: str = "iambic_b",
        tone_hz: int = 650,
        on_progress: Callable[[str], None] | None = None,
    ) -> str:
        if self._queue:
            item = self._queue.pop(0)
            if on_progress is not None:
                on_progress(item)
            await asyncio.sleep(0)
            return item
        await asyncio.sleep(min(timeout_s, 0.05))
        return ""

    def close(self) -> None:
        pass


class _DebouncedInput:
    __slots__ = ("debounce_s", "stable", "_candidate", "_changed_at")

    def __init__(self, debounce_s: float) -> None:
        self.debounce_s = debounce_s
        self.stable = False
        self._candidate = False
        self._changed_at = 0.0

    def reset(self, value: bool, now: float) -> None:
        self.stable = value
        self._candidate = value
        self._changed_at = now

    def update(self, raw: bool, now: float) -> bool:
        if self.debounce_s <= 0.0:
            self.stable = raw
            return raw
        if raw != self._candidate:
            self._candidate = raw
            self._changed_at = now
        elif raw != self.stable and (now - self._changed_at) >= self.debounce_s:
            self.stable = raw
        return self.stable


class GpioKeyerBackend:
    """Dual-paddle (Iambic A/B) and Straight Key backend using gpiozero DigitalInputDevice."""

    def __init__(
        self,
        *,
        dit_pin: int = 17,
        dah_pin: int = 27,
        debounce_ms: int = 15,
        audio: AudioBackend,
    ) -> None:
        try:
            from gpiozero import DigitalInputDevice  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("gpiozero is required for MORSE_PADDLE_BACKEND=gpio") from exc

        self.dit_pin = dit_pin
        self.dah_pin = dah_pin
        self.debounce_s = max(debounce_ms, 0) / 1000.0
        self._audio = audio
        self._dit_dev = DigitalInputDevice(dit_pin, pull_up=True)
        self._dah_dev = DigitalInputDevice(dah_pin, pull_up=True)

    def drain(self) -> None:
        pass

    def _poll_keying(
        self,
        stop_event: threading.Event,
        *,
        timeout_s: float,
        wpm: int,
        mode: str,
        keyer_mode: str,
        tone_hz: int,
        on_progress: Callable[[str], None] | None,
    ) -> str:
        dit_s = 1.2 / max(5, wpm)
        dah_s = 3.0 * dit_s
        intra_gap_s = dit_s
        char_gap_s = 2.2 * dit_s
        word_gap_s = 5.0 * dit_s
        straight_cutoff_s = 2.0 * dit_s

        if mode == "character":
            auto_submit_s = max(0.65, 6.0 * dit_s)
        elif mode == "word":
            auto_submit_s = max(1.2, 10.0 * dit_s)
        else:
            auto_submit_s = max(1.5, 12.0 * dit_s)

        is_straight = keyer_mode == "straight"
        deadline = time.monotonic() + timeout_s

        # Wait until paddles are released before accepting new keying.
        while not stop_event.is_set() and time.monotonic() < deadline:
            dit_raw = bool(self._dit_dev.is_active)
            dah_raw = False if is_straight else bool(self._dah_dev.is_active)
            if not dit_raw and not dah_raw:
                break
            time.sleep(0.002)

        now = time.monotonic()
        dit_db = _DebouncedInput(self.debounce_s)
        dah_db = _DebouncedInput(self.debounce_s)
        dit_db.reset(False, now)
        dah_db.reset(False, now)

        tokens: list[str] = []
        last_up: float | None = None

        def append_gap(ts: float) -> None:
            if tokens and mode != "character" and last_up is not None:
                gap = ts - last_up
                if gap >= word_gap_s:
                    tokens.append(" / ")
                elif gap >= char_gap_s:
                    tokens.append(" ")

        def emit() -> None:
            if on_progress is not None:
                on_progress("".join(tokens))

        try:
            if is_straight:
                down_at: float | None = None
                while not stop_event.is_set():
                    now = time.monotonic()
                    if now >= deadline:
                        break
                    dit_down = dit_db.update(bool(self._dit_dev.is_active), now)

                    if down_at is None:
                        if dit_down:
                            append_gap(now)
                            down_at = now
                            self._audio.set_tone(True, tone_hz=tone_hz)
                        elif tokens and last_up is not None and (now - last_up) >= auto_submit_s:
                            break
                    else:
                        if not dit_down:
                            self._audio.set_tone(False)
                            dur = now - down_at
                            down_at = None
                            last_up = now
                            tokens.append("." if dur < straight_cutoff_s else "-")
                            emit()

                    time.sleep(0.001)
            else:
                state = "IDLE"  # IDLE | TONE | GAP
                current = "."
                opp_seen = False
                phase_end = 0.0

                while not stop_event.is_set():
                    now = time.monotonic()
                    if now >= deadline and state == "IDLE":
                        break

                    dit_down = dit_db.update(bool(self._dit_dev.is_active), now)
                    dah_down = dah_db.update(bool(self._dah_dev.is_active), now)

                    if state == "IDLE":
                        if dit_down or dah_down:
                            append_gap(now)
                            current = "." if dit_down else "-"
                            opp_seen = False
                            tokens.append(current)
                            emit()
                            phase_end = now + (dit_s if current == "." else dah_s)
                            state = "TONE"
                            self._audio.set_tone(True, tone_hz=tone_hz)
                        elif tokens and last_up is not None and (now - last_up) >= auto_submit_s:
                            break
                    elif state == "TONE":
                        opp_down = dah_down if current == "." else dit_down
                        if opp_down:
                            opp_seen = True
                        if now >= phase_end:
                            self._audio.set_tone(False)
                            last_up = now
                            phase_end = now + intra_gap_s
                            state = "GAP"
                    else:  # GAP
                        opp_down = dah_down if current == "." else dit_down
                        same_down = dit_down if current == "." else dah_down
                        if opp_down:
                            opp_seen = True
                        if now >= phase_end:
                            next_elem: str | None = None
                            if keyer_mode == "iambic_b":
                                if opp_down or opp_seen:
                                    next_elem = "-" if current == "." else "."
                                elif same_down:
                                    next_elem = current
                            else:  # iambic_a
                                if opp_down:
                                    next_elem = "-" if current == "." else "."
                                elif same_down:
                                    next_elem = current

                            if next_elem is not None:
                                current = next_elem
                                opp_seen = False
                                tokens.append(current)
                                emit()
                                phase_end = now + (dit_s if current == "." else dah_s)
                                state = "TONE"
                                self._audio.set_tone(True, tone_hz=tone_hz)
                            else:
                                state = "IDLE"

                    time.sleep(0.001)
        finally:
            self._audio.set_tone(False)

        return "".join(tokens).strip()

    async def wait_for_keying(
        self,
        timeout_s: float = 20.0,
        *,
        wpm: int = 15,
        mode: str = "character",
        keyer_mode: str = "iambic_b",
        tone_hz: int = 650,
        on_progress: Callable[[str], None] | None = None,
    ) -> str:
        stop_event = threading.Event()
        task = asyncio.create_task(
            asyncio.to_thread(
                self._poll_keying,
                stop_event,
                timeout_s=timeout_s,
                wpm=wpm,
                mode=mode,
                keyer_mode=keyer_mode,
                tone_hz=tone_hz,
                on_progress=on_progress,
            )
        )
        try:
            return await task
        except asyncio.CancelledError:
            stop_event.set()
            self._audio.set_tone(False)
            await asyncio.shield(task)
            raise

    def close(self) -> None:
        self._audio.set_tone(False)
        self._dit_dev.close()
        self._dah_dev.close()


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
    if audio_mode == "sounddevice":
        audio: AudioBackend = SoundDeviceAudioBackend(
            sample_rate=config.sample_rate,
            device=config.alsa_device,
        )
    elif audio_mode == "alsa":
        audio = AlsaAudioBackend(
            sample_rate=config.sample_rate,
            device=config.alsa_device,
        )
    else:
        audio = MockAudioBackend()

    display_mode = config.display_backend.lower()
    if display_mode in {"ssd1309", "oled"}:
        display: DisplayBackend = Ssd1309DisplayBackend(
            bus=config.oled_i2c_bus,
            addr=config.oled_i2c_addr,
        )
    elif display_mode in {"noop", "none", "ssd1309_disabled"}:
        display = NoopDisplayBackend()
    else:
        display = MockDisplayBackend()

    paddle_mode = config.paddle_backend.lower()
    if paddle_mode == "gpio":
        paddle: PaddleBackend = GpioKeyerBackend(
            dit_pin=config.paddle_gpio_pin,
            dah_pin=config.paddle_dah_gpio_pin,
            debounce_ms=config.paddle_debounce_ms,
            audio=audio,
        )
    else:
        paddle = MockPaddleBackend()

    return BackendBundle(audio=audio, display=display, paddle=paddle)