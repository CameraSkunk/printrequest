# Development

There's no need to install Python locally: everything runs in Docker.

## Tests and lint

```bash
docker run --rm -v "$PWD":/src -w /src -e HOME=/tmp --user "$(id -u):$(id -g)" python:3.15-slim sh -c \
  'pip install -q --target /tmp/pkgs -r requirements-dev.txt && export PYTHONPATH=/tmp/pkgs \
   && python -m ruff check . && python -m pytest -q'
```

CI runs the same checks on every pull request, plus `pip-audit` and a Docker build with a smoke test.

## Run it locally

```bash
docker build -t printrequest:dev .
docker run --rm -p 8000:8000 -e COOKIE_SECURE=false -e BASE_URL=http://localhost:8000 \
  -e ADMIN_EMAIL=me@example.com -e ADMIN_PASSWORD=change-me-please printrequest:dev
```

Then open <http://localhost:8000>. The data lives inside the container and disappears when it stops; add `-v "$PWD/data":/data --user "$(id -u):$(id -g)"` to keep it.

## Database migrations

After changing `app/models.py`, generate a migration:

```bash
docker run --rm -v "$PWD":/src -w /src -e DATA_DIR=/tmp/d python:3.15-slim sh -c \
  "pip install -q -r requirements.txt && alembic upgrade head && alembic revision --autogenerate -m 'describe change'"
```

Check the generated file (SQLite needs `batch_alter_table` for most changes). The test suite fails if the models and migrations drift apart, and `tests/test_migrations.py` upgrades a populated database from the first release.

## Screenshots

`scripts/demo_screenshots.py` builds a throwaway site full of made-up requests and saves its pages as HTML; take screenshots of those with any headless browser. The images in `docs/screenshots/` were made this way.

## Layout

```
app/
  main.py              app, middleware, security headers, background digest task
  models.py            database tables and workflow statuses
  routes/              auth (sign-in, invites, resets, account), requests, messages, admin
  scraper/             Printables and MakerWorld importers, allowlisted HTTP client
  filament.py          filament types, stock and availability
  estimate.py          cost estimates; geometry.py measures model files
  messaging.py         conversations and the daily digest
  mailer.py            notification emails (templates in templates/email/)
  photos.py            finished-print photos (validation, metadata stripping)
  templates/ static/   server-rendered UI, no build step
migrations/            Alembic migrations, applied automatically on start
scripts/               bump_version.py, demo_screenshots.py
tests/
```
