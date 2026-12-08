# Delta Lab — Phase 1

A complete mock-only foundation for the Delta Robot Web MVP: edit versioned JSON, validate it, run an ordered program, stop or reset, and watch live state.

## Setup

Use Python 3.10+ and Node.js 22.12+ (tested with Python 3.10.11 and Node 24.4.0). Run from the repository root:

```powershell
python -m venv .venv
.venv/Scripts/python -m pip install -r apps/api/requirements-lock.txt
npm ci
```

The Python lock file includes runtime and development tools. `requirements.txt` and `requirements-dev.txt` declare direct dependency ranges; the lock records the verified Windows environment. On Linux/macOS use `.venv/bin/python`; install from `requirements-dev.txt` if platform-specific lock entries are unavailable.

Start the API in one terminal:

```powershell
.venv/Scripts/python -m uvicorn app.main:app --app-dir apps/api --host 127.0.0.1 --port 8001
```

Start the web app in another:

```powershell
npm run dev
```

Open [the web app](http://127.0.0.1:5173). The Vite proxy sends `/api` HTTP and WebSocket traffic to the API on port 8001. `API_PROXY_TARGET` can override the development proxy target. The browser always uses its own origin, including `wss` when served over HTTPS. Run the API with **one worker**, without multiple replicas; the single robot lock and state are in memory.

## Raspberry Pi monitoring

Set `DELTA_PI_DEVICE_TOKEN` in the backend environment and use the same token on the Pi. `DELTA_PI_DEVICE_ID` defaults to `deltax-01`. Sign in to DeltaX, choose **Real robot**, and click **Connect** to monitor that device. Follow the [Raspberry Pi client setup guide](docs/raspberry-pi-client.md) to install, run, and verify the client. See the [Web-to-Pi protocol](docs/web-to-pi-protocol.md) for message formats and timing. Pi monitoring also uses in-memory state on the single API worker.

## Simulator

The editor starts with [the pick-and-place example](protocol/examples/pick-and-place.json). Click **Validate**, then **Run**. The 9-command program grips at X=100, transfers to X=-100, releases, and returns home. Two one-second waits make live updates visible. **Stop** cancels an active wait/run and preserves the last pose, speed and grip. **Reset** also cancels an active run, then restores the mock defaults without changing the editor text.

## Projects and versions

**Projects** lists saved programs with search, open, rename and confirmed deletion. **New project** creates a blank saved program. **Save** updates the working copy; **Save Version** saves a named source snapshot. Versions can be renamed, restored into the editor or deleted. Restoring a version does not overwrite the working copy until you save. Deleting an active project keeps its editor contents as an unsaved draft.

Local projects live in this browser. Existing `deltax:draft` and `deltax:revisions` data is migrated on the first write; the old keys remain as a recovery copy. Browser data does not sync to a signed-in account automatically.

For cloud storage, apply all migrations, including [`20261101101026_project_management.sql`](supabase/migrations/20261101101026_project_management.sql), before deploying this web version. It adds version names, allows unfinished source without compiled program IR, and saves version numbers atomically under the existing ownership policies. Execution continues through the API's Python validation. The SQL regression check in [`supabase/tests/project_management.sql`](supabase/tests/project_management.sql) runs inside a transaction and rolls back its fixtures.

The UI direction and verification notes are in [the project management review](docs/project-management-review.md).

## Verification

```powershell
.venv/Scripts/python -m pytest apps/api/tests/domain/test_commands.py -v
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -m ruff check apps/api
.venv/Scripts/python -m ruff format --check apps/api
.venv/Scripts/python -m mypy
npm test
npm run typecheck
npm run lint
npm run build
npx playwright install chromium
npm run test:e2e
```

Playwright builds the production web app and starts its own API/preview servers on ports 8001/5174; leave these ports free. Tests execute serially against one mock robot and reset it before each test. Screenshots are saved under `apps/web/test-results`. The runner cleans up the servers when finished.

## Structure

- `apps/api/app/domain`: strict Pydantic commands, program and state.
- `apps/api/app/adapters`: `RobotAdapter` interface and mock implementation.
- `apps/api/app/services`: serialized run executor, cancellation and state subscribers.
- `apps/api/app/main.py`: FastAPI routes, lifespan and WebSocket state stream.
- `apps/web`: React/TypeScript/Vite interface, Vitest and Chromium acceptance tests.
- `protocol`: generated JSON schemas, protocol reference and sample JSON.
- `docs`: coordinates, API usage, architecture/limitations and acceptance evidence.

## Protocol changes

Pydantic models are the schema source. Regenerate both schemas and TypeScript after changing a model:

```powershell
.venv/Scripts/python apps/api/export_schemas.py
npm run generate:types
```

Commit generated files with their model changes. Backend tests detect stale schemas. `npm run typecheck` checks their frontend consumers. JSON Schema cannot express unique command IDs or distinguish JSON's `1.0` spelling from `1`; the API applies these additional checks.

See [coordinates](docs/coordinate-system.md), [API examples](docs/api.md), [protocol](protocol/README.md), [architecture and limitations](docs/phase-1.md), and [acceptance results](docs/acceptance-test.md).

RoboDK simulation is available with the supplied station. See
[RoboDK setup](docs/phase-2-setup.md) for configuration and the station's
three-axis limitations. The browser twin provides orbitable schematic 3D
geometry driven by RoboDK joint and XYZ telemetry; the exact station CAD
model remains in RoboDK Desktop. Physical robot control remains unavailable.
