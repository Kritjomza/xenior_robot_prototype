import asyncio
import json
import ssl
import subprocess
import tempfile
import unittest
from contextlib import asynccontextmanager, suppress
from http import HTTPStatus
from pathlib import Path
from unittest.mock import AsyncMock, patch

from websockets.asyncio.server import serve

from apps.pi import client

TOKEN = "test-device-token"


class ConfigTests(unittest.TestCase):
    def test_ws_and_wss_configuration(self):
        for url, device_id, expected in [
            ("ws://192.168.1.20:8001", "", "ws://192.168.1.20:8001/api/v1/ws/pi/deltax-01"),
            ("wss://example.test/api/v1/ws/pi/lab.pi", "lab.pi", None),
        ]:
            with self.subTest(url=url):
                config = client.Config.from_env(
                    {
                        "DELTA_PI_WS_URL": url,
                        "DELTA_PI_DEVICE_TOKEN": TOKEN,
                        "DELTA_PI_DEVICE_ID": device_id,
                    }
                )
                self.assertEqual(config.url, expected or url)
                self.assertEqual(config.token, TOKEN)
                self.assertNotIn(TOKEN, repr(config))

    def test_rejects_invalid_configuration_with_safe_messages(self):
        for overrides in [
            {"DELTA_PI_DEVICE_TOKEN": ""},
            {"DELTA_PI_DEVICE_TOKEN": f"bad token {TOKEN}"},
            {"DELTA_PI_WS_URL": "http://example.test"},
            {"DELTA_PI_WS_URL": f"ws://user:{TOKEN}@example.test"},
            {"DELTA_PI_WS_URL": f"wss://example.test?token={TOKEN}"},
            {"DELTA_PI_WS_URL": "wss://example.test/api/v1/ws/pi/other"},
        ]:
            env = {"DELTA_PI_WS_URL": "wss://example.test", "DELTA_PI_DEVICE_TOKEN": TOKEN}
            with self.subTest(overrides=overrides):
                with self.assertRaises(ValueError) as error:
                    client.Config.from_env({**env, **overrides})
                self.assertNotIn(TOKEN, str(error.exception))


class InterfaceTests(unittest.TestCase):
    def test_uses_the_connected_tcp_flow_to_choose_between_active_links(self):
        local = ("192.168.1.3", 57230)
        peer = ("192.168.1.20", 8001)
        with tempfile.TemporaryDirectory() as sysfs:
            devices = Path(sysfs)
            (devices / "wlan0" / "wireless").mkdir(parents=True)
            (devices / "eth0" / "device").mkdir(parents=True)
            (devices / "eth0" / "type").write_text("1\n")
            (devices / "tun0").mkdir()
            for name, expected in [("wlan0", "wifi"), ("eth0", "lan"), ("tun0", "unknown")]:
                with self.subTest(name=name), patch.object(client.subprocess, "run") as run:
                    run.return_value.stdout = json.dumps([{"dev": name}])
                    self.assertEqual(
                        client.connection_interface(local, peer, devices),
                        client.Interface(name, expected),
                    )
                    run.assert_called_once_with(
                        [
                            "ip",
                            "-j",
                            "route",
                            "get",
                            "192.168.1.20",
                            "from",
                            "192.168.1.3",
                            "ipproto",
                            "tcp",
                            "sport",
                            "57230",
                            "dport",
                            "8001",
                        ],
                        capture_output=True,
                        check=True,
                        timeout=0.75,
                    )

    def test_ipv6_scope_and_route_lookup_failure(self):
        with (
            patch.object(client.socket, "if_indextoname", return_value="wlan0") as interface_name,
            patch.object(
                client.subprocess, "run", side_effect=subprocess.TimeoutExpired("ip", 1)
            ) as run,
        ):
            actual = client.connection_interface(("fe80::1", 57230, 0, 2), ("fe80::2", 8001, 0, 2))
            self.assertEqual(actual, client.Interface())
            self.assertEqual(run.call_args.args[0][-2:], ["oif", "wlan0"])
            interface_name.assert_called_once_with(2)


async def recv_json(websocket, timeout=3):
    frame = await asyncio.wait_for(websocket.recv(), timeout)
    if not isinstance(frame, str):
        raise AssertionError("The client sent a binary WebSocket frame")
    return json.loads(frame)


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_wss_enables_tls_and_reports_certificate_errors_safely(self):
        dial = AsyncMock(side_effect=ssl.SSLCertVerificationError(TOKEN))
        config = client.Config("wss://example.test/api/v1/ws/pi/deltax-01", TOKEN)
        with (
            patch.object(asyncio.get_running_loop(), "create_connection", dial),
            patch.object(client.asyncio, "sleep", AsyncMock(side_effect=asyncio.CancelledError)),
            self.assertLogs(client.LOG, level="INFO") as logs,
            self.assertRaises(asyncio.CancelledError),
        ):
            await client.run(config)
        self.assertIs(dial.call_args.kwargs["ssl"], True)
        self.assertEqual(dial.call_args.kwargs["server_hostname"], "example.test")
        messages = "\n".join(logs.output)
        self.assertIn("TLS connection failed", messages)
        self.assertNotIn(TOKEN, messages)

    async def test_register_heartbeat_ping_status_and_reconnect(self):
        connections = asyncio.Queue()

        async def accept(websocket):
            await connections.put(websocket)
            await websocket.wait_closed()

        async with serve(accept, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            config = client.Config(f"ws://127.0.0.1:{port}/api/v1/ws/pi/deltax-01", TOKEN)
            interface = AsyncMock(return_value=client.Interface("eth0", "lan"))
            with (
                patch.object(client, "active_interface", interface),
                self.assertLogs(client.LOG, level="INFO") as logs,
            ):
                task = asyncio.create_task(client.run(config))
                try:
                    first = await asyncio.wait_for(connections.get(), 2)
                    self.assertEqual(first.request.path, "/api/v1/ws/pi/deltax-01")
                    self.assertEqual(first.request.headers["Authorization"], f"Bearer {TOKEN}")
                    register = await recv_json(first, timeout=1)
                    self.assertEqual(register, {"type": "register", "connection_type": "lan"})
                    started = asyncio.get_running_loop().time()
                    await first.send('{"type":"ping","ping_id":"Ab_01-xyz"}')
                    self.assertEqual(
                        await recv_json(first, timeout=1), {"type": "pong", "ping_id": "Ab_01-xyz"}
                    )
                    await first.send(b'{"type":"ping","ping_id":"ignored"}')
                    self.assertEqual(
                        await recv_json(first, timeout=1),
                        {"type": "error", "code": "internal_error"},
                    )
                    interface.return_value = client.Interface("wlan0", "wifi")
                    for expected_at in (2, 4):
                        self.assertEqual(await recv_json(first), {"type": "heartbeat"})
                        elapsed = asyncio.get_running_loop().time() - started
                        self.assertAlmostEqual(elapsed, expected_at, delta=0.6)
                        if expected_at == 2:
                            self.assertEqual(
                                await recv_json(first),
                                {"type": "device_status", "connection_type": "wifi"},
                            )

                    await first.close(code=1012, reason=TOKEN)
                    second = await asyncio.wait_for(connections.get(), 3)
                    self.assertEqual(second.request.headers["Authorization"], f"Bearer {TOKEN}")
                    self.assertEqual(
                        await recv_json(second), {"type": "register", "connection_type": "wifi"}
                    )
                finally:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
            self.assertIn("close code 1012", "\n".join(logs.output))
            self.assertNotIn(TOKEN, "\n".join(logs.output))

    async def test_reports_authentication_failure_without_logging_credentials(self):
        attempts = 0
        connected = asyncio.Event()

        def reject_once(websocket, request):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                # A server or proxy could send request data back in its error response.
                return websocket.respond(HTTPStatus.FORBIDDEN, request.headers["Authorization"])
            return None

        async def accept(websocket):
            connected.set()
            await websocket.wait_closed()

        async with serve(accept, "127.0.0.1", 0, process_request=reject_once) as server:
            port = server.sockets[0].getsockname()[1]
            config = client.Config(f"ws://127.0.0.1:{port}/api/v1/ws/pi/deltax-01", TOKEN)
            with self.assertLogs(client.LOG, level="INFO") as logs:
                task = asyncio.create_task(client.run(config))
                try:
                    await asyncio.wait_for(connected.wait(), 4)
                finally:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
        messages = "\n".join(logs.output)
        self.assertIn("Device authentication rejected (HTTP 403)", messages)
        self.assertNotIn(TOKEN, messages)

    async def test_backoff_caps_at_30_and_does_not_log_exception_details(self):
        waits = []

        @asynccontextmanager
        async def failed_connection(*args, **kwargs):
            raise OSError(TOKEN)
            yield

        async def record_delay(delay):
            waits.append(delay)
            if len(waits) == 8:
                raise asyncio.CancelledError

        config = client.Config("ws://example.test/api/v1/ws/pi/deltax-01", TOKEN)
        with (
            patch.object(client, "DirectConnection", failed_connection),
            patch.object(client.asyncio, "sleep", record_delay),
            self.assertLogs(client.LOG, level="INFO") as logs,
            self.assertRaises(asyncio.CancelledError),
        ):
            await client.run(config)
        self.assertEqual(waits, [1, 2, 4, 8, 16, 30, 30, 30])
        self.assertNotIn(TOKEN, "\n".join(logs.output))
