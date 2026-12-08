# DeltaX Web-to-Pi protocol

## Open the device connection

The Raspberry Pi opens a WebSocket at `/api/v1/ws/pi/{device_id}`. Configure the backend with `DELTA_PI_DEVICE_ID` (default `deltax-01`) and `DELTA_PI_DEVICE_TOKEN` (required for device admission). Use the same device ID and a URL-safe secret on the Pi. Send the secret only in the upgrade request header:

```http
Authorization: Bearer <DEVICE_TOKEN>
```

| Environment | Example |
| --- | --- |
| Trusted local test network | `ws://<LAN_BACKEND_HOST>:<PORT>/api/v1/ws/pi/deltax-01` |
| Cloud | `wss://<BACKEND_HOST>/api/v1/ws/pi/deltax-01` |

Use TLS for cloud and have the existing reverse proxy forward the WebSocket upgrade and Authorization header. Store the device token on the backend and Pi. Keep it out of the URL, browser configuration, and logs. An unconfigured token, missing or invalid credentials, and an unknown device ID all reject the upgrade with HTTP 403 (the app closes before accepting).

## Messages and timing

Send a JSON object as a text frame of at most 4,096 characters. Field names and enum values are case-sensitive. Each message contains exactly the fields listed below.

| Direction | Example | Fields and behavior |
| --- | --- | --- |
| Pi → backend | `{"type":"register","connection_type":"lan"}` | First message, sent once per connection and within **6 seconds** of upgrade. A valid registration marks the Pi Online. The device ID comes from the URL. |
| Pi → backend | `{"type":"heartbeat"}` | Send every **2 seconds** while registered, including during a ping. If 6 seconds pass after registration or the last heartbeat, the backend marks it Offline and closes the socket. |
| Pi → backend | `{"type":"device_status","connection_type":"wifi"}` | Send when the interface carrying this connection changes or becomes known. Report Ethernet as `lan`, wireless as `wifi`, or an undetermined/other interface as `unknown`. The same values apply to registration. Clears the previous device-reported error. |
| Backend → Pi | `{"type":"ping","ping_id":"3f907c525d594637ab67cbcb4ccac419"}` | Sent when a signed-in browser requests a ping. `ping_id` is an opaque string. |
| Pi → backend | `{"type":"pong","ping_id":"3f907c525d594637ab67cbcb4ccac419"}` | Reply promptly with the exact `ping_id`. The ID must be 1–100 characters from `A–Z`, `a–z`, `0–9`, `_` or `-`. Unmatched, duplicate, and late replies are ignored. |
| Pi → backend | `{"type":"error","code":"network_error"}` | Report a diagnostic with `network_error` or `internal_error`. The backend publishes a fixed description for each code. Store detailed diagnostics on the Pi. |

Start the heartbeat schedule immediately after sending `register`. The backend sends no registration acknowledgement. Only `heartbeat` renews the deadline. The backend timestamps valid activity in UTC for Last Seen, excluding ignored pongs. RTT is the elapsed server monotonic time from sending the ping to receiving its matching pong, in milliseconds. One ping can be outstanding at a time and expires after **3 seconds**.

## Disconnects and reconnects

| Close code | Meaning |
| --- | --- |
| `1008` | Invalid JSON, binary data, unsupported fields or values, or incorrect registration order. The close reason is a fixed description. |
| `4001` | Registration or heartbeat deadline expired. |
| `4002` | A newer connection registered for the same device. |
| `1012` | The backend is shutting down or restarting. |

The newest valid registration wins. An authenticated handshake alone cannot replace the current session. After replacement, messages or cleanup from the superseded socket cannot change the active status. A new registration clears latency and errors. The last reported interface, RTT, and Last Seen remain available while the Pi is Offline.

After a dropped connection, reconnect with the same URL and credentials using exponential backoff from 1 to 30 seconds, then send a fresh `register` and restart heartbeats. On HTTP 403, check the device ID and token. On `4002`, check that a single client service is running for the configured device ID.

## Browser monitoring

- `GET /api/v1/pi/status` returns the current status. `POST /api/v1/pi/ping` returns `{"latency_ms":42.0}` after a matching pong, HTTP 409 when the Pi is offline, a ping is already running, or the connection drops during the ping, and HTTP 504 on timeout. Both endpoints use the existing Supabase bearer token.
- `/api/v1/ws/pi-status` accepts the Supabase access token as the browser's first text frame. It publishes the initial status and live updates after verification, with a snapshot at least every five seconds while idle. Missing, invalid, or expired browser authentication at connection time closes with `4401`. Disconnect closes that browser's subscription.
- Status contains `device_id`, `online`, `connection_type`, `latency_ms`, `last_seen` (UTC ISO 8601), and `error`. The last three fields may be null.
- Run one FastAPI worker and one API instance. Device connections, RTT requests, and state subscriptions are held in that process. The simulator uses its own state stream.
