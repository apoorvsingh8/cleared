# Cleared technical guide for contributors

This guide helps you find the right module, follow a request through the app, test a change offline and extend Cleared safely. For a product overview, see the [README](../README.md). For the contribution process, see [CONTRIBUTING.md](../CONTRIBUTING.md).

Cleared is a single-user FastAPI app that stores its data in SQLite. Keep it bound to `127.0.0.1` during development.

## Start with isolated data

By default, Cleared watches `~/Downloads/upgrades`. Set separate paths before you start the app so that development never touches real data. Run these commands from the repository root:

```sh
DEV_DIR="$(mktemp -d)"
mkdir "$DEV_DIR/imports"
export CLEARED_DB_PATH="$DEV_DIR/cleared.db"
export CLEARED_SETTINGS_PATH="$DEV_DIR/settings.toml"
export CLEARED_WATCH_DIR="$DEV_DIR/imports"
./run.sh
```

Open <http://localhost:8000>. Press `Ctrl+C` to stop the app.

These exports apply only to the current terminal. Set them again if you start the app from another one.

## Source map

Backend modules belong to the `app` package. Use this table to choose a starting point, then confirm a module's role by reading its imports and callers.

| Area | Start with |
| --- | --- |
| App creation, startup and shutdown | `main.py` |
| Settings and paths | `config.py` |
| Database setup and connections | `db.py` |
| Storage limits, compression and cache pruning | `storage.py` |
| Read queries | `queries.py`, `queries_v2.py` |
| Derived read state | `derived.py` |
| File ingestion | `ingest`, `parse_confirmation.py` |
| External providers | `integrations`, `api_awards.py`, `api_serp.py` |
| Saved items | `saved_objects.py`, `api_saved.py` |
| Routing features | `routemaxx.py`, `api_routemaxx.py`, `multicity.py` |
| Wallet | `wallet.py`, `api_wallet.py` |
| Reference data and lookup | `refdata.py`, `airport_lookup.py` |
| Page shell and shared browser code | `index.html`, `app.js` |
| Feature-specific browser code | `search.js`, `discover.js`, `detail.js`, `trips.js`, `watching.js`, `routemaxx.js` |
| Styles | `tokens.css`, `layout.css`, `components.css` |

## Startup and request lifecycle

### Startup

The `lifespan` function in `main.py` runs before the app accepts requests:

1. It loads settings, resolves the database path and initializes the database.
2. It removes expired provider cache rows and loads bundled reference data.
3. It calls `derived.ensure_fresh` so that derived state matches the newest snapshot.
4. It migrates older snapshot trip options to live saved objects.
5. It starts the file watcher, then configures the providers and starts the schedulers.

On shutdown, it stops the schedulers, provider clients and watcher, then closes the database pools.

An exception in any startup step can stop the app from serving. Keep new startup work local, repeatable and safe to run on an existing database.

### Request

For a database-backed read such as `GET /api/observations`:

1. FastAPI matches the path and validates the declared parameters.
2. The route handler obtains a pooled connection. In `main.py`, `get_conn()` provides one for `DB_PATH`.
3. The handler reads the data it needs.
4. FastAPI serializes the result as the HTTP response.

When you trace a bug, find the path in the browser's network panel, search for it in `app`, and follow the handler's calls.

## Make a safe localhost request

With the isolated app running, use a second terminal:

```sh
curl --fail --silent --show-error \
  http://127.0.0.1:8000/api/observations
```

This reads observations from the local database. A new development database may have none to return.

To list the registered routes and their parameters, request the schema that FastAPI generates:

```sh
curl --fail --silent --show-error \
  http://127.0.0.1:8000/openapi.json
```

Check a handler before calling any other endpoint. Some modules work with external providers, so do not assume that every route is purely local.

## Test offline

Use synthetic data and leave provider credentials out of your shell and development settings. Run the checks from the repository root, in an environment with the project's dependencies installed.

1. Run the unit tests:

   ```sh
   python -m pip install -r requirements.txt pytest playwright
   python -m unittest discover -s tests -v
   ```

2. Read the opening section of `scripts/smoke.py` for its prerequisites, then run it:

   ```sh
   python -m playwright install chromium
   python scripts/smoke.py
   ```

3. Do the same for the storage check:

   ```sh
   python scripts/storage_check.py
   ```

| Change | Minimum check |
| --- | --- |
| Parsing, calculation or query logic | A focused unit test, then the full unit suite |
| Route, startup or browser code | Unit tests and `scripts/smoke.py` |
| Schema, caching, compression or limits | All three checks |

For provider code, replace the network call with a mock and test both a successful response and a failure. For browser changes, also try the affected view by hand.

## Extension patterns

### Add or change an endpoint

1. Choose the API module that already owns the feature.
2. Copy the connection and error-handling pattern of a neighboring route.
3. Bind SQL values with `?` placeholders. Never insert user input into SQL text.
4. Keep `GET` handlers free of user-visible writes.
5. Test valid input, invalid input and an empty database.

### Change stored data

Decide whether the data is original or can be rebuilt:

- **Original data:** Preserve existing observations, trips and search history. Test your change against a database created before it.
- **Derived data:** Make sure it can be rebuilt after an interrupted import. Review `derived.ensure_fresh`.
- **Provider cache:** Give rows an expiry. `storage.prune` covers only `seatsaero_api_cache` and `serpapi_cache`, so a new cache table needs its own pruning decision.

Use `storage.pack` and `storage.unpack` together. `pack` returns JSON text for small values and may return compressed bytes for larger ones, so calling `json.loads` directly on a stored value can fail.

### Change storage limits

Environment variables override the `storage` section in settings. Values are whole MiB.

| Variable | Default | Minimum |
| --- | ---: | ---: |
| `CLEARED_DATABASE_MIB` | 4096 | 64 |
| `CLEARED_ARCHIVE_MIB` | 1024 | 1 |
| `CLEARED_RESERVE_MIB` | 1024 | 1 |

Lowering the database limit does not shrink an existing file.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| `curl` cannot connect | Confirm that the app is running on port 8000, then look for a startup exception in its terminal. |
| Port 8000 is in use | Stop the other process, or run `python -m uvicorn app.main:app --host 127.0.0.1 --port 8001` and adjust your URLs. |
| `ModuleNotFoundError` | Run from the repository root and check that the active Python environment has the dependencies. |
| Real data appears | Stop the app, check all three path variables, and restart from the same terminal. |
| An imported file does not appear | Check the watched path in the startup log. Allow for the default 3-second debounce and 90-second batch window. |
| `Invalid storage setting` | Compare the named setting with the minimums above. |
| Unit discovery finds no tests | Check your working directory and the path passed to `-s`. |

If a failure persists, reproduce it with a new `DEV_DIR`. If it disappears, investigate the old database or settings. If it remains, reduce it to a unit test with synthetic data.
