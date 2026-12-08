# Run the DeltaX client on Raspberry Pi

You’ll need SSH access to the Pi, the backend address reachable from the Pi, and the same device token on both machines. The default device ID is `deltax-01`.

## 1. Prepare the backend

Set `DELTA_PI_DEVICE_TOKEN` in the API environment. If using a custom device ID, set `DELTA_PI_DEVICE_ID` to the same value on the backend and Pi. Start or restart the API with one worker. For a Windows host on a trusted local network, use its LAN or Wi-Fi address as the destination on the Pi. Start the API from the repository root and allow TCP port 8001 on the private network if needed. In PowerShell 7, you can enter the token using a masked prompt before launching the API.

```powershell
$env:DELTA_PI_DEVICE_TOKEN = Read-Host 'Device token' -MaskInput
.venv/Scripts/python -m uvicorn app.main:app --app-dir apps/api --host 0.0.0.0 --port 8001
```

For cloud, use the `wss://` address with a valid TLS certificate. The reverse proxy must forward the WebSocket upgrade and `Authorization` header. Configure the final endpoint URL if the proxy sends redirects.

## 2. Copy the client over SSH

From the computer with the repository, replace `pi-user` and `192.168.1.47` with the Pi’s SSH username and address. Run from the repository root.

```bash
ssh pi-user@192.168.1.47 "mkdir -p ~/deltax-pi"
scp apps/pi/client.py apps/pi/requirements.txt pi-user@192.168.1.47:~/deltax-pi/
ssh pi-user@192.168.1.47
```

## 3. Install dependencies on the Pi

On Raspberry Pi OS with Python 3.9, run the following in the Pi’s SSH terminal. `iproute2` supplies the `ip` command used to identify the connection’s interface.

```bash
cd ~/deltax-pi
python3 --version
sudo apt update
sudo apt install python3-venv iproute2 ca-certificates
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

These commands assume `python3 --version` reports `Python 3.9.x`. If your Pi OS has a different default and Python 3.9 is installed separately, use `python3.9 -m venv .venv` with that interpreter’s venv support.

## 4. Configure and run in the SSH terminal

Replace `192.168.1.20` with the address of the **backend host**. For cloud, use `wss://your-backend.example/api/v1/ws/pi/deltax-01` in place of the local URL. For a custom ID, export `DELTA_PI_DEVICE_ID` and use the matching path. An origin such as `ws://192.168.1.20:8001` also works and the client appends the device path.

```bash
cd ~/deltax-pi
export DELTA_PI_WS_URL='ws://192.168.1.20:8001/api/v1/ws/pi/deltax-01'
# Optional for a custom device ID. Update the URL above to match.
# export DELTA_PI_DEVICE_ID='lab-pi'
read -r -s -p 'Device token: ' DELTA_PI_DEVICE_TOKEN
printf '\n'
export DELTA_PI_DEVICE_TOKEN
.venv/bin/python client.py
```

Enter the same URL-safe token configured on the API. The hidden prompt keeps it out of shell history. Keep the SSH terminal open during testing. Stop the client with `Ctrl+C`, then run `unset DELTA_PI_DEVICE_TOKEN` to clear it from the shell.

## 5. Verify in DeltaX

1. **Registration.** In the browser, sign in, select **Real robot**, and click **Connect**. The Pi logs `Sent registration (lan).`, `Sent registration (wifi).`, or `Sent registration (unknown).` The **Pi device** row should show **Online** with the configured ID.
2. **Heartbeat.** Watch **Last seen** update about every two seconds with no action in the browser. The Pi should stay **Online** beyond the six-second heartbeat deadline.
3. **Ping/pong.** Click **Ping Pi**. **Last round trip** should show milliseconds. A successful reply confirms the Pi echoed the backend’s `ping_id`.
4. **Reconnect.** Keep the Pi client running. Stop the backend for several seconds and watch the Pi log retry delays of 1, 2, 4, 8, 16, then 30 seconds if the outage continues. Restart the backend with the same configuration. The Pi should send a fresh registration on its next successful attempt. Click **Connect** again in the browser if the monitor disconnected, then check **Online**, **Last seen**, and **Ping Pi** again.
5. **Interface.** Test once with a route over Ethernet and once with a route over Wi-Fi. Start a fresh client connection for each case and confirm **Connection type** matches the route to the backend. The client checks the connected socket’s route at registration and after each heartbeat. Loopback, tunnels, and interfaces the Pi cannot classify appear as **Unknown**.

If the client logs HTTP `403`, check the backend’s token and device ID first, then check that any reverse proxy forwards `Authorization`. A close code `4002` indicates another client registered for that device ID. Stop the duplicate client and retry. For a network or TLS error, verify the backend URL, reachability from the Pi, and the certificate and Pi clock when using `wss://`.

## Run the automated client tests

From the repository root, use a Python environment with `apps/pi/requirements.txt` installed and run:

```bash
python -m unittest discover -s apps/pi/tests -v
```

The tests use a local WebSocket server and simulated Linux interface data. The [Web-to-Pi protocol](web-to-pi-protocol.md) specifies the expected frames and timing.
