from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import json
import sqlite3
import time

from .config import TrainerConfig
from .morse import normalize_text

DEFAULT_WORD_BANK: list[str] = [
    "CAT",
    "DOG",
    "SUN",
    "MOON",
    "STAR",
    "BOOK",
    "CODE",
    "HI",
    "YES",
    "NO",
    "OK",
    "GO",
    "PLAY",
    "READ",
    "HOME",
    "TREE",
    "BIRD",
    "FISH",
    "TIME",
    "LOVE",
]

DEFAULT_SENTENCE_BANK: list[str] = [
    "HI THERE",
    "GOOD JOB",
    "I LIKE CODE",
    "READ A BOOK",
    "LOOK AT THE MOON",
    "READY TO GO",
    "PLAY IT AGAIN",
    "OPEN THE DOOR",
    "NICE WORK TODAY",
    "WE ARE HERE",
]


@dataclass(slots=True)
class CustomList:
    id: int
    name: str
    mode: str
    items: list[str]


class Database:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_pragmas()
        self._init_schema()

    def _init_pragmas(self) -> None:
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA synchronous=NORMAL;")
        self._conn.execute("PRAGMA foreign_keys=ON;")
        self._conn.execute("PRAGMA busy_timeout=5000;")

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS custom_lists (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    mode TEXT NOT NULL CHECK (mode IN ('character', 'word', 'sentence')),
                    items_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS attempts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    mode TEXT NOT NULL,
                    target TEXT NOT NULL,
                    keyed TEXT NOT NULL,
                    correct INTEGER NOT NULL,
                    retry_count INTEGER NOT NULL,
                    latency_ms INTEGER NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_attempts_mode_created
                    ON attempts (mode, created_at DESC);
                """
            )

    def seed_defaults(self, config: TrainerConfig) -> None:
        defaults = {
            "wpm": str(config.wpm),
            "farnsworth_wpm": str(config.farnsworth_wpm),
            "tone_hz": str(config.tone_hz),
            "mode": config.default_mode,
            "keyer_mode": config.keyer_mode,
            "show_morse_hint": "1" if config.show_morse_hint else "0",
            "koch_level": str(config.koch_level),
            "max_retries": str(config.max_retries),
            "active_list_id": "",
        }
        with self._conn:
            for key, value in defaults.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    (key, value),
                )

    def get_settings(self) -> dict[str, str]:
        rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        return {row["key"]: row["value"] for row in rows}

    def set_setting(self, key: str, value: str) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def upsert_custom_list(self, name: str, mode: str, raw_items: list[str]) -> CustomList:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("List name is required")
        if mode not in {"character", "word", "sentence"}:
            raise ValueError(f"Unsupported mode: {mode}")

        cleaned: list[str] = []
        seen: set[str] = set()
        for line in raw_items:
            norm = normalize_text(line, strict=False)
            if not norm:
                continue
            if mode == "character":
                for ch in norm.replace(" ", ""):
                    if ch not in seen:
                        seen.add(ch)
                        cleaned.append(ch)
            else:
                if norm not in seen:
                    seen.add(norm)
                    cleaned.append(norm)

        if not cleaned:
            raise ValueError("No valid A-Z/0-9 items remained after normalization")

        payload = json.dumps(cleaned)
        now = time.time()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO custom_lists (name, mode, items_json, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    mode = excluded.mode,
                    items_json = excluded.items_json
                """,
                (clean_name, mode, payload, now),
            )
            row = self._conn.execute(
                "SELECT id, name, mode, items_json FROM custom_lists WHERE name = ?",
                (clean_name,),
            ).fetchone()

        return CustomList(
            id=int(row["id"]),
            name=str(row["name"]),
            mode=str(row["mode"]),
            items=list(json.loads(row["items_json"])),
        )

    def list_custom_lists(self) -> list[CustomList]:
        rows = self._conn.execute(
            "SELECT id, name, mode, items_json FROM custom_lists ORDER BY name ASC"
        ).fetchall()
        return [
            CustomList(
                id=int(row["id"]),
                name=str(row["name"]),
                mode=str(row["mode"]),
                items=list(json.loads(row["items_json"])),
            )
            for row in rows
        ]

    def get_custom_list(self, list_id: int) -> CustomList | None:
        row = self._conn.execute(
            "SELECT id, name, mode, items_json FROM custom_lists WHERE id = ?",
            (list_id,),
        ).fetchone()
        if row is None:
            return None
        return CustomList(
            id=int(row["id"]),
            name=str(row["name"]),
            mode=str(row["mode"]),
            items=list(json.loads(row["items_json"])),
        )

    def delete_custom_list(self, list_id: int) -> bool:
        with self._conn:
            cur = self._conn.execute("DELETE FROM custom_lists WHERE id = ?", (list_id,))
            return cur.rowcount > 0

    def log_attempt(
        self,
        *,
        mode: str,
        target: str,
        keyed: str,
        correct: bool,
        retry_count: int,
        latency_ms: int,
    ) -> None:
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO attempts (mode, target, keyed, correct, retry_count, latency_ms, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mode,
                    target,
                    keyed,
                    1 if correct else 0,
                    retry_count,
                    max(0, latency_ms),
                    time.time(),
                ),
            )

    def stats(self, mode: str | None = None) -> dict[str, object]:
        if mode:
            row = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    COALESCE(SUM(correct), 0) AS correct_count,
                    COALESCE(AVG(latency_ms), 0) AS avg_latency_ms
                FROM attempts
                WHERE mode = ?
                """,
                (mode,),
            ).fetchone()
        else:
            row = self._conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    COALESCE(SUM(correct), 0) AS correct_count,
                    COALESCE(AVG(latency_ms), 0) AS avg_latency_ms
                FROM attempts
                """
            ).fetchone()

        total = int(row["total"])
        correct_count = int(row["correct_count"])
        accuracy = round((correct_count / total) * 100.0, 1) if total else 0.0
        return {
            "total": total,
            "correct": correct_count,
            "accuracy_pct": accuracy,
            "avg_latency_ms": round(float(row["avg_latency_ms"]), 1),
        }

    def close(self) -> None:
        self._conn.close()
