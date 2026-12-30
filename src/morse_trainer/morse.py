from __future__ import annotations

import re

MORSE_TABLE: dict[str, str] = {
    "A": ".-",
    "B": "-...",
    "C": "-.-.",
    "D": "-..",
    "E": ".",
    "F": "..-.",
    "G": "--.",
    "H": "....",
    "I": "..",
    "J": ".---",
    "K": "-.-",
    "L": ".-..",
    "M": "--",
    "N": "-.",
    "O": "---",
    "P": ".--.",
    "Q": "--.-",
    "R": ".-.",
    "S": "...",
    "T": "-",
    "U": "..-",
    "V": "...-",
    "W": ".--",
    "X": "-..-",
    "Y": "-.--",
    "Z": "--..",
    "0": "-----",
    "1": ".----",
    "2": "..---",
    "3": "...--",
    "4": "....-",
    "5": ".....",
    "6": "-....",
    "7": "--...",
    "8": "---..",
    "9": "----.",
    ".": ".-.-.-",
    ",": "--..--",
    "?": "..--..",
    "/": "-..-.",
    "'": ".----.",
    "!": "-.-.--",
    "-": "-....-",
    "(": "-.--.",
    ")": "-.--.-",
    "&": ".-...",
    ":": "---...",
    ";": "-.-.-.",
    "=": "-...-",
    "+": ".-.-.",
    '"': ".-..-.",
    "@": ".--.-.",
}

REVERSE_MORSE_TABLE: dict[str, str] = {code: ch for ch, code in MORSE_TABLE.items()}

KOCH_ORDER: str = "KMRSUAPTLOWI.NJEF0Y,VG5/Q9ZH38B?427C1D6X"

_WHITESPACE_RE = re.compile(r"\s+")


def koch_pool(level: int) -> list[str]:
    clamped = max(2, min(level, len(KOCH_ORDER)))
    chars = [ch for ch in KOCH_ORDER[:clamped] if ch in MORSE_TABLE]
    return chars or ["K", "M"]


def normalize_text(text: str, *, strict: bool = False) -> str:
    upper = _WHITESPACE_RE.sub(" ", text.strip().upper())
    if strict and not all(ch in MORSE_TABLE or ch == " " for ch in upper):
        raise ValueError("Unsupported character in text")
    filtered = "".join(ch if ch in MORSE_TABLE or ch == " " else " " for ch in upper)
    return _WHITESPACE_RE.sub(" ", filtered).strip()


def encode_morse(text: str) -> str:
    normalized = normalize_text(text, strict=True)
    words: list[str] = []
    for word in normalized.split(" "):
        if not word:
            continue
        encoded_chars = [MORSE_TABLE[ch] for ch in word]
        words.append(" ".join(encoded_chars))
    return " / ".join(words)


def decode_morse(morse_text: str) -> str:
    cleaned = _WHITESPACE_RE.sub(" ", morse_text.strip())
    if not cleaned:
        return ""
    words: list[str] = []
    for raw_word in cleaned.split(" / "):
        letters: list[str] = []
        for token in raw_word.strip().split(" "):
            if not token:
                continue
            ch = REVERSE_MORSE_TABLE.get(token)
            if ch is None:
                raise ValueError(f"Unsupported Morse sequence: {token!r}")
            letters.append(ch)
        if letters:
            words.append("".join(letters))
    return " ".join(words)


def dit_seconds(wpm: int) -> float:
    effective_wpm = max(5, wpm)
    return 1.2 / effective_wpm


def farnsworth_timings_ms(wpm: int, farnsworth_wpm: int) -> dict[str, float]:
    char_wpm = max(5, wpm)
    eff_wpm = max(5, min(char_wpm, farnsworth_wpm))

    dit_ms = 1200.0 / char_wpm
    dah_ms = 3.0 * dit_ms
    intra_gap_ms = dit_ms

    if eff_wpm >= char_wpm:
        char_gap_ms = 3.0 * dit_ms
        word_gap_ms = 7.0 * dit_ms
    else:
        total_units_per_paris = 50.0
        delay_seconds = (60.0 / eff_wpm) - (total_units_per_paris * (dit_ms / 1000.0))
        spacing_unit_ms = max(dit_ms, (delay_seconds * 1000.0) / 19.0)
        char_gap_ms = 3.0 * spacing_unit_ms
        word_gap_ms = 7.0 * spacing_unit_ms

    return {
        "dit": dit_ms,
        "dah": dah_ms,
        "intra_gap": intra_gap_ms,
        "char_gap": char_gap_ms,
        "word_gap": word_gap_ms,
    }
