# Cleared

Cleared is a self-hosted, single-user web app for researching United upgrade inventory and flights bookable with points, miles, or cash. It runs on your machine and stores its data in a local SQLite database.

![Today view in Cleared](docs/today.png)

Cleared is a research tool only. It does not book flights, request upgrades, transfer points, or make any other transaction. Confirm price, availability, and program rules with the airline or loyalty program before acting.

## Flying United

[Open the United guides](docs/united/README.md) to look up a fare code, compare cabins or track Premier status.

- **Check upgrade space.** Import United inventory, compare PZ, PN and RN across snapshots, and distinguish an observed zero from a missing observation. [Import and history guide](docs/inventory-guide.md)
- **Decode a fare.** Read cash, award and upgrade classes side by side. [Fare dictionary](docs/united/dictionary.md) · [Full Expert mode guide](static/guide.md) · [Glossary](static/guide.md#glossary)
- **Compare ways into Polaris.** Work through PlusPoints, miles, cash and mixed-cabin connections. [Upgrade walkthroughs](docs/united/how-to.md)
- **Plan requalification.** Compare the PQP and PQF paths and track expiring PlusPoints in Wallet. [Premier status and balances](docs/united/status.md)

![United fare classes in Expert mode](docs/united/expert.png)

## Documentation

New here? Begin with the getting started guide, then pick the task you need.

| Task | Guide |
| --- | --- |
| Install the app and get it running | [Getting started](docs/getting-started.md) |
| Connect or disable optional providers | [Settings and privacy](docs/settings.md) |
| Find and compare flight options | [Searching for flights](docs/flight-search.md) |
| Explore routes with RouteMaxx | [RouteMaxx guide](docs/routemaxx-guide.md) |
| Follow the travel workflow from start to finish | [Planning a trip](docs/travel-workflow.md) |
| Keep your inventory organized and up to date | [Managing your inventory](docs/inventory-guide.md) |
| Learn how and where data is stored | [Storage and your data](docs/storage.md) |
| Work on the code and run the tests | [Developer guide](docs/developer-guide.md) |

## Quick start

### Local

Requires Python 3.11–3.14.

```bash
git clone https://github.com/apoorvsingh8/cleared.git
cd cleared
./run.sh
```

The script creates `.venv`. Once the server is running, open <http://localhost:8000>.

### Docker

Prepare the [imports directory](#docker-storage-permissions) first.

```bash
docker compose up --build
```

Then open <http://localhost:8000>. Compose uses two storage locations:

| Location | Purpose |
| --- | --- |
| `./imports` (bind mount) | Upgrade CSV files to ingest |
| Named volume at `/app/data` | Database and app data, including settings |

Removing the named volume deletes the data and settings in it.

> Cleared is designed for one person on a trusted machine. Do not expose it to the public internet.

## Workflows

| Area | Use it to |
| --- | --- |
| **Today** | Start from the current overview |
| **Search** | Look up flights in Cash, Award, or Both mode |
| **Discover** | Explore options without starting from one exact flight |
| **Upgrades** | Research United upgrade inventory, including the raw inventory view |
| **RouteMaxx** | Compare mixed itineraries through alternative hubs, with stop limits and history |
| **Watching** | Track searches with nightly checks and in-app alerts |
| **Trips** | Keep track of your trips |
| **Wallet** | Record your points and miles for use in research |

![Wallet](docs/wallet.png)

### Limits to know

- **Results are snapshots.** Imported inventory and cached provider results can be out of date.
- **RouteMaxx can use significant quota.** Broader searches may need more provider calls. Cached results reduce repeat calls, while refreshing can spend more of your daily quota. Review the cost before refreshing.
- **Mixed itineraries may involve separate bookings.** Check connection times, baggage, and protection if a flight is disrupted.
- **Nightly alerts require a running app.** They appear in Cleared only, and checks do not run while it is stopped.
- **Bundled dates can become outdated.** Check any date in the configuration against the current program or airline source.

## Optional data providers

Both providers are optional. Without them, you can still import and research upgrade CSV files offline. Add keys in **Settings** or through environment variables.

| Provider | Used for | Environment variable |
| --- | --- | --- |
| Seats.aero Pro partner key | Award availability | `CLEARED_SEATSAERO_KEY` |
| SerpApi (Google Flights) | Cash fares | `CLEARED_SERPAPI_KEY` |

See [Settings and provider setup](docs/settings.md) for credential handling, quota checks and troubleshooting.

Use your own keys and follow each provider's current terms, including any limits on personal or noncommercial use. Never share keys, commit them, or include them in screenshots, logs, or issues.

## Import upgrade inventory

Cleared reads CSV files that you supply manually, and importing works offline. Files follow this naming pattern, with the fare class at the end:

```text
PNPZ Data PZ.csv
```

The supported classes are `IN`, `PN`, `PZ`, `RN`, `XN`, and `ZN`.

1. Place the files in the watch folder. The local default is `~/Downloads/upgrades`. With Docker, use `./imports`.
2. Wait for the import. Cleared processes a batch after a 90-second window, or sooner when all six classes are present.
3. To start immediately, select **Scan now**.
4. Review the results in **Upgrades**.

### Archiving

With archiving, source files move to `_ingested` after the database commit succeeds. They can optionally be compressed with gzip, and their modification times are retained.

The archive is not a backup. Keep separate copies of your source files and database.

## Configuration

Most options are available in **Settings**. For local installs, `config/settings.toml` is optional.

| Item | Default | Override |
| --- | --- | --- |
| Database | `data/cleared.db` | `CLEARED_DB_PATH` |
| Watch folder | `~/Downloads/upgrades` | `CLEARED_WATCH_DIR` |

```bash
CLEARED_DB_PATH="$HOME/cleared/cleared.db" \
CLEARED_WATCH_DIR="$HOME/upgrade-files" \
./run.sh
```

### Storage limits

Adjust storage limits in **Settings** or in the TOML file. Values are in MiB, and these are the defaults:

```toml
[storage]
database_mib = 4096
archive_mib = 1024
reserve_mib = 1024
```

- `database_mib` is the SQLite database budget.
- `archive_mib` is the budget for archived source files.
- `reserve_mib` is the free disk space to keep in reserve.

These are not strict caps on total disk use. SQLite write-ahead log (WAL) and temporary files can exceed them. Cleared does not evict history to make room, so monitor disk space and raise limits or manage files as needed. See [docs/storage.md](docs/storage.md) for details.

## Backups

For a local install, stop Cleared and copy the following to a separate location:

- `data/cleared.db`, or the file set by `CLEARED_DB_PATH`
- Any `cleared.db-wal` and `cleared.db-shm` files beside it
- `config/settings.toml`, if you use it
- Source CSV files you want to keep

For Docker, stop the container and back up the named volume and `./imports`. Backups may contain API keys and personal travel data, so store them securely.

## Project information

- [Storage guide](docs/storage.md)
- [Third-party notices](THIRD_PARTY.md)
- [Contributing](CONTRIBUTING.md)

Cleared is an independent project and is not affiliated with United Airlines, Seats.aero, SerpApi, or Google.

Licensed under the Apache License 2.0.

## Docker storage permissions

The container runs as uid/gid `10001`. No providers are enabled by default;
configure only the ones you want to use.

**Imports on Linux.** Use a dedicated `./imports` directory for the bind mount
at `/imports`, and make it writable by the container user before starting:

    sudo install -d -o 10001 -g 10001 -m 0755 imports

Copy files in with matching ownership:

    sudo install -o 10001 -g 10001 -m 0640 /path/to/export-file imports/

Do not mount your home directory or another shared folder there. Docker Desktop
on macOS normally handles bind-mount ownership, so `mkdir -p imports` is enough.

**Data volume.** A new, empty named volume mounted at `/app/data` inherits the
correct ownership from the image. If an existing volume is owned by root, stop
the container and repair it once, substituting your volume and image names:

    docker run --rm --user 0 -v VOLUME_NAME:/app/data IMAGE_NAME \
      chown -R 10001:10001 /app/data

## Privacy: pasted trip confirmations

Parsing a pasted confirmation is optional; you can enter segments manually
instead. If you choose **Parse** and accept the prompt:

- **What is sent:** all of the pasted text goes to Anthropic. Cleared does not
  redact it, so first remove anything you don't want to share, such as traveler
  names, ticket or loyalty numbers, contact and payment details. Cancelling the
  prompt sends nothing.
- **How it is sent:** through the Claude Code CLI if it is installed, using the
  CLI's stored login. The `anthropic` SDK and `ANTHROPIC_API_KEY` are used only
  when the CLI is absent. A CLI failure does not fall back to the API.
- **Cost:** requests may count against your Claude plan limits or incur charges,
  depending on the account. API key requests are billed to that key.
- **Local handling:** the CLI runs in an empty temporary directory with tools,
  MCP servers, slash commands, settings files and session persistence disabled.
  These options require a CLI version that supports them. Raw engine errors are
  not shown because they may contain pasted text.
- **Retention:** Anthropic's handling of the text is governed by the terms and
  privacy settings of the account used.

Check the parsed segments before saving; extracted values can be wrong.
