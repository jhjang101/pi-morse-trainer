MORSE_TO_CHAR: dict[str, str] = {
    ".-": "A", "-...": "B", "-.-.": "C", "-..": "D", ".": "E",
    "..-.": "F", "--.": "G", "....": "H", "..": "I", ".---": "J",
    "-.-": "K", ".-..": "L", "--": "M", "-.": "N", "---": "O",
    ".--.": "P", "--.-": "Q", ".-.": "R", "...": "S", "-": "T",
    "..-": "U", "...-": "V", ".--": "W", "-..-": "X", "-.--": "Y",
    "--..": "Z",
    "-----": "0", ".----": "1", "..---": "2", "...--": "3", "....-": "4",
    ".....": "5", "-....": "6", "--...": "7", "---..": "8", "----.": "9",
}

CHAR_TO_MORSE: dict[str, str] = {v: k for k, v in MORSE_TO_CHAR.items()}


def dit_seconds(wpm: int) -> float:
    """PARIS standard: 1 dit = 1.2 / WPM seconds."""
    if wpm <= 0:
        raise ValueError("wpm must be positive")
    return 1.2 / wpm
