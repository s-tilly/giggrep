# GigGrep

> 🇫🇷 [Version française disponible dans README-fr.md](README-fr.md)

> **Note:** This project is **vibecoded with Antigravity + Gemini** from a living specification ([SPEC.md](SPEC.md)).

**GigGrep** is a personal concert-watching web application for the Paris / Île-de-France area, deployed as a single rootless Podman container.

## Features

1. **Multi-source venue & aggregator monitoring (34 Paris & Île-de-France sources):** watches configurable venues and aggregators via a lightweight collector registry (`html_llm` with HTML-to-Markdown + Gemini structured extraction and bounded pagination, native `rss` feeds, zero-token dedicated collectors for `opendata_paris` / Philharmonie, `sunset_sunside`, `baiser_sale`, `olympia`, `zenith_paris`, `paris_jazz_club`, and optional `ticketmaster` Discovery API).
2. **Email alerts & personal concert agenda (`/`):** sends grouped email notifications as soon as a followed artist is booked, displays upcoming followed & starred (`★`) concerts grouped by month with a "last refresh" status bar, one-click **`.ics` calendar export**, Watchdog alerts (7-day anti-spam cooldown), and an optional `--local-digest` email.
3. **Inverted "Par salle" discovery view (`/salles/`):** multi-venue checkbox selector grouped by area (*Ouest parisien*, *Paris — Clubs Jazz*, *Paris — Salles de concerts*), 1-click zone/category/weekend/newly-added shortcuts, calendar date-range pickers (supporting French `DD/MM/YYYY` input), full-text search, Spotify / YouTube discovery links, **"+ Agenda" (`.ics`)**, **"★"** one-off pinning, and **"+ Suivre"** with immediate local re-matching.
4. **Venue directory & clickable scrape logs (`/lieux/` & `/lieux/<id>/logs/`):** lists all monitored venues by area with full street addresses, Google Maps links, direct links to official programming pages, clickable scrape status badges opening the latest 30 `ScrapeLog` entries (including full error details), and 30-day Gemini token usage.
5. **Settings & email diagnostics (`/parametres/`):** read-only view of active runtime config (never exposing secrets), one-click **test email** button to verify SMTP delivery, and account password change.

## Stack & Architecture

- **Backend:** Python 3.13, Django 5.2 LTS (`config/` + `giggrep/`), SQLite (`IMMEDIATE` + `WAL`), Gunicorn + WhiteNoise.
- **LLM:** Official `google-genai` SDK (`gemini-4-hydrogen` by default, `ThinkingConfig(thinking_level="LOW")`, strict Pydantic structured outputs, no tool calling).
- **Scraping:** `httpx`, `beautifulsoup4`, `markdownify`, `feedparser` (with SSRF protection, 5 MB cap, SHA-256 hash short-circuit, and secret redaction).
- **UI:** Classic Django HTML templates + locally vendored PicoCSS + minimal local static JS (strict `script-src 'self'` CSP, zero inline scripts, zero Node/build chain).

See [SPEC.md](SPEC.md) for the complete technical specification.

## Local Testing (Podman Container Only)

Local testing is designed to run **inside a Podman container** (matching the production Python 3.13 environment—no direct Python installation required on the host).

### 1. Build the local image

```bash
podman build -f deploy/Containerfile -t giggrep:local .
```

### 2. Prepare a local `.env` file

```bash
cp deploy/.env.example .env.local
chmod 600 .env.local
```

Edit `.env.local` for local testing:
- Set `DEBUG=True` (automatically prints emails to container stdout if `EMAIL_HOST` is empty).
- Set `ALLOWED_HOSTS=127.0.0.1,localhost`.
- Add your `GEMINI_API_KEY` (and optionally `TICKETMASTER_API_KEY`).

### 3. Run the container locally

```bash
mkdir -p ./data
podman run -d --name giggrep-local \
  --env-file ./.env.local \
  -v ./data:/app/data:U \
  -p 127.0.0.1:8085:8000 \
  giggrep:local
```

### 4. Create the admin account and test

```bash
# Create initial superuser
podman exec -it giggrep-local python manage.py createsuperuser

# Verify healthcheck
curl -fsS http://127.0.0.1:8085/healthz

# Test a single venue scrape without sending emails
podman exec giggrep-local python manage.py sync_concerts --source "New Morning" --dry-run
```

Then open `http://127.0.0.1:8085/` in your browser.

### 5. Run the offline test suite in Podman

```bash
podman run --rm --entrypoint "" -e SECRET_KEY=test-only giggrep:local \
  python manage.py test
```

## Production Deployment (Podman Quadlet + Apache)

Images are automatically built and published by GitHub Actions to `ghcr.io/s-tilly/giggrep:latest` on pushes to `main`.

1. **Create runtime directories and `.env` on the server:**
   ```bash
   mkdir -p /opt/giggrep/data
   cp deploy/.env.example /opt/giggrep/.env
   chmod 600 /opt/giggrep/.env
   ```
   Fill in a strong random `SECRET_KEY` (>= 32 chars), `DEBUG=False`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `GEMINI_API_KEY`, and SMTP settings.

2. **Install the Podman Quadlet and daily sync timer:**
   - Copy `deploy/giggrep.container` to `~/.config/containers/systemd/` (or `/etc/containers/systemd/`).
   - Copy `deploy/giggrep-sync.service` and `deploy/giggrep-sync.timer` to `~/.config/systemd/user/`.
   - Reload and enable:
     ```bash
     systemctl --user daemon-reload
     systemctl --user start giggrep.service
     systemctl --user enable --now giggrep-sync.timer
     ```

3. **Create the initial superuser:**
   ```bash
   podman exec -it giggrep python manage.py createsuperuser
   ```

4. **Configure Apache reverse proxy:** adapt `deploy/apache-vhost.example.conf` for your domain and TLS certificate.

## CLI Commands

All commands run inside the container via `podman exec giggrep ...`:

- `python manage.py load_seed [path]` — idempotently syncs venues from `seed.json` (preserving runtime state) and inserts initial artists without reactivating removed ones.
- `python manage.py sync_concerts [--force] [--source <id|name>] [--dry-run] [--local-digest]` — scrapes active sources, runs the Watchdog, sends alerts/digests, and purges `ScrapeLog` entries older than 90 days.

## License

See [LICENSE](LICENSE).
