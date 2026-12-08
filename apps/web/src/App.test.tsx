import {
  act,
  fireEvent,
  render,
  screen,
  within,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import App from "./App";
import { setAccessToken } from "./api";
import { FakeSocket } from "./test/FakeSocket";
import { initialState } from "./test/state";

vi.mock("./workspace/DeltaRobotScene", () => ({ default: () => <canvas aria-label="Interactive 3D delta robot" /> }));

beforeEach(() => {
  localStorage.clear();
  FakeSocket.instances = [];
  vi.stubGlobal("WebSocket", FakeSocket);
});
afterEach(() => {
  setAccessToken(null);
  vi.unstubAllGlobals();
});

function connect() {
  act(() => {
    FakeSocket.instances[0].open();
    FakeSocket.instances[0].message(initialState);
  });
}

it("displays all three panels and disables run until telemetry arrives", () => {
  render(<App />);
  for (const name of ["Programming", "Digital Twin / Status", "Controls"]) {
    expect(screen.getByRole("heading", { name })).toBeInTheDocument();
  }
  expect(screen.getByRole("button", { name: "Run" })).toBeDisabled();
  connect();
  expect(screen.getByRole("button", { name: "Run" })).toBeEnabled();
  expect(screen.getByTestId("pose-z")).toHaveTextContent("-350");
  expect(screen.getByTestId("mode")).toHaveTextContent("Mock");
});

it("keeps labelled navigation and explicit simulator safety state available", () => {
  render(<App />);
  expect(
    screen.getByRole("navigation", { name: "Primary navigation" }),
  ).toBeInTheDocument();
  expect(
    screen
      .getByRole("navigation", { name: "Primary navigation" })
      .querySelector("button.is-active"),
  ).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("button", { name: "LOCKED" })).toBeInTheDocument();
  expect(screen.getByText("Connecting")).toBeInTheDocument();
});

it("keeps simulation safety and the Digital Twin independent of Pi monitoring", async () => {
  const request = vi.fn();
  vi.stubGlobal("fetch", request);
  setAccessToken("test-browser-token");
  render(<App />);
  connect();
  await userEvent.click(screen.getByRole("button", { name: "Real robot" }));
  const monitor = screen.getByRole("region", { name: "Raspberry Pi monitor" });
  expect(monitor).toHaveTextContent("Physical motion controls are unavailable.");
  expect(screen.queryByLabelText("Manual controls")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Run" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Reset" })).toBeDisabled();
  expect(screen.getByLabelText("Digital Twin Viewer")).toBeInTheDocument();
  expect(FakeSocket.instances).toHaveLength(1);
  await userEvent.click(within(monitor).getByRole("button", { name: "Connect" }));
  expect(FakeSocket.instances).toHaveLength(2);
  expect(request).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Simulator" }));
  expect(FakeSocket.instances[1].closed).toBe(true);
  expect(FakeSocket.instances[0].closed).toBe(false);
  expect(screen.getByRole("button", { name: "Run" })).toBeEnabled();
  expect(screen.getByLabelText("Manual controls")).toBeInTheDocument();
});

it("shows the simulation without connection or viewer selectors", () => {
  render(<App />);
  expect(screen.queryByLabelText("Robot connection")).not.toBeInTheDocument();
  expect(screen.queryByRole("group", { name: "Viewer mode" })).not.toBeInTheDocument();
  expect(screen.getByLabelText("Digital Twin Viewer")).toBeInTheDocument();
});

it("exposes named navigation and profile disclosure state", async () => {
  render(<App />);
  const navigation = screen.getByRole("navigation", {
    name: "Primary navigation",
  });
  expect(
    within(navigation).getByRole("button", { name: "Code Editor" }),
  ).toHaveAttribute("aria-current", "page");
  const profile = screen.getByRole("button", { name: "Profile menu" });
  expect(profile).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(profile);
  expect(profile).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("dialog", { name: "Profile" })).toBeVisible();
});

it("confirms unlocking in a dialog before enabling jogging", async () => {
  const request = vi.fn().mockResolvedValue(new Response(JSON.stringify({ ...initialState, locked: false })));
  vi.stubGlobal("fetch", request);
  render(<App />);
  act(() => { FakeSocket.instances[0].open(); FakeSocket.instances[0].message({ ...initialState, locked: true }); });
  expect(screen.getByRole("button", { name: "X+" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "LOCKED" }));
  expect(screen.getByRole("dialog", { name: "Unlock simulation control?" })).toBeInTheDocument();
  expect(request).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Unlock control" }));
  expect(request).toHaveBeenCalledWith("/api/v1/safety/unlock", expect.objectContaining({ body: '{"acknowledgement":true}' }));
  act(() => FakeSocket.instances[0].message(initialState));
  await userEvent.click(screen.getByRole("button", { name: "X+" }));
  expect(request).toHaveBeenCalledWith("/api/v1/jog", expect.objectContaining({ body: '{"x_mm":1}' }));
  await userEvent.click(screen.getByRole("button", { name: /Theta/ }));
  await userEvent.click(screen.getByRole("button", { name: "J1+" }));
  expect(request).toHaveBeenCalledWith("/api/v1/jog", expect.objectContaining({ body: '{"j1_deg":1}' }));
});

it("shows jog failures in the unified workspace", async () => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new Error("Jog failed")));
  render(<App />);
  connect();
  await userEvent.click(screen.getByRole("button", { name: "X+" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Jog failed");
});

it("sends Python source to server validation without evaluating it", async () => {
  const request = vi.fn().mockResolvedValue(new Response(JSON.stringify({detail: "line 1: invalid syntax"}), {status: 422}));
  vi.stubGlobal("fetch", request);
  render(<App />); connect();
  fireEvent.change(screen.getByLabelText("Python program"), { target: { value: "import os" } });
  await userEvent.click(screen.getByRole("button", { name: "Validate" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("invalid syntax");
  expect(request.mock.calls[0][0]).toBe("/api/v1/programs/python/validate");
  expect(JSON.parse(request.mock.calls[0][1].body).source).toBe("import os");
});

it("sends the edited program, displays validation errors, and clears stale success on edit", async () => {
  const request = vi
    .fn()
    .mockResolvedValueOnce(
      new Response(JSON.stringify({ valid: true, command_count: 9 })),
    )
    .mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          detail: [{ loc: ["body", "version"], msg: "Input should be 1" }],
        }),
        { status: 422 },
      ),
    );
  vi.stubGlobal("fetch", request);
  render(<App />);
  connect();
  await userEvent.click(screen.getByRole("button", { name: "Validate" }));
  expect(
    await screen.findByText("Valid program · 9 commands"),
  ).toBeInTheDocument();
  const editor = screen.getByLabelText("Python program");
  fireEvent.change(editor, { target: { value: "wait(-1)" } });
  expect(
    screen.queryByText("Valid program · 9 commands"),
  ).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "body.version: Input should be 1",
  );
  expect(request.mock.calls[1][0]).toBe("/api/v1/programs/python/runs");
  expect(JSON.parse(request.mock.calls[1][1].body).source).toBe("wait(-1)");
});

it("runs, consumes live command state, stops and resets the mock through the API", async () => {
  const request = vi
    .fn()
    .mockImplementation(
      async () => new Response(JSON.stringify({ run_id: "run-1" })),
    );
  vi.stubGlobal("fetch", request);
  render(<App />);
  connect();
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  await waitFor(() => expect(request).toHaveBeenCalledTimes(1));
  act(() =>
    FakeSocket.instances[0].message({
      ...initialState,
      status: "running",
      run_id: "run-1",
      active_command_id: "c5",
      active_command_type: "wait",
      total_commands: 9,
      x_mm: 100,
    }),
  );
  expect(screen.getByTestId("active-command")).toHaveTextContent("c5 · wait");
  expect(screen.getByRole("button", { name: "Run" })).toBeDisabled();
  await userEvent.click(screen.getByRole("button", { name: "Stop" }));
  expect(request.mock.calls[1][0]).toBe("/api/v1/runs/run-1/stop");
  act(() =>
    FakeSocket.instances[0].message({
      ...initialState,
      status: "stopped",
      run_id: "run-1",
    }),
  );
  await userEvent.click(screen.getByRole("button", { name: "Reset" }));
  expect(request.mock.calls[2][0]).toBe("/api/v1/reset");
});

it("labels retained state as stale on disconnect and shows request failures", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockRejectedValue(new TypeError("Failed to fetch")),
  );
  render(<App />);
  connect();
  await userEvent.click(screen.getByRole("button", { name: "Run" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Failed to fetch");
  act(() => FakeSocket.instances[0].close());
  expect(screen.getByText(/Disconnected.*retrying/)).toBeInTheDocument();
  expect(screen.getByText(/Last received state.*stale/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Run" })).toBeDisabled();
});

it.each(["Stop", "Reset"] as const)(
  "allows %s while an accepted Run HTTP response is delayed",
  async (action) => {
    let resolveRun!: (response: Response) => void;
    const delayed = new Promise<Response>((resolve) => {
      resolveRun = resolve;
    });
    const request = vi
      .fn()
      .mockImplementation((path: string) =>
        path === "/api/v1/programs/python/runs"
          ? delayed
          : Promise.resolve(new Response(JSON.stringify(initialState))),
      );
    vi.stubGlobal("fetch", request);
    render(<App />);
    connect();
    await userEvent.click(screen.getByRole("button", { name: "Run" }));
    act(() =>
      FakeSocket.instances[0].message({
        ...initialState,
        status: "running",
        run_id: "slow",
        active_command_id: "waiting",
        active_command_type: "wait",
      }),
    );
    expect(screen.getByRole("button", { name: action })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: action }));
    expect(request.mock.calls[1][0]).toBe(
      action === "Stop" ? "/api/v1/runs/slow/stop" : "/api/v1/reset",
    );
    const feedback =
      action === "Stop"
        ? "Stop request finished. See live run status."
        : "Mock reset. Your program is unchanged.";
    expect(await screen.findByText(feedback)).toBeInTheDocument();
    await act(async () =>
      resolveRun(new Response(JSON.stringify({ run_id: "slow" }))),
    );
    expect(screen.getByText(feedback)).toBeInTheDocument();
    expect(
      screen.queryByText("Run accepted. Follow live progress below."),
    ).not.toBeInTheDocument();
  },
);

it("preserves local drafts and revisions when the backend is unavailable", async () => {
  localStorage.clear();
  const request = vi.fn().mockRejectedValue(new Error("Offline"));
  vi.stubGlobal("fetch", request);
  render(<App />);
  fireEvent.change(screen.getByLabelText("Python program"), { target: { value: "# unfinished draft\nhome(" } });
  await userEvent.click(screen.getByRole("button", { name: "Save Version" }));
  await userEvent.type(screen.getByLabelText("Version name"), "First pass");
  await userEvent.click(screen.getByRole("button", { name: "Save version" }));
  expect(await screen.findByText("Version saved.")).toBeVisible();
  expect(localStorage.getItem("deltax:draft")).toContain("home(");
  expect(JSON.parse(localStorage.getItem("deltax:projects")!).revisions[0].dsl_source).toContain("home(");
  expect(request).not.toHaveBeenCalled();
  localStorage.clear();
});

it("creates, renames and deletes projects and named versions without losing the editor", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<App />);
  await userEvent.click(screen.getByRole("button", { name: "Save"  }));
  await screen.findByText("Project saved.");
  await userEvent.click(screen.getByRole("button", { name: "Projects" }));
  await screen.findByRole("button", { name: "Open project" });
  await userEvent.click(screen.getByRole("button", { name: "New project" }));
  await userEvent.type(screen.getByLabelText("Project name"), "Packing cell");
  await userEvent.click(screen.getByRole("button", { name: "Create project" }));
  fireEvent.change(screen.getByLabelText("Python program"), { target: { value: "wait(2)" } });
  await userEvent.click(screen.getByRole("button", { name: "Save Version" }));
  await userEvent.type(screen.getByLabelText("Version name"), "Tuned speed");
  await userEvent.click(screen.getByRole("button", { name: "Save version" }));
  await screen.findByText("Version saved.");
  await userEvent.click(screen.getByRole("button", { name: "Projects" }));
  expect(await screen.findByText("Tuned speed")).toBeVisible();
  await userEvent.type(screen.getByLabelText("Find a project"), "missing");
  expect(screen.getByText(/No projects match/)).toBeVisible();
  await userEvent.clear(screen.getByLabelText("Find a project"));
  await userEvent.click(screen.getByRole("button", { name: "Rename version 1" }));
  await userEvent.clear(screen.getByLabelText("Version name"));
  await userEvent.type(screen.getByLabelText("Version name"), "Ready to run");
  await userEvent.click(screen.getByRole("button", { name: "Save name" }));
  expect(await screen.findByText("Ready to run")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Delete version 1" }));
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.getByText("Ready to run")).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Delete version 1" }));
  await userEvent.click(screen.getByRole("button", { name: "Delete permanently" }));
  expect(await screen.findByText(/No versions yet/)).toBeVisible();
  await userEvent.click(screen.getByRole("button", { name: "Rename project"  }));
  await userEvent.clear(screen.getByLabelText("Project name"));
  await userEvent.type(screen.getByLabelText("Project name"), "Packing line");
  await userEvent.click(screen.getByRole("button", { name: "Save name" }));
  await screen.findByRole("heading", { name: "Packing line" });
  await userEvent.click(screen.getByRole("button", { name: "Delete project" }));
  await userEvent.click(screen.getByRole("button", { name: "Delete permanently" }));
  await waitFor(() => expect(screen.queryByRole("heading", { name: "Packing line" })).not.toBeInTheDocument());
  await userEvent.click(screen.getByRole("button", { name: "Code Editor" }));
  expect(screen.getByLabelText("Python program")).toHaveValue("wait(2)");
  expect(screen.getByText("Unsaved changes")).toBeVisible();
  const data = JSON.parse(localStorage.getItem("deltax:projects")!);
  expect(data.projects.map((project: {name: string}) => project.name)).toEqual(["Pick & Place"]);
  expect(data.revisions).toEqual([]);
  vi.restoreAllMocks();
});

it("saves a local profile and dismisses the popup outside its bounds", async () => {
  render(<App />);
  await userEvent.click(screen.getByRole("button", { name: "Profile menu" }));
  await userEvent.clear(screen.getByLabelText("Display name"));
  await userEvent.type(screen.getByLabelText("Display name"), "Lab operator");
  await userEvent.click(screen.getByRole("button", { name: "Save profile" }));
  expect(localStorage.getItem("deltax:profile-name")).toBe("Lab operator");
  expect(screen.queryByRole("dialog", { name: "Profile" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Profile menu" }));
  await userEvent.click(screen.getByRole("heading", { name: "Robot workspace" }));
  expect(screen.queryByRole("dialog", { name: "Profile" })).not.toBeInTheDocument();
});

it("toggles the Digital Twin and persists the chosen visibility", async () => {
  render(<App />);
  await userEvent.click(screen.getAllByRole("button", { name: "Hide Digital Twin" })[0]);
  expect(screen.queryByLabelText("Digital Twin Viewer")).not.toBeInTheDocument();
  expect(localStorage.getItem("deltax:show-twin")).toBe("false");
  await userEvent.click(screen.getByRole("button", { name: "Show Digital Twin" }));
  expect(screen.getByLabelText("Digital Twin Viewer")).toBeInTheDocument();
});

