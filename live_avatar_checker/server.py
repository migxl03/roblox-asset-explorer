"""Local TikTok LIVE bridge for the Roblox avatar price checker.

Run from the repository root:
    python -m uvicorn live_avatar_checker.server:app --host 127.0.0.1 --port 8765
"""
from __future__ import annotations

import asyncio
import re
import time
from collections import deque
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from avatar_price_check import RobloxApiError, evaluate_avatar, normalize_username

WEB_DIR = Path(__file__).resolve().parent / "web"
ROBLOX_TOKEN = re.compile(r"^@?([A-Za-z0-9_]{3,20})$")
AVATAR_COMMAND = re.compile(
    r"^(?:!avatar|/avatar|avatar)\s+@?([A-Za-z0-9_]{3,20})$",
    re.IGNORECASE,
)
IGNORED_WORDS = {
    "admin", "avatar", "buenas", "check", "hello", "help", "hola",
    "join", "roblox", "start", "stop", "test", "thanks", "thx",
}


def parse_roblox_username(comment: str) -> str | None:
    """Accept a bare Roblox username or an explicit !avatar username command."""
    text = comment.strip()
    if not text:
        return None
    command_match = AVATAR_COMMAND.fullmatch(text)
    if command_match:
        candidate = command_match.group(1)
    else:
        token_match = ROBLOX_TOKEN.fullmatch(text)
        if not token_match:
            return None
        candidate = token_match.group(1)
    if candidate.casefold() in IGNORED_WORDS:
        return None
    return candidate


def normalize_tiktok_handle(value: str) -> str:
    handle = value.strip().removeprefix("@")
    if not re.fullmatch(r"[A-Za-z0-9._]{2,30}", handle):
        raise ValueError("Escribe el @usuario de TikTok, no el nombre visible.")
    return handle


class ConnectRequest(BaseModel):
    unique_id: str = Field(min_length=2, max_length=31)
    threshold: int = Field(default=100, ge=0, le=1_000_000)


class CheckRequest(BaseModel):
    username: str = Field(min_length=3, max_length=20)


class ThresholdRequest(BaseModel):
    threshold: int = Field(ge=0, le=1_000_000)


class LiveAvatarService:
    """Serializes chat requests to avoid flooding Roblox's public APIs."""

    def __init__(self) -> None:
        self.threshold = 100
        self.connection_status = "disconnected"
        self.tiktok_handle: str | None = None
        self.last_error: str | None = None
        self.processed_count = 0
        self.results: deque[dict[str, Any]] = deque(maxlen=20)
        self.activity: deque[dict[str, Any]] = deque(maxlen=30)
        self.queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=60)
        self.worker_task: asyncio.Task[None] | None = None
        self.connection_task: asyncio.Task[None] | None = None
        self.tiktok_client: Any = None
        self.active_job: dict[str, Any] | None = None
        self._last_seen: dict[str, float] = {}

    async def start(self) -> None:
        if self.worker_task is None or self.worker_task.done():
            self.worker_task = asyncio.create_task(
                self._worker(), name="roblox-avatar-price-worker"
            )

    async def stop(self) -> None:
        await self.disconnect_tiktok()
        if self.worker_task and not self.worker_task.done():
            self.worker_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.worker_task
        self.worker_task = None

    def snapshot(self) -> dict[str, Any]:
        return {
            "connection_status": self.connection_status,
            "tiktok_handle": self.tiktok_handle,
            "threshold_robux": self.threshold,
            "queue_size": self.queue.qsize(),
            "checking_username": (
                self.active_job.get("username") if self.active_job else None
            ),
            "processed_count": self.processed_count,
            "last_error": self.last_error,
            "results": list(reversed(self.results)),
            "activity": list(reversed(self.activity)),
        }

    async def set_threshold(self, threshold: int) -> None:
        if threshold < 0:
            raise ValueError("El límite no puede ser negativo.")
        self.threshold = threshold

    async def enqueue_username(
        self,
        raw_username: str,
        *,
        tiktok_user: str = "Prueba manual",
        comment: str = "",
        source: str = "manual",
    ) -> dict[str, Any]:
        username = normalize_username(raw_username)
        if len(username) < 3:
            raise ValueError("El nombre de Roblox debe tener al menos 3 caracteres.")
        now = time.monotonic()
        key = username.casefold()
        if len(self._last_seen) > 500:
            cutoff = now - 25
            self._last_seen = {
                seen_key: seen_at
                for seen_key, seen_at in self._last_seen.items()
                if seen_at >= cutoff
            }
        previous = self._last_seen.get(key)
        if previous is not None and now - previous < 25:
            self._add_activity(tiktok_user, comment or username, "duplicate", username)
            return {"accepted": False, "status": "duplicate", "username": username}
        if self.queue.full():
            self._add_activity(tiktok_user, comment or username, "queue_full", username)
            return {"accepted": False, "status": "queue_full", "username": username}
        self._last_seen[key] = now
        job = {
            "username": username,
            "tiktok_user": tiktok_user,
            "comment": comment,
            "source": source,
            "threshold": self.threshold,
            "submitted_at": datetime.now(timezone.utc).isoformat(),
        }
        self.queue.put_nowait(job)
        self._add_activity(tiktok_user, comment or username, "queued", username)
        return {"accepted": True, "status": "queued", "username": username}

    def _add_activity(
        self, tiktok_user: str, comment: str, status: str, username: str | None
    ) -> None:
        self.activity.append(
            {
                "time": datetime.now(timezone.utc).isoformat(),
                "tiktok_user": tiktok_user,
                "comment": comment[:200],
                "status": status,
                "roblox_username": username,
            }
        )

    async def handle_chat_comment(self, tiktok_user: str, comment: str) -> None:
        username = parse_roblox_username(comment)
        if username is None:
            return
        try:
            await self.enqueue_username(
                username,
                tiktok_user=tiktok_user,
                comment=comment,
                source="tiktok",
            )
        except ValueError:
            self._add_activity(tiktok_user, comment, "invalid", username)

    async def _worker(self) -> None:
        while True:
            job = await self.queue.get()
            self.active_job = job
            try:
                result = await asyncio.to_thread(
                    evaluate_avatar,
                    job["username"],
                    threshold=job["threshold"],
                )
                result["tiktok_user"] = job["tiktok_user"]
                result["source"] = job["source"]
                result["submitted_at"] = job["submitted_at"]
            except (ValueError, RobloxApiError) as exc:
                result = {
                    "username": job["username"],
                    "tiktok_user": job["tiktok_user"],
                    "source": job["source"],
                    "threshold_robux": job["threshold"],
                    "result": "ERROR",
                    "error": str(exc),
                    "valuation_complete": False,
                    "submitted_at": job["submitted_at"],
                }
            except Exception as exc:
                result = {
                    "username": job["username"],
                    "tiktok_user": job["tiktok_user"],
                    "source": job["source"],
                    "threshold_robux": job["threshold"],
                    "result": "ERROR",
                    "error": f"Error interno: {type(exc).__name__}",
                    "valuation_complete": False,
                    "submitted_at": job["submitted_at"],
                }
            finally:
                self.active_job = None
                self.processed_count += 1
                self.queue.task_done()
            self.results.append(result)

    async def connect_tiktok(self, raw_handle: str, threshold: int) -> None:
        handle = normalize_tiktok_handle(raw_handle)
        await self.set_threshold(threshold)
        if self.connection_task and not self.connection_task.done():
            await self.disconnect_tiktok()
        self.tiktok_handle = handle
        self.connection_status = "connecting"
        self.last_error = None
        self.connection_task = asyncio.create_task(
            self._listen_tiktok(handle), name="tiktok-live-chat-reader"
        )

    async def disconnect_tiktok(self) -> None:
        client = self.tiktok_client
        if client is not None:
            try:
                await client.disconnect()
            except Exception:
                pass
        task = self.connection_task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(task, timeout=5)
            except asyncio.TimeoutError:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            except asyncio.CancelledError:
                pass
        self.connection_task = None
        self.tiktok_client = None
        self.connection_status = "disconnected"

    async def _listen_tiktok(self, handle: str) -> None:
        client = None
        try:
            from TikTokLive import TikTokLiveClient
            from TikTokLive.events import CommentEvent, ConnectEvent, DisconnectEvent

            client = TikTokLiveClient(unique_id=handle)
            self.tiktok_client = client

            async def on_connect(event: Any) -> None:
                self.connection_status = "connected"
                self.last_error = None

            async def on_disconnect(event: Any) -> None:
                self.connection_status = "disconnected"

            async def on_comment(event: Any) -> None:
                user = getattr(event, "user", None)
                nickname = (
                    getattr(user, "nickname", None)
                    or getattr(user, "unique_id", None)
                    or "TikTok"
                )
                comment = str(getattr(event, "comment", "") or "")
                await self.handle_chat_comment(str(nickname), comment)

            client.add_listener(ConnectEvent, on_connect)
            client.add_listener(DisconnectEvent, on_disconnect)
            client.add_listener(CommentEvent, on_comment)
            client_task = await client.start()
            await client_task

        except asyncio.CancelledError:
            raise
        except ImportError:
            self.connection_status = "error"
            self.last_error = (
                "Falta TikTokLive. Instala las dependencias con "
                "pip install -r requirements-live.txt."
            )
        except Exception as exc:
            self.connection_status = "error"
            self.last_error = f"TikTok LIVE: {type(exc).__name__}: {str(exc)[:240]}"
        finally:
            if self.tiktok_client is client:
                self.tiktok_client = None
            if self.connection_status == "connecting":
                self.connection_status = "disconnected"


service = LiveAvatarService()


@asynccontextmanager
async def lifespan(app: FastAPI):
    await service.start()
    yield
    await service.stop()


app = FastAPI(
    title="Roblox LIVE Avatar Checker",
    description="TikTok LIVE comment reader and Roblox avatar value overlay.",
    lifespan=lifespan,
)


@app.get("/", response_class=FileResponse)
async def dashboard() -> FileResponse:
    return FileResponse(WEB_DIR / "dashboard.html")


@app.get("/overlay", response_class=FileResponse)
async def overlay() -> FileResponse:
    return FileResponse(WEB_DIR / "overlay.html")


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/state")
async def get_state() -> dict[str, Any]:
    return service.snapshot()


@app.post("/api/connect")
async def connect(request: ConnectRequest) -> dict[str, Any]:
    try:
        await service.connect_tiktok(request.unique_id, request.threshold)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return service.snapshot()


@app.post("/api/disconnect")
async def disconnect() -> dict[str, Any]:
    await service.disconnect_tiktok()
    return service.snapshot()


@app.post("/api/threshold")
async def set_threshold(request: ThresholdRequest) -> dict[str, Any]:
    await service.set_threshold(request.threshold)
    return service.snapshot()


@app.post("/api/check")
async def check_username(request: CheckRequest) -> dict[str, Any]:
    try:
        return await service.enqueue_username(
            request.username,
            tiktok_user="Prueba manual",
            comment=request.username,
            source="manual",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
