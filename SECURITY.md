# Security policy

## Security model

Cleared is designed for one trusted user on one trusted computer. It runs at `localhost:8000` and **has no authentication**. Anyone who can reach the app may be able to view or change its data.

**Do not expose Cleared to a network or the internet.** In particular:

- Do not bind it to `0.0.0.0` or a LAN address on the host.
- Do not publish it through port forwarding, a tunnel or a public reverse proxy.
- With Docker, publish the port on loopback only, for example `127.0.0.1:8000:8000`. Check the active mapping with `docker compose ps`.
- Do not run it on a computer shared with people you do not trust.

Localhost access is not a complete security boundary. Other software running on your computer may also be able to reach the app.

## Protect your data

- Treat the database, settings, logs, imported CSV files and backups as sensitive.
- Never commit API keys, personal data or real imports.
- Limit file permissions to your own account, and consider full-disk encryption.
- Use a dedicated watch directory that only you can write to. Import only files you trust.
- Do not let other programs write to Cleared's data files.
- If a key is exposed, revoke it with the provider. Removing it from a file or from Git history is not enough.

See [Storage, backup and restore](docs/storage.md) for file locations and backup steps.

## Report a vulnerability

Check the repository's **Security** tab on GitHub. If **Report a vulnerability** is available, use it to report privately.

If that option is not available, open a public issue that says only that you have a security concern and need a private way to share it. **Do not include vulnerability details, exploit code, keys or personal data in a public issue.**

Once you have a private channel, include:

- the affected commit or version
- whether you use the local install or Docker
- steps to reproduce the problem, using synthetic data
- the likely impact
- a suggested fix, if you have one

No response time or fix date is guaranteed.

## Scope

Useful reports include:

- unsafe handling of imported files or paths
- exposure of keys or personal data in logs, responses or errors
- ways for a website to read or change data in the local app
- defaults that expose the app beyond the local computer

The lack of a login is a known design limit. A way to reach the app or its data despite following the guidance above is still worth reporting.
