import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from app.auth import StaticTestPrincipalVerifier
from app.main import create_app
from app.services import pi_monitor
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

PI = "/api/v1/ws/pi/deltax-01"
WATCH = "/api/v1/ws/pi-status"
STATUS = "/api/v1/pi/status"
PING = "/api/v1/pi/ping"
PI_HEADERS = {"Authorization": "Bearer test-device-token"}
BROWSER_TOKEN = "test-browser-token"
BROWSER_HEADERS = {"Authorization": f"Bearer {BROWSER_TOKEN}"}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("DELTA_PI_DEVICE_TOKEN", "test-device-token")
    monkeypatch.delenv("DELTA_PI_DEVICE_ID", raising=False)
    with TestClient(create_app(StaticTestPrincipalVerifier(BROWSER_TOKEN))) as client:
        yield client


def register(socket, connection_type="lan"):
    socket.send_json({"type": "register", "connection_type": connection_type})


@pytest.mark.parametrize(
    ("path", "headers"),
    [
        (PI, {}),
        (PI, BROWSER_HEADERS),
        (PI, {"Authorization": "Bearer incorrect"}),
        (PI + "?token=test-device-token", {}),
        ("/api/v1/ws/pi/unknown", PI_HEADERS),
    ],
)
def test_device_denied_before_upgrade(client, path, headers):
    with (
        pytest.raises(WebSocketDisconnect) as closed,
        client.websocket_connect(path, headers=headers),
    ):
        pytest.fail("The device handshake was accepted")
    assert closed.value.code == 1008
    assert not client.get(STATUS, headers=BROWSER_HEADERS).json()["online"]


def test_device_auth_fails_closed_without_a_configured_token(monkeypatch):
    monkeypatch.delenv("DELTA_PI_DEVICE_TOKEN", raising=False)
    with TestClient(create_app(StaticTestPrincipalVerifier(BROWSER_TOKEN))) as client:
        with (
            pytest.raises(WebSocketDisconnect) as closed,
            client.websocket_connect(PI, headers=PI_HEADERS),
        ):
            pytest.fail("The unconfigured device handshake was accepted")
        assert closed.value.code == 1008
        assert (
            "authentication is not configured"
            in client.get(STATUS, headers=BROWSER_HEADERS).json()["error"]
        )


def test_browser_authentication_is_separate(client):
    for headers in ({}, PI_HEADERS):
        assert client.get(STATUS, headers=headers).status_code == 401
        assert client.post(PING, headers=headers).status_code == 401
    with client.websocket_connect(WATCH) as browser:
        browser.send_text("test-device-token")
        with pytest.raises(WebSocketDisconnect) as closed:
            browser.receive_json()
        assert closed.value.code == 4401
    assert client.post(PING, headers=BROWSER_HEADERS).status_code == 409


def test_registration_updates_browser_and_disconnect_is_independent(client):
    with client.websocket_connect(WATCH) as observer:
        observer.send_text(BROWSER_TOKEN)
        initial = observer.receive_json()
        assert initial == {
            "device_id": "deltax-01",
            "online": False,
            "connection_type": "unknown",
            "latency_ms": None,
            "last_seen": None,
            "error": None,
        }
        with client.websocket_connect(PI, headers=PI_HEADERS) as pi:
            register(pi)
            online = observer.receive_json()
            assert online["online"] and online["last_seen"].endswith("Z")
            assert online["connection_type"] == "lan"
            with client.websocket_connect(WATCH) as second_observer:
                second_observer.send_text(BROWSER_TOKEN)
                assert second_observer.receive_json() == online
            pi.send_json({"type": "heartbeat"})
            assert observer.receive_json()["last_seen"] >= online["last_seen"]
            pi.send_json({"type": "error", "code": "network_error"})
            assert observer.receive_json()["error"] == "The Pi reported a network error."
            pi.send_json({"type": "device_status", "connection_type": "wifi"})
            updated = observer.receive_json()
            assert updated["connection_type"] == "wifi" and updated["error"] is None
            assert client.get(STATUS, headers=BROWSER_HEADERS).json() == updated
            assert client.get("/api/v1/state", headers=BROWSER_HEADERS).json()["mode"] == "mock"
        offline = observer.receive_json()
        assert not offline["online"] and offline["last_seen"] == updated["last_seen"]


@pytest.mark.parametrize(
    "send_invalid",
    [
        lambda pi: pi.send_text("{broken"),
        lambda pi: pi.send_bytes(b'{"type":"heartbeat"}'),
        lambda pi: pi.send_json({"type": "device_status", "connection_type": "ethernet"}),
        lambda pi: pi.send_json({"type": "heartbeat", "extra": True}),
        lambda pi: pi.send_json({"type": "pong", "ping_id": 12}),
        lambda pi: pi.send_json({"type": "error", "code": "test-device-token"}),
        lambda pi: register(pi),
    ],
)
def test_invalid_post_registration_message_marks_device_offline(client, send_invalid):
    with client.websocket_connect(PI, headers=PI_HEADERS) as pi:
        register(pi)
        send_invalid(pi)
        with pytest.raises(WebSocketDisconnect) as closed:
            pi.receive_json()
        assert closed.value.code == 1008
        status = client.get(STATUS, headers=BROWSER_HEADERS).json()
        assert not status["online"] and status["error"]
        assert "test-device-token" not in status["error"]


def test_heartbeat_timeout_is_six_seconds_even_with_device_status(client):
    assert pi_monitor.HEARTBEAT_TIMEOUT == 6
    with (
        client.websocket_connect(WATCH) as browser,
        client.websocket_connect(PI, headers=PI_HEADERS) as pi,
    ):
        browser.send_text(BROWSER_TOKEN)
        assert not browser.receive_json()["online"]
        register(pi)
        assert browser.receive_json()["online"]
        pi.send_json({"type": "heartbeat"})
        assert browser.receive_json()["online"]
        start = time.monotonic()
        time.sleep(1)
        pi.send_json({"type": "device_status", "connection_type": "unknown"})
        assert browser.receive_json()["connection_type"] == "unknown"
        with pytest.raises(WebSocketDisconnect) as closed:
            pi.receive_json()
        assert closed.value.code == 4001
        assert 5.5 <= time.monotonic() - start < 7.5
        offline = client.get(STATUS, headers=BROWSER_HEADERS).json()
        assert not offline["online"] and offline["error"] == "Pi heartbeat timed out"


def test_registration_deadline_and_custom_device_id(monkeypatch):
    monkeypatch.setenv("DELTA_PI_DEVICE_TOKEN", "test-device-token")
    monkeypatch.setenv("DELTA_PI_DEVICE_ID", "lab-pi")
    monkeypatch.setattr(pi_monitor, "HEARTBEAT_TIMEOUT", 0.2)
    with TestClient(create_app(StaticTestPrincipalVerifier(BROWSER_TOKEN))) as client:
        with client.websocket_connect("/api/v1/ws/pi/lab-pi", headers=PI_HEADERS) as pi:
            with pytest.raises(WebSocketDisconnect) as closed:
                pi.receive_json()
            assert closed.value.code == 4001 and "registration" in closed.value.reason
        status = client.get(STATUS, headers=BROWSER_HEADERS).json()
        assert status["device_id"] == "lab-pi" and not status["online"]


def test_ping_matches_id_and_uses_server_elapsed_time(client, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(pi_monitor, "monotonic", lambda: clock[0])
    with (
        ThreadPoolExecutor(max_workers=1) as requests,
        client.websocket_connect(WATCH) as browser,
        client.websocket_connect(PI, headers=PI_HEADERS) as pi,
    ):
        browser.send_text(BROWSER_TOKEN)
        assert not browser.receive_json()["online"]
        register(pi)
        assert browser.receive_json()["online"]
        response = requests.submit(client.post, PING, headers=BROWSER_HEADERS)
        ping = pi.receive_json()
        assert ping["type"] == "ping" and ping["ping_id"]
        assert client.post(PING, headers=BROWSER_HEADERS).status_code == 409
        pi.send_json({"type": "pong", "ping_id": "wrong-id"})
        pi.send_json({"type": "heartbeat"})
        assert browser.receive_json()["latency_ms"] is None
        assert not response.done()
        clock[0] += 0.042
        pi.send_json({"type": "pong", "ping_id": ping["ping_id"]})
        assert response.result(timeout=2).json() == {"latency_ms": 42.0}
        assert browser.receive_json()["latency_ms"] == 42.0


def test_unanswered_ping_expires_and_late_pong_is_ignored(client, monkeypatch):
    monkeypatch.setattr(pi_monitor, "PING_TIMEOUT", 0.2)
    with (
        ThreadPoolExecutor(max_workers=1) as requests,
        client.websocket_connect(WATCH) as browser,
        client.websocket_connect(PI, headers=PI_HEADERS) as pi,
    ):
        browser.send_text(BROWSER_TOKEN)
        assert not browser.receive_json()["online"]
        register(pi)
        assert browser.receive_json()["online"]
        response = requests.submit(client.post, PING, headers=BROWSER_HEADERS)
        ping = pi.receive_json()
        assert response.result(timeout=2).status_code == 504
        pi.send_json({"type": "pong", "ping_id": ping["ping_id"]})
        pi.send_json({"type": "heartbeat"})
        status = browser.receive_json()
        assert status["online"] and status["latency_ms"] is None


def test_latest_registered_device_replaces_previous_and_can_reconnect(client):
    with client.websocket_connect(WATCH) as browser:
        browser.send_text(BROWSER_TOKEN)
        assert not browser.receive_json()["online"]
        with client.websocket_connect(PI, headers=PI_HEADERS) as old:
            register(old)
            assert browser.receive_json()["connection_type"] == "lan"
            with client.websocket_connect(PI, headers=PI_HEADERS) as invalid:
                invalid.send_json({"type": "heartbeat"})
                with pytest.raises(WebSocketDisconnect) as rejected:
                    invalid.receive_json()
                assert rejected.value.code == 1008
            assert client.get(STATUS, headers=BROWSER_HEADERS).json()["online"]

            with ThreadPoolExecutor(max_workers=1) as requests:
                ping = requests.submit(client.post, PING, headers=BROWSER_HEADERS)
                assert old.receive_json()["type"] == "ping"
                with client.websocket_connect(PI, headers=PI_HEADERS) as replacement:
                    register(replacement, "wifi")
                    with pytest.raises(WebSocketDisconnect) as closed:
                        old.receive_json()
                    assert closed.value.code == 4002
                    assert ping.result(timeout=2).status_code == 409
                    switched = browser.receive_json()
                    assert switched["online"] and switched["connection_type"] == "wifi"
                    assert client.get(STATUS, headers=BROWSER_HEADERS).json() == switched
            assert not browser.receive_json()["online"]

        with client.websocket_connect(PI, headers=PI_HEADERS) as returning:
            register(returning, "unknown")
            status = browser.receive_json()
            assert status["online"] and status["connection_type"] == "unknown"
            assert status["error"] is None and status["latency_ms"] is None


def test_monitor_shutdown_clears_online_status(client):
    with (
        client.websocket_connect(WATCH) as browser,
        client.websocket_connect(PI, headers=PI_HEADERS) as pi,
    ):
        browser.send_text(BROWSER_TOKEN)
        assert not browser.receive_json()["online"]
        register(pi)
        assert browser.receive_json()["online"]
        monitor = client.app.state.pi_monitor
        client.portal.call(monitor.close)
        assert not browser.receive_json()["online"]
        with pytest.raises(WebSocketDisconnect) as closed:
            pi.receive_json()
        assert closed.value.code == 1012
