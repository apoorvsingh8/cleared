# Settings and provider setup

Connect providers here before running live [flight searches](flight-search.md) or [RouteMaxx](routemaxx-guide.md). SerpApi supplies cash fares and Seats.aero supplies awards. Use both for a full comparison. No United account is needed.

This guide also shows how to test providers with little quota and turn them off again. For installation and a feature overview, start with the [README](../README.md).

Cleared is designed for one person on a trusted machine. Do not expose it to the public internet.

## Decide whether you need a provider

You do not need credentials to work with local CSV files. Without any provider, you can still import and research upgrade CSV files offline.

Add a provider only if you want the data it supplies.

| Provider | Used for | Environment variable |
| --- | --- | --- |
| Seats.aero Pro partner key | Award availability | `CLEARED_SEATSAERO_KEY` |
| SerpApi (Google Flights) | Cash fares | `CLEARED_SERPAPI_KEY` |

The providers are independent, so you can use one without the other. Get your own key from the provider and review its current terms and limits first. The example settings mark Seats.aero access as non-commercial use only.

## Add a key safely

Treat each key like a password. Do not type it into a shell command, where it may be saved in your history. Keep it out of issues, screenshots, chat messages, and commits.

### Local install

The simplest route is to open **Settings** in Cleared and add the key there.

If you prefer to edit a file, use `config/settings.toml`.

1. Stop Cleared.
2. Check whether `config/settings.toml` already exists. If it does, keep it and skip the next step.
3. If it does not exist, copy the example from the project folder. The `-n` option prevents an existing file from being overwritten.

   ```bash
   cp -n config/settings.example.toml config/settings.toml
   ```

4. Open `config/settings.toml` in a text editor.
5. Enter your key as the `api_key` value under `[seatsaero]` or `[serpapi]`. Leave the other value empty if you are not using that provider.
6. Save the file and restart Cleared.

Never put a real key in `config/settings.example.toml`.

### Docker

Use **Settings** in the app. Docker keeps its settings at `/app/data/settings.toml` inside a named volume, so editing `config/settings.toml` on your computer is not the way to configure the container.

## Test with minimum quota

Test one provider at a time with a narrow search.

1. Note your current usage in your provider account, if it is shown there.
2. Open **Search** and choose **Award** for Seats.aero or **Cash** for SerpApi. Avoid **Both** during this test.
3. Search one route on one date.
4. Review the result, then check your provider usage again.

A search with no results does not prove that the key failed. Try one other common route before changing your setup.

Avoid repeated refreshes, which can spend more quota. Leave **RouteMaxx** and nightly checks in **Watching** until the basic test works. RouteMaxx can need many provider calls.

The example file sets a Seats.aero `daily_quota` of 1000 and a `cache_ttl_hours` of 6. These are local settings, not a promise about your provider plan. See the [flight search guide](flight-search.md) for more about searching.

## Disable a provider

1. Remove its key in **Settings**. For a local install, you can instead set the matching `api_key` to `""` in the settings file.
2. If you supplied the key through an environment variable, remove it from wherever you defined it.
3. Restart Cleared.

If a key may have been exposed, revoke or replace it with the provider as well. Removing it from Cleared does not cancel the key or any subscription.

## Understand where data goes

- **Local CSV research** uses files you import and needs no provider.
- **Live provider searches** send a request to the provider you configured. Expect it to receive your key and the search details needed to answer.
- **Stored data** is kept in the local database or the Docker volume. Results are snapshots and can be out of date.
- **Backups** may contain API keys and personal travel data, so store them securely.

See the [storage guide](storage.md) for locations and limits.

## Troubleshooting

| Problem | What to check |
| --- | --- |
| Key seems to be ignored | Confirm it is under the correct provider, then restart |
| Docker ignores a file edit | Make the change in **Settings** instead |
| Provider rejects requests | Check the key, plan access, and remaining quota in your provider account |
| Results look old | They may be cached, and refreshing can use quota |
| Nightly alerts are missing | Keep Cleared running, since checks stop when it does |

If you ask for help, describe the steps and the error text. Remove keys and personal travel details first, and never attach your settings file.
