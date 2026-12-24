# United inventory: import, matching and history

[Back to the README](../README.md)

This optional United feature is separate from [multi-airline search](flight-search.md), which needs no CSV file. This guide explains how Cleared reads Seats.aero United upgrade-inventory CSV files, matches them to your flights and decides when two exports can be compared.

Cleared reports what an export contained. It does not query United live, and an inventory count does not guarantee that an upgrade will clear.

## Before you import

Cleared recognizes six inventory classes, one per file: `IN`, `PN`, `PZ`, `RN`, `XN` and `ZN`.

Keep the original filenames. Both of these are valid:

- `PNPZ Data PZ.csv`
- `PNPZ Data PZ (1).csv`

The word after `PNPZ Data` identifies the class. The optional number is the suffix browsers add to repeat downloads. Names such as `PZ.csv` or `PNPZ Data PZ copy.csv` do not match.

## File format

Columns A to G must hold these fields in this order:

```csv
departure_date,last_seen,flight_number,aircraft,origin_airport,destination_airport,inventory
2026-03-18,4 hours ago,UA123,Boeing 777-300ER,SFO,EWR,PZ4
2026-03-19,2 days ago,UA123,Boeing 777-300ER,SFO,EWR,PZ0
```

| Field | What to check |
|---|---|
| `departure_date` | Use `YYYY-MM-DD`, as shown |
| `last_seen` | A relative time such as `4 hours ago` |
| `flight_number` | Two letters, one to four digits and an optional letter, such as `UA123` |
| `aircraft` | Aircraft description |
| `origin_airport`, `destination_airport` | Airport codes for the flight |
| `inventory` | Class followed immediately by a whole number, such as `PZ4` |

`PZ 4`, `PZ` and `4` are not valid inventory values.

If a row's class disagrees with the filename, Cleared logs a warning and uses the row's class. For example, `PN2` inside `PNPZ Data PZ.csv` counts as `PN`.

## Import a set of files

1. Download the class files you need from Seats.aero.
2. Keep Cleared running. Its folder watcher runs inside the app.
3. Place the files in the watch directory configured in **Settings**.
4. Add all files from the same export session close together.
5. Wait for the batch to close before judging the results.

The watcher waits 3 seconds and checks that a file's size is stable before reading it. A stable file joins the open batch if less than 90 seconds have passed since the last file joined. Otherwise, it starts a new batch.

A batch closes when all six classes are present or when 90 seconds pass without a new file.

**Should you import all six?** Fewer is valid. However, two exports can only be compared when they contain the same classes, so choose a set and use it consistently.

## How timestamps work

`last_seen` is resolved against the CSV file's modification time, not the time you import it. For a file modified at `2026-03-10 18:42 UTC`:

| `last_seen` | Stored time (UTC) | Precision |
|---|---|---|
| `15 minutes ago` | `2026-03-10 18:27` | Minute |
| `4 hours ago` | `2026-03-10 14:00` | Hour |
| `2 days ago` | `2026-03-08 00:00` | Day |
| `1 week ago` | `2026-03-03 00:00` | Day |

A month counts as 30 days. Treat midnight on an older observation as "sometime around that day", not as an exact time.

**Avoid editing and resaving an export.** Saving changes the modification time, which shifts every resolved timestamp. Some copy and sync tools do the same.

## How flights are matched

Cleared looks up the latest observation using all five of these values:

- Departure date
- Flight number
- Origin
- Destination
- Target inventory class

A `PZ4` row for UA123 from SFO to EWR on March 18 says nothing about March 19, another route or `PN`.

The target class comes from the segment's explicit upgrade target, if set. Otherwise, Cleared derives it from the booked cabin and fare class.

## Read the six channels

Read each class as a separate channel:

- **Positive number:** `PZ4` means the export listed a count of 4 in `PZ`.
- **Zero:** `PZ0` means the export listed a count of 0.
- **No observation:** Cleared has no matching record. This is not the same as an observed zero.

Do not add channels together or substitute one for another. If your target is `PZ`, a positive `PN` count does not answer your question.

## Understand segment status

| Display | Meaning |
|---|---|
| `Confirmed` | The segment's upgrade status is recorded as cleared |
| `Not visible — operated by …` | Another carrier operates the flight, so this inventory does not cover it |
| `No upgrade path for this fare` | No upgrade rule was found for the cabin and fare class |
| `PZ never observed · 5 days tracked` | History exists, but no matching `PZ` observation was found |
| `No inventory data yet` | There is no matching observation and no tracked history |

An ineligible fare shows `Not upgrade-eligible` or a more specific note. The class and day count vary by segment.

## Compare changes over time

Each export is a snapshot, and a change is the difference between two of them. Cleared checks whether the newest pair is comparable and gives one of these reasons if it is not:

| Reason | What to do |
|---|---|
| `only one export so far` | Import another export later |
| `the two exports contain different fare classes` | Import the same class set as before |
| `the two exports differ in size by …` | Check for a partial download or different export filters |

For example, a drop from 10,000 rows to 6,000 is a 40% difference. Flights missing from the smaller file may reflect its coverage rather than lost inventory.

When a pair is comparable, a move from `PZ4` to `PZ1` means the later snapshot listed three fewer. It does not show when the change happened between observations, or why.

## Diagnose a file

Run the parser from the project root, in the Python environment used for Cleared:

```sh
python -m app.ingest.seatsaero_csv "path/to/PNPZ Data PZ.csv"
```

This inspects the file without touching the database. If the file parses correctly, look next at the watcher or flight matching.

## Troubleshooting and recovery

**A file is not picked up**

1. Check the filename against the examples above.
2. Confirm that the file is in the configured watch directory.
3. Confirm that the download has finished.
4. Restart the watcher from **Settings**. The server can stay running.

**One export was split into two batches**

A gap of 90 seconds or more separated the files. For the next export, finish all downloads first, then move the files into the watch directory together.

**A flight has no observation**

Compare all five matching values with the CSV row. Check the target class first, then the date and route.

**Times look wrong**

Check the file's modification time. If it changed after download, get a fresh export and import it unedited.

**A file is malformed or incomplete**

Download it again rather than repairing it by hand. Inspect the new copy with the parser before placing it in the watch directory.
