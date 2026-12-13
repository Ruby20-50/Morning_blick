# Morning Blick

FastAPI app for a daily morning overview. A local language model (Ollama) makes the daily plan, and the page shows exactly what the plan is based on.

## What the start page shows

- **Today's plan:** outfit, things to bring, notes and a mood note. Button "Make today's plan" runs the prompt chain. Form "Your interests" (max 300 characters).
- **Facts for today's plan:** the exact lines the model receives: Berlin weather (Open-Meteo), today's appointments, open tasks, unread-email counts per category (never senders or subjects) and your interests. Built by `app/services/facts.py:build_facts()`.
- **Appointments:** today's calendar events (Nylas).
- **Worth reading today:** up to 3 Hacker News stories with one sentence each on why they may interest you.
- **Tasks:** your own tasks, stored in Postgres.
- **Ask your assistant:** ask about your day, or "add a task: …" (you approve before anything is saved).

Each card loads independently; a failing source shows "Currently unavailable".

## Setup

Requires Python 3.14 and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env                    # fill in your values, never commit .env
uv sync
uv run uvicorn app.main:app --reload    # http://127.0.0.1:8000  (API docs: /docs)
uv run pytest                           # offline tests
```

### Database (optional, Docker Compose)

Without `DATABASE_URL` the app runs, but tasks, plans and webhook storage are off.

```bash
# in .env: POSTGRES_USER, POSTGRES_PASSWORD (letters and digits), POSTGRES_DB, POSTGRES_PORT,
# DATABASE_URL=postgresql+psycopg://<user>:<password>@127.0.0.1:<port>/<db>
docker compose up -d       # Postgres 17 on 127.0.0.1, data in volume postgres_data
docker compose stop        # stop, data is kept
docker compose down -v     # WARNING: deletes all data
```

Tables are created at startup; restart the app if Postgres was not running then. User, password and database name apply only when the volume is first created.

### Local model (Ollama)

```bash
curl -fsSL https://ollama.com/install.sh | sh
ollama pull <model>        # use a model with tool support, e.g. qwen2.5
# in .env: MODEL_NAME=<name from ollama list>
uv run python -m app.scripts.try_model "What should I do first today?"
```

All model calls go through `app/ai_models/client.py`. CPU-only models are slow: raise `MODEL_TIMEOUT` if calls time out. Ollama inside the same WSL Ubuntu as the app is the simplest setup (default `OLLAMA_URL=http://localhost:11434`).

## How it works

**Prompt chain** (`POST /plan`, `app/ai_models/chain.py`): three model calls, one after another. After each, code checks the result; a failed check stops the chain and nothing is saved.

1. **Sort emails:** today's unread emails (max 20, sender and subject only) into `advertising`, `school`, `work`, `events`, `other`. Only the counts are kept.
2. **Pick news:** at most 3 of the latest 10 Hacker News stories, based on your interests.
3. **Daily plan:** structured `DailyPlan` from the facts (including the email counts).

If Nylas or Hacker News fails, that step is skipped and the chain goes on. A plan is stored per plan day (4 am to 4 am, `TIMEZONE`) and deleted after `RETENTION_DAYS` (default 14). The card has Delete and Delete-all links.

**Ask your assistant** (`POST /ask`): a router call returns a request type (`question_about_day`, `add_task`, `other`) and a confidence score. Below `CONFIDENCE_THRESHOLD` (default 0.7) nothing happens.
- `question_about_day`: answered from today's plan, the facts, up to 3 matching past plans (keyword `LIKE` search, max 2500 characters) and two read-only tools (open tasks, today's appointments; max 3 tool rounds).
- `add_task`: the model only proposes a title and due date; the task is created after you press Approve.

**Tasks:** stored in the database only, never in the calendar. A done task is deleted `DONE_TASK_HOURS` (default 24) after it was checked off; open tasks are never deleted automatically.

**Email (Nylas v3):** OAuth sign-in or a fixed `NYLAS_GRANT_ID`, read today's unread emails (never bodies), send email, and a `message.created` webhook with signature check. Repeated webhook deliveries are handled once if `DATABASE_URL` is set.

## Webhook setup

1. Install `cloudflared` and start the app.
2. Copy `docs/cloudflared-config.example.yml` to `docs/cloudflared-config.yml` (git-ignored), fill it in, start the tunnel (it exposes only `/events`) and set `SERVER_URL` in `.env`.
3. Run `uv run python -m app.scripts.create_webhook`, copy the printed secret into `.env` as `NYLAS_WEBHOOK_SECRET`, restart the app.

For OAuth, register `APP_BASE_URL/oauth/exchange` in the Nylas dashboard, then open `/nylas/auth`.

## Configuration (`.env`)

See `.env.example`. Main variables:

| Variable | Purpose |
|---|---|
| `NYLAS_API_KEY`, `NYLAS_CLIENT_ID`, `NYLAS_API_URI` | Nylas access |
| `NYLAS_GRANT_ID` | Optional fixed grant (skips OAuth) |
| `NYLAS_WEBHOOK_SECRET`, `SERVER_URL` | Webhook |
| `EMAIL` | Reply-to for sent emails |
| `APP_BASE_URL`, `ALLOWED_HOSTS` | App address; allowed `Host` headers (default `127.0.0.1,localhost`) |
| `DATABASE_URL` | Optional Postgres connection |
| `MODEL_NAME`, `OLLAMA_URL`, `MODEL_TIMEOUT` | Local model |
| `CONFIDENCE_THRESHOLD` | Router gate, 0 to 1 (default 0.7) |
| `RETENTION_DAYS`, `DONE_TASK_HOURS` | Plan and done-task retention (14 days, 24 hours) |
| `TIMEZONE`, `WEATHER_LATITUDE`, `WEATHER_LONGITUDE` | Time zone and weather location (Berlin) |
| `CACHE_TTL_WEATHER`, `CACHE_TTL_HN`, `CACHE_TTL_NYLAS` | Cache seconds (900, 600, 60) |

## Endpoints

| Method | Path | Description |
|---|---|---|
| GET | `/` | Start page |
| GET | `/health` | Health check |
| POST | `/plan`, `/plan/interests`, `/plan/delete`, `/plan/delete-all` | Make, configure and delete plans |
| POST | `/ask`, `/ask/discard` | Ask the assistant; discard a proposed task |
| GET | `/emails?category=<c>` | Today's unread emails of one category (sender, subject, time) |
| POST | `/tasks`, `/tasks/{id}/done`, `/tasks/{id}/delete` | Create, toggle, delete tasks |
| GET | `/nylas/auth`, `/oauth/exchange` | OAuth sign-in |
| POST | `/nylas/send-email` | Send an email |
| GET, POST | `/events` | Nylas webhook (POST needs a valid `x-nylas-signature`) |

## Security and privacy

- **CSRF:** cross-site POST/PUT/PATCH/DELETE get `403` (`app/api/csrf.py`).
- **Host check:** hosts outside `ALLOWED_HOSTS` get `400` (DNS-rebinding protection). Add the tunnel host name if `/events` fails through the tunnel.
- **Logs:** counts, ids, exception types and durations only; never email content, task titles, plan text, questions or answers. The OAuth code is masked in the access log.
- **Database:** stores tasks, plans (with email counts and news picks), interests, webhook ids. Never email subjects, bodies or addresses. `pg_dump` backups are outside the automatic deletion.

## Tests

`uv run pytest` runs offline: network calls are blocked, providers use mocked clients and hand-written fixtures in `tests/fixtures/`, and the webhook storage tests use in-memory SQLite.

## Data sources

| Source | Used for | Terms |
|---|---|---|
| [Open-Meteo](https://open-meteo.com/) | Weather | CC BY 4.0, attribution required (shown in the footer); non-commercial free tier |
| [Hacker News API](https://github.com/HackerNews/API) | News picks | Public API |
| [Nylas v3](https://developer.nylas.com/) | Calendar and email (read-only, own grant) | Your Nylas plan |

## Known limitations

- One undecodable Nylas message or event can make the whole email line or the Appointments card "unavailable".
- Caches and sessions are in memory, per process.
- No migrations: `init_db()` only creates missing tables.
- Public transport routes are not part of the plan yet.

## Credits

[Dave Ebbelaar](https://www.youtube.com/@daveebbelaar): [workspace-template](https://github.com/daveebbelaar/demo-project/tree/main), [ai-cookbook](https://github.com/daveebbelaar/ai-cookbook), [Building AI Agents in Pure Python](https://www.youtube.com/watch?v=bZzyPscbtI8&t=2s)