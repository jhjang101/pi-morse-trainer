from typing import Protocol


class KeyerBackend(Protocol):
    def poll_state(self) -> tuple[bool, bool]:
        """Return (dit_pressed, dah_pressed)."""
        ...


class AudioBackend(Protocol):
    def play_tone(self, duration_s: float, freq_hz: int = 700) -> None:
        ...


class DisplayBackend(Protocol):
    def render(self, lines: list[str]) -> None:
        ...


class MockKeyerBackend:
    def poll_state(self) -> tuple[bool, bool]:
        return (False, False)


class MockAudioBackend:
    def play_tone(self, duration_s: float, freq_hz: int = 700) -> None:
        _ = (duration_s, freq_hz)


class MockDisplayBackend:
    def render(self, lines: list[str]) -> None:
        _ = lines
