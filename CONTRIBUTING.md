# Contributing to Cleared

Thank you for helping to improve Cleared. Please keep each change focused, and use synthetic data in code, tests, screenshots and issues.

For security problems, follow [SECURITY.md](SECURITY.md) instead of posting details publicly.

## Set up

You need Git and either Python 3.11 or later, or Docker with Compose.

```sh
git clone https://github.com/apoorvsingh8/cleared.git
cd cleared
```

### Run locally

By default, Cleared watches `~/Downloads/upgrades`. For development, use separate paths so that you do not touch real data:

```sh
DEV_DIR="$(mktemp -d)"
mkdir "$DEV_DIR/imports"
export CLEARED_DB_PATH="$DEV_DIR/cleared.db"
export CLEARED_SETTINGS_PATH="$DEV_DIR/settings.toml"
export CLEARED_WATCH_DIR="$DEV_DIR/imports"
./run.sh
```

Open <http://localhost:8000>. Stop the app with `Ctrl+C`.

To start the server directly from an environment with the dependencies installed:

```sh
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### Run with Docker

```sh
docker compose up --build
```

Compose uses `./imports` for incoming files and a volume at `/app/data` for the database and settings. Use a separate clone and Compose project if you also keep real data in Docker.

## Test your change

Run these commands from the repository root, in the Python environment that contains the project's dependencies. Use the development paths above.

### Unit tests

```sh
python -m pip install -r requirements.txt pytest playwright
python -m unittest discover -s tests
```

### Browser smoke test

The smoke test uses Playwright with Chromium. With Playwright installed, download the browser once, then run the script:

```sh
python -m playwright install chromium
python scripts/smoke.py
```

### Live provider QA (optional)

> **Warning:** These tests call real providers and use real quota. They may incur charges.

Live QA is opt-in and is not needed for most changes. Run it only:

- in an isolated, disposable clone
- with test data only
- with your own API keys
- with database, settings and watch paths that are separate from your real data

With `pytest` installed and those conditions met:

```sh
CLEARED_LIVE_QA=1 pytest tests/qa
```

Do not set `CLEARED_LIVE_QA` in your shell profile or a shared configuration. Afterwards, check the clone for keys and personal data before sharing any output, then delete it.

## Storage changes

Changes to imports or storage must keep these guarantees:

- History is never deleted to meet a storage limit.
- Imports stop at 95% of the database budget.
- The archive check uses uncompressed bytes.
- A compressed archive is kept only when it is smaller than the original.

Add tests for affected behaviour, and update [docs/storage.md](docs/storage.md) if limits, paths or recovery steps change.

## Open a pull request

Before you submit:

- [ ] Keep the change to one topic and explain why it is needed.
- [ ] Add or update tests for changed behaviour.
- [ ] Update the documentation if users will notice the change.
- [ ] List the exact test commands you ran and their results.
- [ ] State which checks you did not run, and why.
- [ ] Check the diff for keys, databases, logs, real CSV files and personal data.

Do not say that tests pass unless you ran them on the submitted code. Include screenshots for visible interface changes, using synthetic data only.

## Report a bug

Open an issue with:

- what you expected and what happened
- the smallest set of steps that reproduces it
- your operating system, Python version and install method
- relevant log lines, with keys and personal data removed
