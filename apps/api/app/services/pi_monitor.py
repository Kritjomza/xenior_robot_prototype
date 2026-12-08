import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from hmac import compare_digest
from time import monotonic
from typing import Annotated, Literal
from uuid import uuid4

from anyio import CancelScope, create_task_group
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import Field, TypeAdapter, ValidationError

from app.auth import (
    Principal,
    PrincipalVerifier,
    TokenVerificationError,
    bearer_token,
    require_principal,
)
from app.domain.commands import Identifier, StrictModel

HEARTBEAT_TIMEOUT = 6.0
PING_TIMEOUT = 3.0
ConnectionType = Literal["lan", "wifi", "unknown"]
router = APIRouter(prefix="/api/v1")


class Register(StrictModel):
    type: Literal["register"]
    connection_type: ConnectionType


class Heartbeat(StrictModel):
    type: Literal["heartbeat"]


class DeviceStatus(StrictModel):
    type: Literal["device_status"]
    connection_type: ConnectionType


class Pong(StrictModel):
    type: Literal["pong"]
    ping_id: Identifier


class DeviceError(StrictModel):
    type: Literal["error"]
    code: Literal["network_error", "internal_error"]


PiMessage = Register | Heartbeat | DeviceStatus | Pong | DeviceError
MESSAGE: TypeAdapter[PiMessage] = TypeAdapter(Annotated[PiMessage, Field(discriminator="type")])
DEVICE_ERRORS = {
    "network_error": "The Pi reported a network error.",
    "internal_error": "The Pi reported an internal error.",
}


class PiStatus(StrictModel):
    device_id: str
    online: bool = False
    connection_type: ConnectionType = "unknown"
    latency_ms: float | None = None
    last_seen: datetime | None = None
    error: str | None = None


@dataclass
class PendingPing:
    ping_id: str
    sent_at: float
    result: asyncio.Future[float | None]


@dataclass
class PiConnection:
    socket: WebSocket
    cancel: CancelScope
    pending: PendingPing | None = None
    closing: tuple[int, str] = (4002, "Connection replaced")


class PiMonitor:
    def __init__(self, device_id: str, token: str) -> None:
        self._token = token.encode()
        self.status = PiStatus(
            device_id=device_id,
            error=None if token else "Pi device authentication is not configured.",
        )
        self.connection: PiConnection | None = None
        self.subscribers: set[asyncio.Queue[PiStatus]] = set()

    def authorized(self, device_id: str, token: str | None) -> bool:
        return bool(
            self._token
            and token
            and device_id == self.status.device_id
            and compare_digest(token.encode(), self._token)
        )

    def publish(self, snapshot: PiStatus) -> None:
        self.status = snapshot
        for queue in self.subscribers:
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(snapshot)

    def detach(self, connection: PiConnection, error: str | None) -> None:
        pending = connection.pending
        if pending and not pending.result.done():
            pending.result.set_result(None)
        if self.connection is connection:
            self.connection = None
            self.publish(self.status.model_copy(update={"online": False, "error": error}))

    def close(self) -> None:
        if self.connection:
            connection = self.connection
            connection.closing = (1012, "Backend shutting down")
            self.detach(connection, "Pi monitoring shut down.")
            connection.cancel.cancel()

    async def watch(self, socket: WebSocket) -> None:
        queue: asyncio.Queue[PiStatus] = asyncio.Queue(maxsize=1)
        self.subscribers.add(queue)
        queue.put_nowait(self.status)

        async def send_status() -> None:
            try:
                while True:
                    try:
                        snapshot = await asyncio.wait_for(queue.get(), timeout=5)
                    except asyncio.TimeoutError:
                        snapshot = self.status
                    await socket.send_json(snapshot.model_dump(mode="json"))
            except (WebSocketDisconnect, OSError):
                group.cancel_scope.cancel()

        try:
            async with create_task_group() as group:
                group.start_soon(send_status)
                while (await socket.receive())["type"] != "websocket.disconnect":
                    pass
                group.cancel_scope.cancel()
        finally:
            self.subscribers.remove(queue)

    async def serve(self, socket: WebSocket) -> None:
        code, reason = 1000, "Pi disconnected"
        with CancelScope() as scope:
            connection = PiConnection(socket, scope)
            registered = False
            deadline = monotonic() + HEARTBEAT_TIMEOUT
            try:
                while True:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise asyncio.TimeoutError
                    frame = await asyncio.wait_for(socket.receive(), timeout=remaining)
                    if frame["type"] == "websocket.disconnect":
                        code, reason = 1000, "Pi disconnected"
                        break
                    if monotonic() >= deadline:
                        raise asyncio.TimeoutError
                    raw = frame.get("text")
                    if raw is None or len(raw) > 4096:
                        code, reason = 1008, "Invalid Pi message"
                        break
                    message = MESSAGE.validate_json(raw)
                    if isinstance(message, Register) and not registered:
                        previous = self.connection
                        self.connection = connection
                        if previous:
                            self.detach(previous, None)
                            previous.cancel.cancel()
                        registered = True
                        deadline = monotonic() + HEARTBEAT_TIMEOUT
                        self.publish(
                            PiStatus(
                                device_id=self.status.device_id,
                                online=True,
                                connection_type=message.connection_type,
                                last_seen=datetime.now(timezone.utc),
                            )
                        )
                        continue
                    if not registered or isinstance(message, Register):
                        code, reason = 1008, "Register must be the first message and sent once"
                        break
                    if self.connection is not connection:
                        break
                    changes: dict[str, object] = {"last_seen": datetime.now(timezone.utc)}
                    if isinstance(message, Heartbeat):
                        deadline = monotonic() + HEARTBEAT_TIMEOUT
                    elif isinstance(message, DeviceStatus):
                        changes.update(connection_type=message.connection_type, error=None)
                    elif isinstance(message, DeviceError):
                        changes["error"] = DEVICE_ERRORS[message.code]
                    elif isinstance(message, Pong):
                        pending = connection.pending
                        if (
                            not pending
                            or pending.result.done()
                            or pending.ping_id != message.ping_id
                        ):
                            continue
                        elapsed = monotonic() - pending.sent_at
                        if elapsed >= PING_TIMEOUT:
                            continue
                        latency_ms = round(elapsed * 1000, 2)
                        changes["latency_ms"] = latency_ms
                        pending.result.set_result(latency_ms)
                    self.publish(self.status.model_copy(update=changes))
            except ValidationError:
                code, reason = 1008, "Invalid Pi message"
            except asyncio.TimeoutError:
                code = 4001
                reason = "Pi heartbeat timed out" if registered else "Pi registration timed out"
            finally:
                self.detach(connection, reason)
        if scope.cancel_called:
            code, reason = connection.closing
        if code != 1000:
            try:
                await socket.close(code, reason)
            except (WebSocketDisconnect, OSError):
                pass

    async def ping(self) -> float:
        connection = self.connection
        if not connection:
            raise HTTPException(409, "The Pi is offline.")
        if connection.pending:
            raise HTTPException(409, "A Pi ping is already in progress.")
        pending = PendingPing(uuid4().hex, monotonic(), asyncio.get_running_loop().create_future())
        connection.pending = pending
        try:
            await asyncio.wait_for(
                connection.socket.send_json({"type": "ping", "ping_id": pending.ping_id}),
                timeout=PING_TIMEOUT,
            )
            remaining = max(0, PING_TIMEOUT - (monotonic() - pending.sent_at))
            result = await asyncio.wait_for(pending.result, timeout=remaining)
        except asyncio.TimeoutError:
            raise HTTPException(504, "The Pi did not answer the ping in time.") from None
        except (WebSocketDisconnect, OSError, RuntimeError):
            result = None
        finally:
            connection.pending = None
        if result is None:
            raise HTTPException(409, "The Pi connection dropped during the ping.")
        return result


@router.websocket("/ws/pi/{device_id}")
async def pi_socket(socket: WebSocket, device_id: str) -> None:
    monitor: PiMonitor = socket.app.state.pi_monitor
    if not monitor.authorized(device_id, bearer_token(socket.headers.get("Authorization"))):
        await socket.close(code=1008)
        return
    await socket.accept()
    await monitor.serve(socket)


@router.websocket("/ws/pi-status")
async def pi_status_socket(socket: WebSocket) -> None:
    await socket.accept()
    try:
        frame = await asyncio.wait_for(socket.receive(), timeout=6)
        if frame["type"] == "websocket.disconnect":
            return
        token = frame.get("text")
        if not token or len(token) > 8192 or any(char.isspace() for char in token):
            raise TokenVerificationError
        verifier: PrincipalVerifier = socket.app.state.principal_verifier
        await asyncio.wait_for(verifier.verify(token), timeout=6)
    except (TokenVerificationError, asyncio.TimeoutError):
        await socket.close(4401, "Valid browser authentication required")
        return
    monitor: PiMonitor = socket.app.state.pi_monitor
    await monitor.watch(socket)


@router.get("/pi/status")
async def pi_status(
    request: Request, principal: Annotated[Principal, Depends(require_principal)]
) -> PiStatus:
    monitor: PiMonitor = request.app.state.pi_monitor
    return monitor.status


@router.post("/pi/ping")
async def ping_pi(
    request: Request, principal: Annotated[Principal, Depends(require_principal)]
) -> dict[str, float]:
    monitor: PiMonitor = request.app.state.pi_monitor
    return {"latency_ms": await monitor.ping()}
