# Storage, backup and restore

Cleared is a single-user local app. It stores its data in a SQLite database, a settings file, and an archive of imported CSV files.

## Where data lives

| Data | Local install | Docker Compose | Path override |
| --- | --- | --- | --- |
| Database | `data/cleared.db` | Under `/app/data` (volume) | `CLEARED_DB_PATH` |
| Settings | `config/settings.toml` | Under `/app/data` (volume) | `CLEARED_SETTINGS_PATH` |
| Watch directory | `~/Downloads/upgrades` | `./imports` on the host | `CLEARED_WATCH_DIR` |
| Imported CSV archive | `_ingested` in the watch directory | `./imports/_ingested` on the host | Follows the watch directory |

If you have set any path override, use your own paths in the commands below.

SQLite runs in write-ahead logging (WAL) mode. You may see `cleared.db-wal` and `cleared.db-shm` beside the database. The WAL file can hold committed data that is not yet in `cleared.db`, so never delete it or leave it out of a backup.

### Use a dedicated, trusted directory

- Use a watch directory that only Cleared imports use and only you can write to.
- Do not let other programs write to the database, settings or `_ingested` archive while Cleared is running.
- Do not edit, rename or recompress files in `_ingested`.

## Storage limits

Set limits in the settings file. These are the defaults:

```toml
[storage]
database_mib = 4096
archive_mib = 1024
reserve_mib = 1024
```

| Setting | Environment variable | Purpose |
| --- | --- | --- |
| `database_mib` | `CLEARED_DATABASE_MIB` | Database budget |
| `archive_mib` | `CLEARED_ARCHIVE_MIB` | `_ingested` archive budget |
| `reserve_mib` | `CLEARED_RESERVE_MIB` | Disk space to keep free |

### How the limits behave

- **History is never deleted to make room.** Reaching a limit stops imports; it does not prune old data.
- **Imports stop at 95% of the database budget.** With the default, that is about 3,891 MiB.
- **The archive check uses uncompressed size.** An import can be refused even if its compressed file would have fitted.
- **Compression is used only when it helps.** A CSV is stored as `.csv.gz` only if the result is smaller, so the archive may contain both `.csv` and `.csv.gz` files.
- **The free-space check is a heuristic.** It allows for eight times the incoming file size. It is an estimate, not a guarantee that the disk cannot fill.
- **WAL and temporary files are outside the database budget.** Actual disk use can exceed `database_mib`, so leave extra room.

The ingest log and the API log each keep up to two rotated backups of 1 MiB, in addition to the active log.

### If imports stop

1. Check free disk space and the sizes of the database and `_ingested`.
2. Make a backup using the steps below.
3. Free space elsewhere on the disk, or raise the relevant limit if the disk has room.
4. Restart Cleared and retry the import.

Do not delete database or archive files to get under a limit.

## Back up

Always stop Cleared first. Copying a live SQLite database can produce an inconsistent backup.

A complete backup contains:

- the database, plus its `-wal` and `-shm` files if present
- the settings file
- the whole `_ingested` directory, **with file modification times preserved**

Backups can contain personal data and credentials. Store them privately and never commit them.

### Local install

1. Stop Cleared with `Ctrl+C` in its terminal and wait for it to exit.
2. Confirm that nothing is listening on port 8000. This command should print nothing:

   ```sh
   lsof -nP -iTCP:8000 -sTCP:LISTEN
   ```

3. From the repository root, copy the data:

   ```sh
   (
     set -eu
     umask 077
     BACKUP="$HOME/cleared-backup-$(date +%Y%m%d-%H%M%S)"
     mkdir "$BACKUP"
     for f in data/cleared.db data/cleared.db-wal data/cleared.db-shm config/settings.toml; do
       if [ -e "$f" ]; then cp -p "$f" "$BACKUP/"; fi
     done
     if [ -d "$HOME/Downloads/upgrades/_ingested" ]; then
       cp -Rp "$HOME/Downloads/upgrades/_ingested" "$BACKUP/"
     fi
     ls -la "$BACKUP"
   )
   ```

   `cp -p` preserves modification times. If you use another tool, choose a mode that does the same, such as `rsync -a`.

4. Check that the listing includes everything you expect, then [verify the backup](#verify-a-backup).

CSV files still waiting in the watch directory are not included. Copy them separately if you need them.

### Docker Compose

Find the service name with `docker compose config --services`, then replace `SERVICE` below.

```sh
(
  set -eu
  umask 077
  docker compose stop
  BACKUP="$HOME/cleared-backup-$(date +%Y%m%d-%H%M%S)"
  mkdir -p "$BACKUP/data"
  docker compose cp SERVICE:/app/data/. "$BACKUP/data/"
  if [ -d imports/_ingested ]; then
    cp -Rp imports/_ingested "$BACKUP/"
  fi
  ls -la "$BACKUP" "$BACKUP/data"
)
```

Verify the backup, then restart with `docker compose start`.

Do not run `docker compose down -v` unless you intend to delete the Compose volumes.

### Verify a backup

Opening a database can change its WAL files, so check a separate copy. This requires the `sqlite3` command-line tool. Set `SOURCE` to the directory containing the backed-up database:

```sh
(
  set -eu
  SOURCE="/path/to/backup"
  CHECK="$(mktemp -d)"
  cp -p "$SOURCE"/cleared.db* "$CHECK/"
  sqlite3 "$CHECK/cleared.db" "PRAGMA integrity_check;"
  echo "Test copy: $CHECK"
)
```

The check should print `ok`. Delete the test copy afterwards. This checks database structure only; it does not check settings or archived CSV files.

## Restore

Restore the database, settings and archive from the **same backup**. Never combine a database with `-wal` or `-shm` files from another time.

### Local install

1. Stop Cleared and confirm that port 8000 is free, as described above.
2. From the repository root, set `BACKUP` and run:

   ```sh
   (
     set -eu
     BACKUP="/path/to/cleared-backup"
     WATCH="$HOME/Downloads/upgrades"
     STAMP="$(date +%Y%m%d-%H%M%S)"
     test -f "$BACKUP/cleared.db"
     mkdir -p data config "$WATCH"

     # Keep the current files instead of overwriting them.
     OLD="$HOME/cleared-before-restore-$STAMP"
     mkdir -m 700 "$OLD"
     for f in data/cleared.db data/cleared.db-wal data/cleared.db-shm config/settings.toml; do
       if [ -e "$f" ]; then mv "$f" "$OLD/"; fi
     done
     if [ -d "$WATCH/_ingested" ]; then mv "$WATCH/_ingested" "$OLD/"; fi

     # Restore, preserving modification times.
     for f in cleared.db cleared.db-wal cleared.db-shm; do
       if [ -e "$BACKUP/$f" ]; then cp -p "$BACKUP/$f" data/; fi
     done
     if [ -e "$BACKUP/settings.toml" ]; then
       cp -p "$BACKUP/settings.toml" config/
     fi
     if [ -d "$BACKUP/_ingested" ]; then
       cp -Rp "$BACKUP/_ingested" "$WATCH/"
     fi
   )
   ```

3. Start Cleared with `./run.sh`, open <http://localhost:8000>, and check your history and settings.
4. Keep the `cleared-before-restore-…` directory until you are satisfied with the result.

### Docker Compose

1. Back up the current state using the Docker steps above, and leave Cleared stopped.
2. Move the current database and its companion files aside. This assumes the database is `/app/data/cleared.db`; check your Compose configuration if you have changed it.

   ```sh
   docker compose run --rm --no-deps --entrypoint sh SERVICE -c '
     set -eu
     old="/app/data/before-restore-$(date +%Y%m%d-%H%M%S)"
     mkdir "$old"
     for f in /app/data/cleared.db /app/data/cleared.db-wal /app/data/cleared.db-shm; do
       if [ -e "$f" ]; then mv "$f" "$old/"; fi
     done
   '
   ```

3. Restore the volume contents and archive:

   ```sh
   (
     set -eu
     BACKUP="/path/to/cleared-backup"
     test -f "$BACKUP/data/cleared.db"
     docker compose cp "$BACKUP/data/." SERVICE:/app/data/
     mkdir -p imports
     if [ -d imports/_ingested ]; then
       mv imports/_ingested "$HOME/cleared-ingested-before-restore-$(date +%Y%m%d-%H%M%S)"
     fi
     if [ -d "$BACKUP/_ingested" ]; then
       cp -Rp "$BACKUP/_ingested" imports/
     fi
   )
   ```

4. Run `docker compose start`, then check your history and settings at <http://localhost:8000>.

If Cleared reports a permission error, check that the container user can read and write the restored files in `/app/data`.
