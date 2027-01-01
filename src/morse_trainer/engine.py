from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
import asyncio
import random
import threading
import time

from .backends import SESSION_TOGGLE_TOKEN, BackendBundle, DisplayFrame
from .config import TrainerConfig
from .db import DEFAULT_SENTENCE_BANK, DEFAULT_WORD_BANK, Database
from .morse import decode_morse, encode_morse, koch_pool, normalize_text

VALID_KEYER_MODES = {"iambic_b", "iambic_a", "straight"}


@dataclass(slots=True)
class SessionState:
    phase: str = "READY"  # READY | PLAYING | LISTENING | CORRECT | INCORRECT
    session_active: bool = False
    mode: str = "character"
    keyer_mode: str = "iambic_b"
    show_morse_hint: bool = True
    target: str = ""
    target_morse: str = ""
    keyed_raw: str = ""
    keyed_text: str = ""
    retry_count: int = 0
    max_retries: int = 3
    wpm: int = 15
    farnsworth_wpm: int = 15
    tone_hz: int = 650
    koch_level: int = 2
    active_list_id: int | None = None
    last_latency_ms: int = 0
    round_id: int = 0
    listeners: list[asyncio.Queue[dict[str, Any]]] = field(default_factory=list, repr=False)

    def snapshot(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "session_active": self.session_active,
            "mode": self.mode,
            "keyer_mode": self.keyer_mode,
            "show_morse_hint": self.show_morse_hint,
            "target": self.target,
            "target_morse": self.target_morse,
            "keyed_raw": self.keyed_raw,
            "keyed_text": self.keyed_text,
            "retry_count": self.retry_count,
            "max_retries": self.max_retries,
            "wpm": self.wpm,
            "farnsworth_wpm": self.farnsworth_wpm,
            "tone_hz": self.tone_hz,
            "koch_level": self.koch_level,
            "active_list_id": self.active_list_id,
            "last_latency_ms": self.last_latency_ms,
            "round_id": self.round_id,
        }


class ShadowingEngine:
    def __init__(self, config: TrainerConfig, db: Database, backends: BackendBundle) -> None:
        self.config = config
        self.db = db
        self.backends = backends
        self._lock = asyncio.Lock()
        self._listen_started_at: float = 0.0
        self._session_task: asyncio.Task[None] | None = None
        self._idle_watch_task: asyncio.Task[None] | None = None
        self._idle_sleep_task: asyncio.Task[None] | None = None
        self._display_sleeping = False
        self._shutting_down = False
        self.state = self._load_initial_state()

    def _load_initial_state(self) -> SessionState:
        settings = self.db.get_settings()
        list_id_raw = settings.get("active_list_id", "")
        active_list_id = int(list_id_raw) if list_id_raw.isdigit() else None
        mode = settings.get("mode", self.config.default_mode)
        if mode not in {"character", "word", "sentence"}:
            mode = "character"
        if active_list_id is not None:
            custom = self.db.get_custom_list(active_list_id)
            if custom is not None:
                mode = custom.mode
            else:
                active_list_id = None
        keyer_mode = settings.get("keyer_mode", self.config.keyer_mode).lower()
        if keyer_mode not in VALID_KEYER_MODES:
            keyer_mode = "iambic_b"
        hint_raw = settings.get("show_morse_hint", "1" if self.config.show_morse_hint else "0").strip().lower()
        show_morse_hint = hint_raw not in {"0", "false", "no", "off"}
        return SessionState(
            phase="READY",
            mode=mode,
            keyer_mode=keyer_mode,
            show_morse_hint=show_morse_hint,
            wpm=int(settings.get("wpm", self.config.wpm)),
            farnsworth_wpm=int(settings.get("farnsworth_wpm", self.config.farnsworth_wpm)),
            tone_hz=int(settings.get("tone_hz", self.config.tone_hz)),
            koch_level=int(settings.get("koch_level", self.config.koch_level)),
            max_retries=int(settings.get("max_retries", self.config.max_retries)),
            active_list_id=active_list_id,
        )

    async def start(self) -> None:
        self._shutting_down = False
        self._show_idle_display()
        self._ensure_idle_watcher()

    async def stop(self) -> None:
        self._shutting_down = True
        self._cancel_idle_sleep()
        await self._stop_idle_watcher()
        await self.stop_session()

    def _ensure_idle_watcher(self) -> None:
        if self._shutting_down or self.state.session_active:
            return
        if self._idle_watch_task is not None and not self._idle_watch_task.done():
            return
        self._idle_watch_task = asyncio.create_task(self._watch_idle_loop())

    async def _stop_idle_watcher(self) -> None:
        task = self._idle_watch_task
        self._idle_watch_task = None
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _watch_idle_loop(self) -> None:
        loop = asyncio.get_running_loop()

        def _on_activity() -> None:
            def _wake() -> None:
                if self._shutting_down or self.state.session_active or self.state.phase != "READY":
                    return
                if self._display_sleeping:
                    self._show_idle_display()
                else:
                    self._schedule_idle_sleep()

            if not loop.is_closed():
                loop.call_soon_threadsafe(_wake)

        try:
            while not self._shutting_down and not self.state.session_active:
                triggered = await self.backends.paddle.wait_for_toggle(
                    hold_s=2.0,
                    keyer_mode=self.state.keyer_mode,
                    on_activity=_on_activity,
                )
                if triggered and not self._shutting_down and not self.state.session_active:
                    await self.start_session()
                    return
        except asyncio.CancelledError:
            pass
        finally:
            if self._idle_watch_task is asyncio.current_task():
                self._idle_watch_task = None

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=32)
        self.state.listeners.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        if q in self.state.listeners:
            self.state.listeners.remove(q)

    def _broadcast_nowait(self, payload: dict[str, Any]) -> None:
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in list(self.state.listeners):
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                dead.append(q)
        for q in dead:
            self.unsubscribe(q)

    async def _broadcast(self, event: str) -> None:
        self._broadcast_nowait({"event": event, "state": self.state.snapshot()})

    def _pick_target(self) -> str:
        if self.state.active_list_id is not None:
            custom = self.db.get_custom_list(self.state.active_list_id)
            if custom and custom.items:
                return random.choice(custom.items)

        if self.state.mode == "character":
            pool = koch_pool(self.state.koch_level)
            return random.choice(pool)
        if self.state.mode == "word":
            return random.choice(DEFAULT_WORD_BANK)
        return random.choice(DEFAULT_SENTENCE_BANK)

    def _cancel_idle_sleep(self) -> None:
        task = self._idle_sleep_task
        self._idle_sleep_task = None
        if task is not None and not task.done():
            task.cancel()

    def _schedule_idle_sleep(self) -> None:
        self._cancel_idle_sleep()
        timeout_s = self.config.oled_idle_timeout_s
        if timeout_s <= 0 or self._shutting_down or self.state.session_active:
            return

        async def _sleep_later() -> None:
            try:
                await asyncio.sleep(timeout_s)
                if not self._shutting_down and not self.state.session_active and self.state.phase == "READY":
                    self._display_sleeping = True
                    self.backends.display.sleep()
            except asyncio.CancelledError:
                pass

        self._idle_sleep_task = asyncio.create_task(_sleep_later())

    def _update_display(
        self,
        line1: str,
        line2: str,
        line3: str = "",
        line4: str = "",
        *,
        morse_target: str = "",
    ) -> None:
        self._cancel_idle_sleep()
        self._display_sleeping = False
        self.backends.display.show(
            DisplayFrame(line1=line1, line2=line2, line3=line3, line4=line4, morse_target=morse_target)
        )

    def _show_idle_display(self) -> None:
        self._update_display("READY", f"Mode: {self.state.mode}", "Hold both 2s to start", f"WPM {self.state.wpm}")
        self._schedule_idle_sleep()

    def _show_listening_display(self, raw: str = "") -> None:
        self._update_display(
            "SHADOW NOW",
            self.state.target,
            raw,
            f"RETRY {self.state.retry_count}/{self.state.max_retries}",
            morse_target=self.state.target_morse if self.state.show_morse_hint else "",
        )

    async def _prepare_round(self, *, replay: bool = False) -> None:
        async with self._lock:
            if not replay or not self.state.target:
                target = normalize_text(self._pick_target(), strict=True)
                self.state.target = target
                self.state.target_morse = encode_morse(target)
                self.state.retry_count = 0
                self.state.round_id += 1

            self.state.keyed_raw = ""
            self.state.keyed_text = ""
            self.state.phase = "PLAYING"
            self._update_display(
                f"PLAY {self.state.mode.upper()}",
                self.state.target,
                self.state.target_morse,
                f"WPM {self.state.wpm}",
            )
            await self._broadcast("phase")

    async def start_round(self, *, replay: bool = False) -> dict[str, Any]:
        await self._prepare_round(replay=replay)
        await self.backends.audio.play_morse(
            self.state.target,
            wpm=self.state.wpm,
            farnsworth_wpm=self.state.farnsworth_wpm,
            tone_hz=self.state.tone_hz,
        )
        async with self._lock:
            self.state.phase = "LISTENING"
            self._listen_started_at = time.monotonic()
            self._show_listening_display("")
            await self._broadcast("phase")
            return self.state.snapshot()

    async def submit_response(self, keyed_input: str, *, is_morse: bool = False) -> dict[str, Any]:
        async with self._lock:
            if not self.state.target:
                return self.state.snapshot()

            latency_ms = 0
            if self._listen_started_at > 0:
                latency_ms = int((time.monotonic() - self._listen_started_at) * 1000)

            raw = keyed_input.strip()
            if is_morse:
                try:
                    decoded = decode_morse(raw)
                    keyed_norm = normalize_text(decoded, strict=False)
                except ValueError:
                    keyed_norm = ""
            else:
                keyed_norm = normalize_text(raw, strict=False)

            expected = self.state.target
            is_correct = keyed_norm == expected

            self.state.keyed_raw = raw
            self.state.keyed_text = keyed_norm
            self.state.last_latency_ms = latency_ms
            self.state.phase = "CORRECT" if is_correct else "INCORRECT"

            if not is_correct:
                self.state.retry_count += 1

            self.db.log_attempt(
                mode=self.state.mode,
                target=expected,
                keyed=keyed_norm,
                correct=is_correct,
                retry_count=self.state.retry_count,
                latency_ms=latency_ms,
            )

            self._update_display(
                "OK" if is_correct else "RETRY",
                f"Target: {expected}",
                f"Keyed: {keyed_norm or '-'}",
                "",
            )
            await self._broadcast("result")
            return self.state.snapshot()

    async def start_session(self) -> dict[str, Any]:
        if self._session_task is not None and not self._session_task.done():
            return self.state.snapshot()
        await self._stop_idle_watcher()
        self.state.session_active = True
        self._session_task = asyncio.create_task(self._run_session())
        await self._broadcast("session")
        return self.state.snapshot()

    async def stop_session(self) -> dict[str, Any]:
        self.state.session_active = False
        task = self._session_task
        self._session_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self.backends.audio.set_tone(False)
        self.state.phase = "READY"
        self._show_idle_display()
        await self._broadcast("session")
        self._ensure_idle_watcher()
        return self.state.snapshot()

    async def _run_session(self) -> None:
        loop = asyncio.get_running_loop()
        replay = False
        try:
            while self.state.session_active:
                await self.backends.paddle.wait_for_release(keyer_mode=self.state.keyer_mode)
                if not self.state.session_active:
                    break

                await self._prepare_round(replay=replay)
                replay = False
                if not self.state.session_active:
                    break

                stop_play = threading.Event()

                def _enter_listening(raw: str = "") -> None:
                    self.state.phase = "LISTENING"
                    self._listen_started_at = time.monotonic()
                    self.state.keyed_raw = raw
                    self._show_listening_display(raw)
                    self._broadcast_nowait({"event": "phase", "state": self.state.snapshot()})

                def _on_progress(raw: str) -> None:
                    def _apply() -> None:
                        if not self.state.session_active:
                            return
                        if self.state.phase == "PLAYING":
                            _enter_listening(raw)
                        elif self.state.phase == "LISTENING":
                            self.state.keyed_raw = raw
                            self._show_listening_display(raw)
                            self._broadcast_nowait({"event": "keying", "state": self.state.snapshot()})

                    if not loop.is_closed():
                        loop.call_soon_threadsafe(_apply)

                play_task = asyncio.create_task(
                    self.backends.audio.play_morse(
                        self.state.target,
                        wpm=self.state.wpm,
                        farnsworth_wpm=self.state.farnsworth_wpm,
                        tone_hz=self.state.tone_hz,
                        stop_event=stop_play,
                    )
                )

                def _on_play_done(t: asyncio.Task[None]) -> None:
                    if (
                        not t.cancelled()
                        and not stop_play.is_set()
                        and self.state.session_active
                        and self.state.phase == "PLAYING"
                    ):
                        _enter_listening("")

                play_task.add_done_callback(_on_play_done)

                self.backends.paddle.drain()
                try:
                    keyed = await self.backends.paddle.wait_for_keying(
                        timeout_s=30.0,
                        wpm=self.state.wpm,
                        mode=self.state.mode,
                        keyer_mode=self.state.keyer_mode,
                        tone_hz=self.state.tone_hz,
                        on_progress=_on_progress,
                        stop_play_event=stop_play,
                        hold_toggle_s=2.0,
                    )
                finally:
                    stop_play.set()
                    if not play_task.done():
                        play_task.cancel()
                    try:
                        await play_task
                    except asyncio.CancelledError:
                        pass

                if not self.state.session_active:
                    break
                if keyed == SESSION_TOGGLE_TOKEN:
                    await self.backends.paddle.wait_for_release(keyer_mode=self.state.keyer_mode)
                    break
                if not keyed:
                    replay = True
                    continue

                result = await self.submit_response(keyed, is_morse=True)
                if result["phase"] == "CORRECT":
                    replay = False
                elif result["retry_count"] < result["max_retries"]:
                    replay = True
                else:
                    replay = False

                await asyncio.sleep(max(0, self.config.retry_delay_ms) / 1000.0)
        except asyncio.CancelledError:
            pass
        finally:
            self.backends.audio.set_tone(False)
            self.state.session_active = False
            self.state.phase = "READY"
            self._show_idle_display()
            await self._broadcast("session")
            if self._session_task is asyncio.current_task():
                self._session_task = None
            self._ensure_idle_watcher()

    async def clear_active_list_if_matches(self, list_id: int) -> None:
        async with self._lock:
            if self.state.active_list_id == list_id:
                self.state.active_list_id = None
                self.db.set_setting("active_list_id", "")
                await self._broadcast("settings")

    async def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        keyer_mode_changed = False
        async with self._lock:
            if "mode" in patch:
                mode = str(patch["mode"]).lower()
                if mode not in {"character", "word", "sentence"}:
                    raise ValueError("Invalid mode")
                self.state.mode = mode
                self.db.set_setting("mode", mode)

            if "keyer_mode" in patch:
                keyer_mode = str(patch["keyer_mode"]).lower()
                if keyer_mode not in VALID_KEYER_MODES:
                    raise ValueError("Invalid keyer_mode")
                keyer_mode_changed = keyer_mode != self.state.keyer_mode
                self.state.keyer_mode = keyer_mode
                self.db.set_setting("keyer_mode", keyer_mode)

            if "show_morse_hint" in patch:
                show_hint = bool(patch["show_morse_hint"])
                self.state.show_morse_hint = show_hint
                self.db.set_setting("show_morse_hint", "1" if show_hint else "0")

            if "wpm" in patch:
                wpm = max(5, min(60, int(patch["wpm"])))
                self.state.wpm = wpm
                self.db.set_setting("wpm", str(wpm))

            if "farnsworth_wpm" in patch:
                fwpm = max(5, min(60, int(patch["farnsworth_wpm"])))
                self.state.farnsworth_wpm = fwpm
                self.db.set_setting("farnsworth_wpm", str(fwpm))

            if "tone_hz" in patch:
                tone = max(200, min(1500, int(patch["tone_hz"])))
                self.state.tone_hz = tone
                self.db.set_setting("tone_hz", str(tone))

            if "koch_level" in patch:
                level = max(2, min(len(koch_pool(99)), int(patch["koch_level"])))
                self.state.koch_level = level
                self.db.set_setting("koch_level", str(level))

            if "max_retries" in patch:
                retries = max(1, min(10, int(patch["max_retries"])))
                self.state.max_retries = retries
                self.db.set_setting("max_retries", str(retries))

            if "active_list_id" in patch:
                val = patch["active_list_id"]
                if val in (None, "", "none"):
                    self.state.active_list_id = None
                    self.db.set_setting("active_list_id", "")
                else:
                    list_id = int(val)
                    custom = self.db.get_custom_list(list_id)
                    if custom is None:
                        raise ValueError("Custom list not found")
                    self.state.active_list_id = list_id
                    self.db.set_setting("active_list_id", str(list_id))

            if self.state.active_list_id is not None:
                active_list = self.db.get_custom_list(self.state.active_list_id)
                if active_list is not None:
                    self.state.mode = active_list.mode
                    self.db.set_setting("mode", active_list.mode)

            await self._broadcast("settings")

        if keyer_mode_changed and not self.state.session_active:
            await self._stop_idle_watcher()
            self._ensure_idle_watcher()

        return self.state.snapshot()