# Getting started with Cleared

Cleared is a self-hosted, single-user search tool that compares cash fares and award flights across airlines and loyalty programs. [RouteMaxx](routemaxx-guide.md) extends that search by building journeys through hubs you choose.

General search needs no United account or CSV file. United tools are optional. Cleared never books flights, requests upgrades, or transfers points. See the [README](../README.md) for an overview.

## Install and run

Local installs require Python 3.11–3.14. Docker users need Docker with Compose.

```bash
git clone https://github.com/apoorvsingh8/cleared.git
cd cleared
```

Run one of the options below from the `cleared` directory, then open <http://localhost:8000>. Press `Ctrl+C` to stop the server.

### macOS or Linux

```bash
./run.sh
```

### Windows PowerShell

This example uses Python 3.12:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### Docker

Create the import folder first:

```bash
mkdir -p imports
```

The container runs as uid 10001 and needs write access to `./imports`. On Linux, grant it:

```bash
sudo chown 10001 imports
```

Then start Cleared:

```bash
docker compose up --build
```

## Compare cash fares and award flights

1. Open **Settings** and connect the providers you need, using the [setup guide](settings.md). Live cash fares need SerpApi. Live awards need Seats.aero. A full comparison needs both.
2. Open **Search → Route** and choose **Both**, or choose **Cash** or **Award** if you connected one provider.
3. Enter `SFO`, `ZRH`, your date and cabin. Leave program restrictions off to compare across programs.
4. Run the search. Check the route, date and data age in **Results**.
5. Compare the cash price with the points plus fees, then confirm the offer with the airline or program.

See the [flight search guide](flight-search.md) for filters and search modes.

## Try RouteMaxx

1. Open **RouteMaxx**. Enter `SFO`, `ZRH` and your departure date.
2. Select one arrival hub, `FRA`, and clear the others. This keeps the first search small.
3. With both providers connected, allow cash and awards on both legs. If you connected one provider, select only its payment type. Keep business on the long-haul and economy on the connector.
4. Run the search and compare **Direct** with **Arrival hub** under **Journeys**.
5. Check each ticket, the total stops and the connection time before booking anything yourself.

The [RouteMaxx guide](routemaxx-guide.md) has a worked price example and explains the risks of separate tickets.

## Accounts and privacy

- Live searches use your provider credentials. The optional United CSV exercise below works offline without credentials.
- Cleared stores its data in a local SQLite database.
- Cleared is designed for one user. Keep it on your own machine and don't expose port 8000 to the internet.
- Treat databases, CSVs, and backups as private, and don't commit them to Git.

## Optional United inventory import

Skip this section unless you research United upgrades. See the [United hub](united/README.md) for related tools.

This exercise uses a local install with a throwaway database and watch folder. **Never run it against personal data.** Stop any running copy of Cleared first.

### 1. Start an isolated instance

From the `cleared` directory on macOS or Linux:

```bash
mkdir -p "$HOME/cleared-exercise/watch"
export CLEARED_DB_PATH="$HOME/cleared-exercise/exercise.db"
export CLEARED_WATCH_DIR="$HOME/cleared-exercise/watch"
echo "$CLEARED_WATCH_DIR"
./run.sh
```

On Windows, after completing the install above:

```powershell
New-Item -ItemType Directory -Force "$HOME\cleared-exercise\watch"
$env:CLEARED_DB_PATH = "$HOME\cleared-exercise\exercise.db"
$env:CLEARED_WATCH_DIR = "$HOME\cleared-exercise\watch"
echo $env:CLEARED_WATCH_DIR
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Copy the printed watch folder path.

### 2. Select the watch folder

1. Open <http://localhost:8000>.
2. Go to **Settings → Change folder**.
3. Enter the path you copied.
4. Select **Validate and save**.

### 3. Add the CSV

The filename must be exactly `PNPZ Data PZ.csv`. If 2027-01-21 has passed, replace it with a future date.

In a second terminal on macOS or Linux:

```bash
cat > "$HOME/cleared-exercise/watch/PNPZ Data PZ.csv" <<'EOF'
departure_date,last_seen,flight_number,aircraft,origin_airport,destination_airport,inventory
2027-01-21,Just now,UA58,Boeing 787-9,SFO,FRA,PZ2
EOF
```

In a second PowerShell window:

```powershell
@"
departure_date,last_seen,flight_number,aircraft,origin_airport,destination_airport,inventory
2027-01-21,Just now,UA58,Boeing 787-9,SFO,FRA,PZ2
"@ | Set-Content -Encoding ascii "$HOME\cleared-exercise\watch\PNPZ Data PZ.csv"
```

### 4. Scan and verify

1. In **Settings**, select **Scan now**.
2. Allow for the 90-second batch window.
3. Go to **Search → Upgrades**.
4. Filter by the CSV's departure date and **PZ**.

You should see UA58 from SFO to FRA with `PZ2`. This is sample data, not live availability.

Cleared archives imported files automatically, so the CSV leaving the watch folder is expected. See the [inventory guide](inventory-guide.md) for more on inventory files.

### 5. Clean up

Stop the server and close its terminal so the exercise variables don't carry over. Then delete the `cleared-exercise` folder from your home directory. Start Cleared from a new terminal for normal use.

## Back up your data

Stop Cleared before copying its database, and keep the copy somewhere separate. See [storage](storage.md) for data locations.

With Docker, the database and settings live in the named volume mounted at `/app/data`. Backing up `./imports` alone doesn't include them. `docker compose down` keeps the volume; `docker compose down -v` **deletes it**.

## Troubleshooting

| Problem | What to do |
| --- | --- |
| Python version error | Check that `python3 --version` (macOS/Linux) or `py -3.12 --version` (Windows) reports 3.11–3.14. |
| Port 8000 is in use | Stop the other Cleared instance or the application using the port. |
| Folder validation fails | Use the full path, and confirm that the folder exists and is writable. |
| Docker can't import or archive | Confirm that uid 10001 can write to `./imports`. |
| CSV isn't imported | Check the exact filename, header, and watch folder, then select **Scan now** and allow 90 seconds. |
| No search results | Match the date filter to the CSV and select **PZ**. |
| CSV disappeared | Check **Search → Upgrades**; imported files are archived automatically. |
