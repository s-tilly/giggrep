# GigGrep — Agent Guidelines

Full specification: see `SPEC.md` (source of truth).

## Non-Negotiable Stack & Constraints
- Python 3.13, Django 5.2 LTS (`config/` + single app `giggrep/`), SQLite only (`IMMEDIATE` + `WAL`), Gunicorn + WhiteNoise, PicoCSS vendored locally.
- LLM: official `google-genai` SDK with `ThinkingConfig(thinking_level=...)` (never `google-generativeai`, never `thinking_budget`, no tool calling). Read `GEMINI_API_KEY` and `TICKETMASTER_API_KEY` lazily only at API call time, never in `settings.py`.
- Forbidden: PostgreSQL, Redis, Celery, DRF, React/Vue/Tailwind/Node, Playwright, cron inside container, Django `|safe` on scraped/LLM content, any secret in Git/tests/Containerfile `ARG`/`ENV`.
- `load_seed`: `update_or_create` on `Source.name` (never overwrite runtime fields); `get_or_create` on `Artist.canonical_name` (never reactivate inactive artists). Always commit migrations (never run `makemigrations` at container startup).

## Adding a New Venue / Source
1. First try a simple entry in `seed.json` using `html_llm` or `rss` (zero Python code).
2. If the venue requires a custom JSON API, pagination, or special parsing: add a self-contained collector in `giggrep/services/collectors/<name>.py`, register it in `COLLECTORS` (and import it in `collectors/__init__.py`), add offline unit tests, and add the entry to `seed.json`.

## Mandatory Testing & Verification
- For EVERY new feature, behavior change, collector, view, CLI command, or bug fix, you MUST systematically write or update both **unit tests** (services, collectors, helpers) and **Django tests** (`TestCase`, `Client` for views/auth/forms, `call_command` for CLI, `mail.outbox` for emails) in `giggrep/tests/` — 100% offline with mocked HTTP/LLM and zero API keys — without waiting to be asked.
- Lint: `ruff check .`
- Migrations check: `SECRET_KEY=test-only python manage.py makemigrations --check --dry-run`
- Tests: `SECRET_KEY=test-only python manage.py test`

## Mandatory Documentation Sync
- Whenever you modify code affecting behavior, models, configuration, CLI commands, collectors, or deployment, you MUST update `SPEC.md` accordingly without waiting to be asked (and update `README.md` / `README-fr.md` if setup, commands, or deployment change).
