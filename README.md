# FPL League Standings

Live Fantasy Premier League standings for league `713788`.

The app serves a static frontend from `public/` and a small Python API at
`/api/standings`. It fetches Fantasy Premier League data on demand, caches live
responses briefly, and stores completed gameweek snapshots so locked weeks can
be replayed without refetching every team.

## Features

- Duo and individual standings views
- Gameweek selector for the current and completed gameweeks
- In-play and to-start player counts for each team
- Team detail cards with picks, chips, transfers, captaincy, bench, and point
  breakdowns
- Duo importance view showing which players matter most to each pairing
- Dark theme, with the light-theme implementation retained for future use
- Frozen snapshots for completed gameweeks

## Run Locally

```sh
python3 run.py
```

Then open `http://localhost:8000`.

Run the test suite with:

```sh
python3 -m unittest discover -v
```

## Configuration

Configuration defaults live in `config.py`. Override them with environment
variables when needed.

| Variable | Default | Description |
| --- | --- | --- |
| `FPL_LEAGUE_ID` | `713788` | Classic league ID to display. |
| `PORT` | `8000` | Local HTTP server port. |
| `FPL_TEAM_CARD_IMAGE` | `badge` | Use `badge` for FPL club badges or `headshot` for local manager images. |
| `FPL_GAMEWEEK_SNAPSHOT_DIR` | `data/gameweeks` | Directory used to read/write completed gameweek snapshots. |
| `UPSTASH_REDIS_REST_URL` | Unset | Enable shared caching with an Upstash Redis REST endpoint. |
| `UPSTASH_REDIS_REST_TOKEN` | Unset | Server-only Redis token; required when the URL is set. |

Pairings and local headshot paths are configured in `config.py`.

## Telegram Gameweek Report

The `Telegram gameweek report` GitHub Actions workflow sends a league report
containing captain groups, chips, transfers, and transfer hits. Add these
repository Actions secrets before enabling it:

| Secret | Description |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | Token issued by BotFather. |
| `TELEGRAM_CHAT_ID` | Destination group or chat ID. |
| `TELEGRAM_THREAD_ID` | Optional forum-topic ID. |

The workflow wakes every five minutes. Team scraping starts 30 minutes after
the live FPL deadline and retries until all 15 picks and transfer data are
available. A successful send creates a `telegram-report-*` git tag, which
prevents duplicates and defers further FPL checks until 30 minutes after the
next known deadline.

Scheduled delivery starts with the first deadline after this workflow is
committed, so enabling it cannot unexpectedly post an old report. The workflow
can also be run manually. Its `dry_run` option defaults to true so the generated
report is printed in the Actions log without posting to Telegram. To preview a
past or current gameweek locally after its reporting window:

```sh
python3 telegram_report.py --dry-run --allow-past
```

## API

The frontend reads standings from:

```text
GET /api/standings
```

Optional query parameters:

- `event=<gameweek>` returns a specific available gameweek.
- `refresh=1` bypasses the response cache and ignores saved snapshots for
  that request.

The response includes league metadata, the selected gameweek, available
gameweeks, refresh policy, pair standings, individual standings, duo importance,
and team details.

## Snapshots And Refreshing

When all fixtures in a gameweek are finished, the API writes a snapshot to
`data/gameweeks/gw-<id>.json` by default. Future requests for locked gameweeks
reuse that file unless `refresh=1` is supplied.

Live gameweeks advertise a `refreshPolicy`:

- `live`: poll every 20 seconds while a match is in play.
- `settling`: poll every 2 minutes shortly after a match finishes.
- `frozen`: stop polling when there are no recent live matches.

The local server also keeps an in-memory cache per selected gameweek, using the
same refresh policy to choose its cache duration.

For caching across Vercel instances and phones, connect an Upstash Redis database
and set both `UPSTASH_REDIS_REST_URL` and `UPSTASH_REDIS_REST_TOKEN` in the Vercel
project environment, then redeploy. No Python package is required. The shared
cache reuses live data for 20 seconds, settling data for 120 seconds, and frozen
data for one hour. A Redis lock makes simultaneous requests wait for the same
refresh. Each team's profile, picks, transfers, and chip history are cached
separately for each season and gameweek, retained for 400 days. Once a resource
is successfully fetched and validated, page loads, polling, and the refresh
button reuse it for that gameweek. Only missing resources are fetched again;
failed or incomplete responses have a 15-second retry cooldown. A full live
refresh then fetches only bootstrap metadata, league standings, fixtures, and
live points (four requests for a single-page league). Scores and substitutions
are calculated from the stored squad and fresh live data, including after the
gameweek is checked; picks are not fetched again for final reconciliation.

If Redis is configured but unavailable, requests fail rather than starting
duplicate FPL fetches. Without Redis configuration, in-memory caching is used,
including gameweek resources; it lasts only for the server process. Redis must
be configured in Production to share resources across instances and redeploys.

Returning to a visible tab waits out the remaining polling interval when its
data is still fresh; otherwise it requests standings from the server, which
reuses the shared result if available. Frozen tabs still do not poll.

## Deploy To Vercel

Import the repository into Vercel and leave the Framework Preset as **Other**.
Vercel serves the files in `public/` and deploys `api/standings.py` at
`/api/standings`; no build command is required.

Set `FPL_LEAGUE_ID` in the Vercel project environment variables only when
overriding the league ID from `config.py`. If you want persistent snapshots on a
traditional Python host, point `FPL_GAMEWEEK_SNAPSHOT_DIR` at a writable
directory. Static-only hosts such as GitHub Pages cannot serve the API endpoint.
