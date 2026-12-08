import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { setAccessToken } from "../api";
import { FakeSocket } from "../test/FakeSocket";
import { PiMonitor } from "./PiMonitor";

const offline = {
  device_id: "deltax-01",
  online: false,
  connection_type: "unknown",
  latency_ms: null,
  last_seen: null,
  error: null,
};

const online = {
  ...offline,
  online: true,
  connection_type: "wifi",
  last_seen: "2026-11-29T09:30:00Z",
};

beforeEach(() => {
  setAccessToken("test-browser-token");
  FakeSocket.instances = [];
  vi.stubGlobal("WebSocket", FakeSocket);
});

afterEach(() => {
  setAccessToken(null);
  vi.unstubAllGlobals();
});

it("authenticates the browser stream and disconnects monitoring without a device request", async () => {
  const user = userEvent.setup();
  const fetch = vi.fn();
  vi.stubGlobal("fetch", fetch);
  render(<PiMonitor />);
  expect(screen.getByText("Disconnected")).toBeInTheDocument();
  expect(screen.getByText("Unavailable")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Disconnect" })).toBeDisabled();
  await user.click(screen.getByRole("button", { name: "Connect" }));
  const socket = FakeSocket.instances[0];
  expect(new URL(socket.url).pathname).toBe("/api/v1/ws/pi-status");
  expect(new URL(socket.url).search).toBe("");
  act(() => socket.open());
  expect(socket.sent).toEqual(["test-browser-token"]);
  expect(screen.getByText("Connecting")).toBeInTheDocument();
  act(() => socket.message(offline));
  expect(screen.getByText("Connected")).toBeInTheDocument();
  expect(screen.getByText("Offline")).toBeInTheDocument();
  expect(screen.getByText("Unknown")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Ping Pi" })).toBeDisabled();

  act(() => socket.message(online));
  expect(screen.getByText("Online")).toBeInTheDocument();
  expect(screen.getByText("Wi-Fi")).toBeInTheDocument();
  expect(document.querySelector("time")).toHaveAttribute("datetime", online.last_seen);
  act(() => socket.message({ ...online, connection_type: "lan" }));
  expect(screen.getByText("LAN")).toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Disconnect" }));
  expect(socket.closed).toBe(true);
  expect(screen.getByText("Disconnected")).toBeInTheDocument();
  expect(screen.getByText("Unavailable")).toBeInTheDocument();
  expect(fetch).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Connect" }));
  act(() => FakeSocket.instances[1].message(online));
  expect(screen.getByText("Online")).toBeInTheDocument();
});

it("requests an authenticated ping, displays the streamed RTT, and reports ping or device errors", async () => {
  const user = userEvent.setup();
  const fetch = vi.fn()
    .mockResolvedValueOnce(new Response(JSON.stringify({ latency_ms: 42 })))
    .mockResolvedValueOnce(new Response(JSON.stringify({ detail: "The Pi did not answer the ping in time." }), { status: 504 }));
  vi.stubGlobal("fetch", fetch);
  render(<PiMonitor />);
  await user.click(screen.getByRole("button", { name: "Connect" }));
  const socket = FakeSocket.instances[0];
  act(() => socket.message(online));
  await user.click(screen.getByRole("button", { name: "Ping Pi" }));
  expect(fetch).toHaveBeenCalledWith("/api/v1/pi/ping", expect.objectContaining({
    method: "POST",
    headers: { Authorization: "Bearer test-browser-token" },
  }));
  act(() => socket.message({ ...online, latency_ms: 42 }));
  expect(screen.getByText("42 ms")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("button", { name: "Ping Pi" })).toBeEnabled());
  await user.click(screen.getByRole("button", { name: "Ping Pi" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The Pi did not answer the ping in time.");

  act(() => socket.message({ ...online, online: false, error: "Pi heartbeat timed out" }));
  expect(screen.getByText("Connected")).toBeInTheDocument();
  expect(screen.getByText("Offline")).toBeInTheDocument();
  expect(screen.getByText("Pi heartbeat timed out")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Ping Pi" })).toBeDisabled();
});

it("displays authentication failures and a lost backend connection", async () => {
  const user = userEvent.setup();
  setAccessToken(null);
  render(<PiMonitor />);
  await user.click(screen.getByRole("button", { name: "Connect" }));
  expect(screen.getByRole("alert")).toHaveTextContent("Sign in to monitor");
  expect(FakeSocket.instances).toHaveLength(0);

  setAccessToken("test-browser-token");
  await user.click(screen.getByRole("button", { name: "Connect" }));
  act(() => FakeSocket.instances[0].close(4401));
  expect(screen.getByRole("alert")).toHaveTextContent("The backend rejected your session.");

  await user.click(screen.getByRole("button", { name: "Connect" }));
  act(() => FakeSocket.instances[1].message(online));
  act(() => FakeSocket.instances[1].close());
  expect(screen.getByRole("alert")).toHaveTextContent("disconnected from the backend");
  expect(screen.getByText("Unavailable")).toBeInTheDocument();
});
