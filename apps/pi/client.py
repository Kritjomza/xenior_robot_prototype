from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import socket
import ssl
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from urllib.parse import quote, unquote, urlsplit

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus, InvalidURI

LOG = logging.getLogger("deltax.pi")
WIRE_LOG = logging.Logger("deltax.pi.websocket")
WIRE_LOG.disabled = True  # WebSocket debug logs include the Authorization header.
HEARTBEAT_INTERVAL = 2
IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,100}")
ConnectionType = Literal["lan", "wifi", "unknown"]


@dataclass(frozen=True)
class Config:
    url: str
    token: str = field(repr=False)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Config:
        device_id = env.get("DELTA_PI_DEVICE_ID", "").strip() or "deltax-01"
        if "/" in device_id or device_id in {".", ".."}:
            raise ValueError("DELTA_PI_DEVICE_ID must fit in one URL path segment.")

        token = env.get("DELTA_PI_DEVICE_TOKEN", "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._~-]+", token):
            raise ValueError("Set DELTA_PI_DEVICE_TOKEN to the URL-safe token used by the backend.")

        url = env.get("DELTA_PI_WS_URL", "").strip()
        try:
            endpoint = urlsplit(url)
            valid_port = endpoint.port != 0
        except ValueError:
            raise ValueError("DELTA_PI_WS_URL contains an invalid host or port.") from None
        if (
            endpoint.scheme not in {"ws", "wss"}
            or not endpoint.hostname
            or not valid_port
            or any(char.isspace() or ord(char) < 32 for char in url)
            or any(char in url for char in "@?#")
        ):
            raise ValueError("Set DELTA_PI_WS_URL to a ws:// or wss:// URL without credentials.")

        if unquote(endpoint.path) not in {"", "/", f"/api/v1/ws/pi/{device_id}"}:
            raise ValueError("DELTA_PI_WS_URL must target /api/v1/ws/pi/<DELTA_PI_DEVICE_ID>.")
        path = f"/api/v1/ws/pi/{quote(device_id, safe='')}"
        return cls(endpoint._replace(path=path).geturl(), token)


class DirectConnection(connect):
    def process_redirect(self, exc: Exception) -> Exception:
        # websockets 15 can forward Authorization when following redirects.
        return exc


@dataclass(frozen=True)
class Interface:
    name: str = ""
    kind: ConnectionType = "unknown"


def connection_interface(
    local: tuple, peer: tuple, sysfs: Path = Path("/sys/class/net")
) -> Interface:
    """Look up the route for the established TCP socket, including its source address."""
    try:
        source, sport = local[:2]
        destination, dport = peer[:2]
        command = [
            "ip",
            "-j",
            "route",
            "get",
            destination.split("%")[0],
            "from",
            source.split("%")[0],
            "ipproto",
            "tcp",
            "sport",
            str(sport),
            "dport",
            str(dport),
        ]
        scope = (peer[3] or local[3]) if len(peer) == 4 else 0
        if scope:
            command.extend(["oif", socket.if_indextoname(scope)])
        result = subprocess.run(command, capture_output=True, check=True, timeout=0.75)
        name = json.loads(result.stdout)[0]["dev"]
        interface = sysfs / name
        if (interface / "wireless").is_dir() or (interface / "phy80211").exists():
            return Interface(name, "wifi")
        if (interface / "device").exists() and (interface / "type").read_text().strip() == "1":
            return Interface(name, "lan")
        return Interface(name)
    except (OSError, subprocess.SubprocessError, ValueError, IndexError, KeyError, TypeError):
        # An unavailable route or device cannot be classified from other active interfaces.
        return Interface()


async def active_interface(websocket: ClientConnection) -> Interface:
    return await asyncio.to_thread(
        connection_interface, websocket.local_address, websocket.remote_address
    )


async def send_heartbeats(websocket: ClientConnection, interface: Interface) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + HEARTBEAT_INTERVAL
    while True:
        await asyncio.sleep(max(0, deadline - loop.time()))
        deadline = loop.time() + HEARTBEAT_INTERVAL
        await websocket.send('{"type":"heartbeat"}')
        current = await active_interface(websocket)
        if current != interface:
            await websocket.send(
                json.dumps({"type": "device_status", "connection_type": current.kind})
            )
            LOG.info("Connection interface changed (%s).", current.kind)
            interface = current


def ping_id_from(frame: str | bytes) -> str | None:
    if isinstance(frame, str):
        try:
            message = json.loads(frame)
        except (ValueError, RecursionError):
            return None
        if isinstance(message, dict) and message.keys() == {"type", "ping_id"}:
            ping_id = message["ping_id"]
            if (
                message["type"] == "ping"
                and isinstance(ping_id, str)
                and IDENTIFIER.fullmatch(ping_id)
            ):
                return ping_id
    return None


async def receive_pings(websocket: ClientConnection) -> None:
    while True:
        ping_id = ping_id_from(await websocket.recv())
        if ping_id is None:
            LOG.warning("Received an invalid backend message.")
            await websocket.send('{"type":"error","code":"internal_error"}')
        else:
            await websocket.send(json.dumps({"type": "pong", "ping_id": ping_id}))


async def monitor(websocket: ClientConnection) -> None:
    interface = await active_interface(websocket)
    await websocket.send(json.dumps({"type": "register", "connection_type": interface.kind}))
    LOG.info("Sent registration (%s).", interface.kind)
    tasks = [
        asyncio.create_task(send_heartbeats(websocket, interface)),
        asyncio.create_task(receive_pings(websocket)),
    ]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def run(config: Config) -> None:
    loop = asyncio.get_running_loop()
    delay = 1
    while True:
        connected_at = None
        try:
            async with DirectConnection(
                config.url,
                additional_headers={"Authorization": f"Bearer {config.token}"},
                proxy=None,
                max_size=4096,
                logger=WIRE_LOG,
            ) as websocket:
                connected_at = loop.time()
                await monitor(websocket)
        except InvalidStatus as exc:
            status = exc.response.status_code
            if status in (401, 403):
                LOG.warning(
                    "Device authentication rejected (HTTP %d). Check the device ID and token.",
                    status,
                )
            else:
                LOG.warning("WebSocket upgrade rejected (HTTP %d). Check the backend URL.", status)
        except ConnectionClosed as exc:
            code = exc.rcvd.code if exc.rcvd else 1006
            if code == 4002:
                LOG.warning(
                    "Connection replaced (4002). Check for another client using this device ID."
                )
            else:
                LOG.warning("WebSocket disconnected (close code %d).", code)
        except ssl.SSLError:
            LOG.warning("TLS connection failed. Check the backend certificate and Pi clock.")
        except (asyncio.TimeoutError, OSError, InvalidHandshake, InvalidURI):
            LOG.warning("WebSocket connection failed. Check the backend URL and network.")

        # A brief upgrade or an immediate policy close should still back off.
        if connected_at is not None and loop.time() - connected_at >= 3 * HEARTBEAT_INTERVAL:
            delay = 1
        LOG.info("Reconnecting in %d second(s).", delay)
        await asyncio.sleep(delay)
        delay = min(delay * 2, 30)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = Config.from_env(os.environ)
    except ValueError as exc:
        LOG.error("%s", exc)
        return 2
    try:
        asyncio.run(run(config))
    except KeyboardInterrupt:
        LOG.info("Pi client stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
