from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from db import connect_db

DB_PATH = Path("data/morse_trainer.db")
app = FastAPI(title="Morse Trainer")


class SessionCreate(BaseModel):
    mode: str = "koch"
    wpm: int = 15


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/sessions")
def create_session(payload: SessionCreate) -> dict[str, int | str]:
    conn = connect_db(DB_PATH)
    try:
        cur = conn.execute(
            "INSERT INTO sessions (mode, wpm) VALUES (?, ?)",
            (payload.mode, payload.wpm),
        )
        conn.commit()
        session_id = cur.lastrowid
    finally:
        conn.close()
    return {"id": int(session_id or 0), "mode": payload.mode, "wpm": payload.wpm}


@app.websocket("/ws/keyer")
async def ws_keyer(websocket: WebSocket) -> None:
    await websocket.accept()
    try:
        while True:
            msg = await websocket.receive_text()
            await websocket.send_json({"echo": msg})
    except WebSocketDisconnect:
        return
