import { useEffect, useRef, useState } from "react";
import { getAccessToken, post } from "../api";

const connectionTypes = { lan: "LAN", wifi: "Wi-Fi", unknown: "Unknown" };

type PiStatus = {
  device_id: string;
  online: boolean;
  connection_type: keyof typeof connectionTypes;
  latency_ms: number | null;
  last_seen: string | null;
  error: string | null;
};

function isPiStatus(value: unknown): value is PiStatus {
  if (!value || typeof value !== "object") return false;
  const status = value as Record<string, unknown>;
  return (
    typeof status.device_id === "string" &&
    typeof status.online === "boolean" &&
    typeof status.connection_type === "string" &&
    Object.hasOwn(connectionTypes, status.connection_type) &&
    (status.latency_ms === null ||
      (typeof status.latency_ms === "number" &&
        Number.isFinite(status.latency_ms) && status.latency_ms >= 0)) &&
    (status.last_seen === null ||
      (typeof status.last_seen === "string" && Number.isFinite(Date.parse(status.last_seen)))) &&
    (status.error === null || typeof status.error === "string")
  );
}

export function PiMonitor() {
  const active = useRef<{ close: () => void } | null>(null);
  const [connection, setConnection] = useState<"Disconnected" | "Connecting" | "Connected">("Disconnected");
  const [status, setStatus] = useState<PiStatus | null>(null);
  const [error, setError] = useState("");
  const [pinging, setPinging] = useState(false);

  useEffect(() => () => active.current?.close(), []);

  function disconnect(message = "") {
    active.current?.close();
    setConnection("Disconnected");
    setStatus(null);
    setError(message);
    setPinging(false);
  }

  function connect() {
    if (active.current) return;
    const token = getAccessToken();
    if (!token) {
      setError("Sign in to monitor the Raspberry Pi.");
      return;
    }
    const url = new URL("/api/v1/ws/pi-status", window.location.href);
    url.protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    let socket: WebSocket;
    try {
      socket = new WebSocket(url);
    } catch {
      setError("Could not open the Pi monitor connection. Check the backend and try again.");
      return;
    }
    function armWatchdog() {
      window.clearTimeout(watchdog);
      watchdog = window.setTimeout(() => disconnect("No status received from the backend. Reconnect to retry."), 15000);
    }
    let watchdog: number | undefined;
    active.current = {
      close: () => {
        active.current = null;
        window.clearTimeout(watchdog);
        socket.onopen = socket.onclose = socket.onerror = socket.onmessage = null;
        socket.close();
      },
    };
    setError("");
    setConnection("Connecting");
    armWatchdog();
    socket.onopen = () => socket.send(token);
    socket.onclose = (event) => disconnect(
      event.code === 4401
        ? "The backend rejected your session. Sign in again and reconnect."
        : "Pi monitoring disconnected from the backend. Reconnect to retry.",
    );
    socket.onerror = () => disconnect("Could not reach the Pi monitor. Check the backend and reconnect.");
    socket.onmessage = (event) => {
      try {
        const next: unknown = JSON.parse(event.data);
        if (!isPiStatus(next)) throw new Error("Invalid Pi status");
        setStatus(next);
        setConnection("Connected");
        armWatchdog();
      } catch {
        disconnect("The backend sent invalid Pi status. Reconnect to retry.");
      }
    };
  }

  async function ping() {
    const session = active.current;
    if (!session) return;
    setPinging(true);
    setError("");
    try {
      await post<{ latency_ms: number }>("pi/ping");
    } catch (failure) {
      if (active.current === session) {
        setError(failure instanceof Error ? failure.message : "Could not ping the Pi.");
      }
    } finally {
      if (active.current === session) setPinging(false);
    }
  }

  return (
    <section className="pi-monitor" aria-labelledby="pi-monitor-title">
      <header>
        <div>
          <h2 id="pi-monitor-title">Raspberry Pi monitor</h2>
          <p>Monitoring only. Physical motion controls are unavailable.</p>
        </div>
        <div className="pi-monitor-actions">
          <button className="primary" disabled={connection !== "Disconnected"} onClick={connect}>Connect</button>
          <button disabled={connection === "Disconnected"} onClick={() => disconnect()}>Disconnect</button>
          <button disabled={!status?.online || pinging} onClick={() => void ping()}>
            {pinging ? "Pinging…" : "Ping Pi"}
          </button>
        </div>
      </header>
      <dl>
        <div><dt>Browser to backend</dt><dd role="status">{connection}</dd></div>
        <div>
          <dt>Pi device{status ? ` · ${status.device_id}` : ""}</dt>
          <dd role="status" className={status?.online ? "pi-online" : undefined}>
            {status ? (status.online ? "Online" : "Offline") : "Unavailable"}
          </dd>
        </div>
        <div><dt>Connection type</dt><dd>{status ? connectionTypes[status.connection_type] : "Unknown"}</dd></div>
        <div><dt>Last round trip</dt><dd>{status?.latency_ms != null ? `${status.latency_ms} ms` : "—"}</dd></div>
        <div><dt>Last seen</dt><dd>{status?.last_seen ? <time dateTime={status.last_seen}>{new Date(status.last_seen).toLocaleString()}</time> : "—"}</dd></div>
      </dl>
      {status?.error && <p className="pi-monitor-error" role="status">{status.error}</p>}
      {error && <p className="pi-monitor-error" role="alert">{error}</p>}
    </section>
  );
}
