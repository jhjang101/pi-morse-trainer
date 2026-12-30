from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
import asyncio

from fastapi import FastAPI, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .backends import build_backends
from .config import TrainerConfig
from .db import Database
from .engine import ShadowingEngine

STATIC_DIR = Path(__file__).resolve().parent / "static"


class SettingsPatch(BaseModel):
    mode: str | None = None
    keyer_mode: str | None = None
    show_morse_hint: bool | None = None
    wpm: int | None = Field(default=None, ge=5, le=60)
    farnsworth_wpm: int | None = Field(default=None, ge=5, le=60)
    tone_hz: int | None = Field(default=None, ge=200, le=1500)
    koch_level: int | None = Field(default=None, ge=2, le=40)
    max_retries: int | None = Field(default=None, ge=1, le=10)
    active_list_id: int | str | None = None


class SubmitRequest(BaseModel):
    keyed: str
    is_morse: bool = False


class CustomListCreate(BaseModel):
    name: str
    mode: str = "word"
    items: list[str]


def create_app(config: TrainerConfig | None = None) -> FastAPI:
    cfg = config or TrainerConfig.from_env()
    db = Database(cfg.db_path)
    db.seed_defaults(cfg)
    backends = build_backends(cfg)
    engine = ShadowingEngine(cfg, db, backends)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await engine.start()
        try:
            yield
        finally:
            await engine.stop()
            backends.close()
            db.close()

    app = FastAPI(title="Morse Shadowing Trainer", version="0.1.0", lifespan=lifespan)
    app.state.config = cfg
    app.state.db = db
    app.state.backends = backends
    app.state.engine = engine

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index() -> FileResponse:
        index_path = STATIC_DIR / "index.html"
        if not index_path.is_file():
            raise HTTPException(status_code=404, detail="index.html not found")
        return FileResponse(index_path)

    @app.get("/api/state")
    def get_state() -> dict[str, Any]:
        return {
            "state": engine.state.snapshot(),
            "stats": {
                "overall": db.stats(),
                "current_mode": db.stats(engine.state.mode),
            },
            "backends": {
                "audio": cfg.audio_backend,
                "alsa_device": cfg.alsa_device,
                "display": cfg.display_backend,
                "paddle": cfg.paddle_backend,
            },
        }

    @app.post("/api/session/start")
    async def start_session() -> dict[str, Any]:
        snapshot = await engine.start_session()
        return {"state": snapshot}

    @app.post("/api/session/stop")
    async def stop_session() -> dict[str, Any]:
        snapshot = await engine.stop_session()
        return {"state": snapshot}

    @app.post("/api/round/start")
    async def start_round(replay: bool = False) -> dict[str, Any]:
        snapshot = await engine.start_round(replay=replay)
        return {"state": snapshot}

    @app.post("/api/round/submit")
    async def submit_round(req: SubmitRequest) -> dict[str, Any]:
        snapshot = await engine.submit_response(req.keyed, is_morse=req.is_morse)
        return {"state": snapshot, "stats": db.stats(engine.state.mode)}

    @app.patch("/api/settings")
    async def patch_settings(patch: SettingsPatch) -> dict[str, Any]:
        payload = patch.model_dump(exclude_none=True)
        if "active_list_id" in patch.model_fields_set and patch.active_list_id is None:
            payload["active_list_id"] = None
        try:
            snapshot = await engine.update_settings(payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"state": snapshot}

    @app.get("/api/lists")
    def list_custom_lists() -> dict[str, Any]:
        lists = db.list_custom_lists()
        return {
            "lists": [
                {"id": lst.id, "name": lst.name, "mode": lst.mode, "count": len(lst.items), "items": lst.items}
                for lst in lists
            ]
        }

    @app.post("/api/lists")
    def create_custom_list(req: CustomListCreate) -> dict[str, Any]:
        try:
            lst = db.upsert_custom_list(req.name, req.mode, req.items)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"id": lst.id, "name": lst.name, "mode": lst.mode, "count": len(lst.items)}

    @app.post("/api/lists/upload")
    async def upload_custom_list(
        name: str,
        mode: str = "word",
        file: UploadFile = File(...),
    ) -> dict[str, Any]:
        raw_bytes = await file.read()
        lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
        try:
            lst = db.upsert_custom_list(name, mode, lines)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"id": lst.id, "name": lst.name, "mode": lst.mode, "count": len(lst.items)}

    @app.delete("/api/lists/{list_id}")
    async def delete_custom_list(list_id: int) -> dict[str, Any]:
        deleted = db.delete_custom_list(list_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="List not found")
        await engine.clear_active_list_if_matches(list_id)
        return {"deleted": True, "id": list_id}

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        queue = engine.subscribe()
        try:
            await ws.send_json({"event": "init", "state": engine.state.snapshot()})
            while True:
                msg = await queue.get()
                await ws.send_json(msg)
        except WebSocketDisconnect:
            pass
        except asyncio.CancelledError:
            pass
        finally:
            engine.unsubscribe(queue)

    return app


app = create_app()
