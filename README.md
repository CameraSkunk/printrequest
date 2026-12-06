<h1 align="center">
  <img src="app/static/favicon.svg" width="40" height="40" alt=""><br>
  Print Requests
</h1>

<p align="center">
  A small, self-hosted, invite-only app for collecting 3D print requests from friends, family or co-workers.<br>
  Paste a Printables or MakerWorld link, follow the print from <em>submitted</em> to <em>done</em>, and see roughly what it costs.
</p>

<p align="center">
  <a href="https://github.com/CameraSkunk/printrequest/actions/workflows/ci.yml"><img src="https://github.com/CameraSkunk/printrequest/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/CameraSkunk/printrequest/releases/latest"><img src="https://img.shields.io/github/v/release/CameraSkunk/printrequest?label=release" alt="Latest release"></a>
  <img src="https://img.shields.io/badge/docker-ghcr.io-blue?logo=docker&logoColor=white" alt="Docker image on GHCR">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT licence"></a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/board-dark.png">
    <img src="docs/screenshots/board.png" alt="The admin board: requests in Pending, Planned, Printing, Completed and Rejected columns" width="900">
  </picture>
</p>

## Features

**For the people asking for prints**

- **Request from a link or a file.** Printables and MakerWorld links import the name, picture, description and licence automatically; Printables also brings the model files. STL, 3MF, OBJ, STEP and ZIP uploads work too.
- **Pick the filament.** Choose a type, then one of the colours actually in stock (marked *available*), or ask for something else and add a link to the exact filament.
- **See a cost estimate** for the chosen filament and quantity, plus what it would cost in the other types.
- **Follow progress:** *Awaiting review → Selected → In progress → Completed*, or *Rejected* with the reason. Get an email at each step, with photos of the finished print attached.
- **Message the printer** about a request, in the app.

**For the person doing the printing**

- **A board** of every request (*Pending → Planned → Printing → Completed / Rejected*), plus a list view and search.
- **Filament inventory:** brand, type, colour, spool count and cost per kg. Requests show *In stock* or *Needs ordering*, and the board flags anything you'd need to buy.
- **Cost estimates:** from MakerWorld's own print-profile weight, a sliced 3MF, or the model's shape (walls plus your usual infill). They're a guide, not a quote.
- **Finished-print photos** attached to the "Completed" email, then removed when you archive the job.
- **An archive** that keeps finished jobs out of the way but searchable, for reprints.
- **Messages** with each person, with emails either as they arrive or as a daily digest at a time you choose.
- **Turn off what you don't need** under Admin → Features: cost estimates (or show them to admins only), filament choice and messages.
- **An optional Venmo box** (off by default) on each person's request page, with a QR code, for anyone who'd like to chip in for filament.
- **Invites and password resets by email**, users and admins, enter requests on someone's behalf, and optional 3MF downloads through your own MakerWorld account.

<table>
  <tr>
    <td width="50%"><img src="docs/screenshots/request.png" alt="A finished request: progress tracker, cost estimate and photos of the print"></td>
    <td width="50%"><img src="docs/screenshots/filament.png" alt="Admin → Filament: the filament on hand with spool counts and prices"><br><br><img src="docs/screenshots/messages.png" alt="A conversation between a requester and the printer"></td>
  </tr>
  <tr>
    <td align="center"><sub>What a requester sees once their print is done</sub></td>
    <td align="center"><sub>Filament on hand, and messages</sub></td>
  </tr>
</table>

### Model import support

| Site | Details + picture | Files | Cost estimate |
|---|---|---|---|
| Printables | ✅ automatic | ✅ downloaded automatically (public models) | ✅ from the files |
| MakerWorld | ✅ automatic (public Bambu cloud API, no account) | ⚙️ optional: connect your MakerWorld account under **Admin → MakerWorld**, then **Download 3MF** | ✅ from the print profile |
| Anything else | link saved | requester uploads | ✅ from the files |

The importer only connects over HTTPS to an allowlist of hosts (`printables.com`, `makerworld.com`, `bblmw.com`, `api.bambulab.com`) and checks every redirect, so a submitted link can't be used to reach anything on your network.

---

## Quick start

You need Docker with the Compose plugin. The app is a single container with SQLite; all data lives in one host directory.

```bash
mkdir printrequest && cd printrequest
curl -fsSLO https://raw.githubusercontent.com/CameraSkunk/printrequest/main/docker-compose.yml
curl -fsSL https://raw.githubusercontent.com/CameraSkunk/printrequest/main/.env.example -o .env
nano .env            # at least BASE_URL, ADMIN_EMAIL, ADMIN_PASSWORD
mkdir data && sudo chown 10001:10001 data
docker compose up -d
```

Open `http://<server>:8000` and sign in with `ADMIN_EMAIL` / `ADMIN_PASSWORD`. Then:

1. **Admin → Email:** add your SMTP details so invites, resets and notifications can go out (Gmail, Outlook, Fastmail or your own relay).
2. **Admin → Invites:** invite people by email. Each link works once and expires after `INVITE_DAYS` days.
3. **Admin → Filament:** add what you have on hand, with prices if you want cost estimates.

Once the admin account exists you can remove `ADMIN_PASSWORD` from `.env`. Locked out? `docker compose exec printrequest python -m app reset-password`.

> [!NOTE]
> The container runs as UID/GID `10001` by default. Either give that user the data directory (above), or set `PUID`/`PGID` in `.env` to a user that already owns it. If it can't write there, it exits with a message saying which UID needs access.

## Putting it on the internet

The app is meant to sit behind a reverse proxy that terminates HTTPS. A common setup is **Cloudflare Tunnel → Caddy → the app**:

```caddy
print.example.com {
    reverse_proxy 192.168.10.20:8000   # the Docker host and HOST_PORT
    request_body {
        max_size 100MB
    }
}
```

If the tunnel hands Caddy plain HTTP, use `http://print.example.com { … }` instead. Keep `COOKIE_SECURE=true` either way, since visitors reach the app over HTTPS. Cloudflare Access can add an extra login in front if you like; invite links still work for anyone who passes it.

**Set `FORWARDED_ALLOW_IPS`** to every proxy in front of the app (for the setup above: Caddy, and the cloudflared connector that Caddy trusts). The app only believes `X-Forwarded-For` on connections from those addresses, and walks it right to left to find the real visitor. Login rate limiting depends on this: if the port is reachable on your LAN, anyone else could otherwise fake their address. The app logs a warning while it's left at `*`.

`BIND_ADDRESS=127.0.0.1` keeps the port off the LAN entirely when the proxy runs on the same host.

## Configuration

Everything is set in `.env`; [.env.example](.env.example) explains each option.

| Setting | Default | What it does |
|---|---|---|
| `BASE_URL` | | The public address, used in emails and invite links |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` / `ADMIN_NAME` | | Creates the first admin on first start |
| `SECRET_KEY` | generated | Signs sessions and encrypts stored passwords/tokens. Generated into the data directory if unset |
| `COOKIE_SECURE` | `true` | Set `false` only for plain-HTTP testing |
| `FORWARDED_ALLOW_IPS` | `*` | The proxies whose forwarded headers are trusted (see above) |
| `HOST_PORT` / `BIND_ADDRESS` | `8000` / `0.0.0.0` | Where the container is published |
| `DATA_PATH`, `PUID`, `PGID` | `./data`, `10001` | Host data directory and the user that owns it |
| `PRINTREQUEST_TAG` | `latest` | Which image tag to run (see [Updating](#updating)) |
| `MAX_UPLOAD_MB`, `MAX_DOWNLOAD_MB`, `MAX_SCRAPE_FILES` | `95`, `200`, `20` | Size and count limits for uploads and imports |
| `INVITE_DAYS`, `SESSION_DAYS` | `7`, `14` | How long invites and sign-ins last |
| `APP_NAME` | `Print Requests` | The name shown in the app and emails |

## Updating

```bash
docker compose pull && docker compose up -d
```

On start-up the app backs up the database to `data/backups/` (keeping the last 10) and applies any migrations. If a migration fails, it restores the backup.

Versions are **MAJOR.MINOR.SECURITY**, and every release is published as `X.Y.Z`, `X.Y`, `X` and `latest`, so `PRINTREQUEST_TAG` decides how far automatic updates (Watchtower, Arcane, etc.) can move:

| Tag | You get |
|---|---|
| `0.14` | security fixes only, within 0.14.x |
| `0` | new features and security fixes within major version 0 |
| `latest` | everything, including major versions (read their release notes first) |

Dependency and base-image security updates are released automatically. See the [changelog](CHANGELOG.md) for what changed, and the page footer or `/healthz` for the running version.

## Backups

Back up the `DATA_PATH` directory:

```
printrequest.db   SQLite database
files/            model files, one folder per request
thumbs/           thumbnails
photos/           finished-print photos (removed when a request is archived)
backups/          automatic pre-migration database backups
.secret_key       generated if SECRET_KEY isn't set (needed to read stored SMTP/MakerWorld secrets)
```

For a fully consistent copy, stop the container first (`docker compose stop`) or back up while it's idle.

## Security

- Passwords are hashed with Argon2. Invite and reset tokens are stored only as SHA-256 hashes and work once.
- Sessions are signed, HTTP-only, `SameSite=Lax` cookies; changing a password or disabling a user signs out all their sessions.
- Every form is CSRF-protected, and sign-in, password resets and messages are rate limited.
- A strict Content-Security-Policy: same-origin content only, no inline scripts or styles.
- Uploaded files are stored under random names and served only to the requester and admins. Uploaded photos are checked by content and stripped of location data; 3MF XML is parsed with `defusedxml`.
- The SMTP password and MakerWorld token are encrypted at rest.
- The container runs as non-root on a read-only root filesystem with all capabilities dropped.

Found a security problem? Please report it privately through [GitHub's security advisories](https://github.com/CameraSkunk/printrequest/security/advisories/new) rather than in a public issue.

## Development

No local Python needed; everything runs in Docker. See [docs/development.md](docs/development.md) for running the tests, the project layout and adding migrations, and [docs/releasing.md](docs/releasing.md) for how releases and automatic security updates work.

## How it's built

Print Requests is written largely with [Claude Code](https://claude.com/claude-code), Anthropic's AI coding assistant. I decide what it does, review and test every change, and run it for my own printer. It has an automated test suite and CI on every change, but treat it like any small hobby project: read the release notes and keep backups.

## Contributing

Bug reports and ideas are welcome as issues. Pull requests are welcome too, but this is a personal project, so please open an issue first for anything big. Changes are reviewed and merged by the maintainer.

## Licence

[MIT](LICENSE): use it, change it and share it, keeping the copyright notice.
