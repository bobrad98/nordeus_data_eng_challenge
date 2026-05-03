# Golf Rival Telemetry API

## Description

This project processes Golf Rival gameplay telemetry stored as JSON Lines (`.jsonl`) files, cleans and validates the raw events, persists the resulting data model in PostgreSQL, reconstructs user sessions and matches, and exposes analytical results through a FastAPI REST API.

The application is designed so that raw input files are processed during a dedicated data-preparation pipeline, not every time an API request is made. After the pipeline runs, the API reads from the persisted PostgreSQL model and executes SQL queries against the prepared tables.

Implemented functionality:

- detailed data cleaning and duplicate handling;
- PostgreSQL schema creation and data ingestion;
- session reconstruction based on timestamps and session pings, without relying on the `state` column;
- match reconstruction from `match_start` and `match_finish` event streams;
- REST API endpoints for user and map statistics;
- chart endpoint visualizing match counts by map over the last 7 available match dates.

## Project Structure

```text
project/
├── app/
│   ├── __init__.py
│   ├── build_sessions.py
│   ├── build_matches.py
│   ├── cleaning.py
│   ├── config.py
│   ├── db_schema.sql
│   ├── ingest.py
│   ├── main.py
│   ├── queries.py
│   ├── run_pipeline.py
│   └── utils.py
│
├── input_data/
│   ├── events.jsonl
│   └── maps.jsonl
│
├── output_data/
│   ├── clean_events.jsonl
│   ├── rejected_events.jsonl
│   └── duplicate_events.jsonl
│
├── reports/
│   ├── cleaning_summary.txt
│   ├── ingestion_summary.txt
│   ├── session_build_summary.txt
│   └── match_build_summary.txt
│
├── .env.example
├── .gitignore
├── README.md
└── requirements.txt
```

### Main files

- `app/cleaning.py` validates raw JSONL data, rejects invalid records, removes duplicate events, and writes cleaned output files.
- `app/ingest.py` creates the required PostgreSQL objects if missing and loads cleaned data into staging tables.
- `app/build_sessions.py` reconstructs user sessions from `session_ping` events.
- `app/build_matches.py` reconstructs matches from `match_start` and `match_finish` events.
- `app/run_pipeline.py` runs the full data-preparation pipeline in the required order.
- `app/queries.py` stores SQL queries used by the API.
- `app/main.py` defines the FastAPI application and API routes.
- `app/db_schema.sql` defines the PostgreSQL schema and tables.
- `app/config.py` stores paths, constants, and environment-based configuration.
- `app/utils.py` stores reusable low-level helpers such as JSONL reading/writing and database connection creation.

## Pipeline and API design

### 1. Data cleaning

Raw input files are read from:

```text
input_data/events.jsonl
input_data/maps.jsonl
```

The cleaning step validates JSONL structure, required fields, event-specific payloads, map references, event types, operating systems, session states, match outcomes, and common-sense constraints, such as preventing a player from playing a match against themselves.

Duplicate events are identified by event ID. If duplicate event IDs exist, the event with the earliest timestamp is kept and the discarded records are written separately for auditability.

Cleaning outputs:

```text
output_data/clean_events.jsonl
output_data/rejected_events.jsonl
output_data/duplicate_events.jsonl
reports/cleaning_summary.txt
```

### 2. PostgreSQL data model

The project uses PostgreSQL as the persisted target data model.

Main SQL tables:

```text
golf_rival.maps
golf_rival.users
golf_rival.session_pings
golf_rival.match_events
golf_rival.sessions
golf_rival.matches
golf_rival.match_players
```

The staging tables preserve cleaned event data, while `sessions`, `matches`, and `match_players` store reconstructed analytical entities used by the API.

### 3. Session reconstruction

Sessions are reconstructed from `session_ping` events using the task rule:

```text
If more than 120 seconds pass between two ping events, they belong to different sessions.
```

The implementation orders pings by user and timestamp. A new session starts when:

- the ping is the first observed ping for the user;
- the time gap from the previous ping is greater than 120 seconds;
- the session device OS changes.

The `state` column is validated during cleaning, but it is not used as the authoritative session boundary. It is used only for diagnostics.

Single-ping sessions are retained with `playtime_seconds = 0`, because the data confirms only one observed timestamp and assigning additional playtime would require an additional business assumption.


### 4. Match reconstruction

Raw match events do not contain a `match_id`. A complete match may contain events from both players, but the task states that match delivery may be partial.

The reconstruction groups events by:

- unordered player pair;
- `map_id`;
- event type;
- exact timestamp.

Then, for each player-pair/map stream:

1. `match_start` events with the same timestamp are grouped into one start group.
2. `match_finish` events with the same timestamp are grouped into one finish group.
3. Each finish group is paired with the latest unmatched preceding start group.
4. One row is inserted into `golf_rival.matches`.
5. One or two rows are inserted into `golf_rival.match_players`, depending on which player finish events are available.

A reconstructed match is considered valid when the available events collectively contain at least one `match_start` and at least one `match_finish` for the two participating players.

Detailed match reconstruction diagnostics are written to:

```text
reports/match_build_summary.txt
```

### 5. API design

The REST API is implemented with FastAPI. The API does not read the raw JSONL files, it queries the already prepared PostgreSQL tables.

Implemented endpoints:

```text
GET /health
GET /user-stats
GET /map-stats/{map_name}
GET /match-count-chart
```

## Installation

### 1. Clone the repository

```bash
git clone <repository-url>
cd <repository-folder>
```

### 2. Create and activate a virtual environment

Windows Git Bash:

```bash
python -m venv .venv
source .venv/Scripts/activate
```

Windows PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

Linux/macOS:

```bash
python -m venv .venv
source .venv/bin/activate
```

### 3. Install dependencies

```bash
python -m pip install -r requirements.txt
```

### 4. Prepare PostgreSQL

Create a PostgreSQL database, for example:

```sql
CREATE DATABASE golf_rival;
```

### 5. Configure environment variables

Create a local `.env` file in the project root with the database connection URL:

```env
DB_URL=postgresql://postgres:your_password@localhost:5432/golf_rival
```

### 6. Add input files

Place raw input files in the `input_data` folder:

```text
input_data/events.jsonl
input_data/maps.jsonl
```

## Usage

### 1. Run the full data pipeline

From the project root:

```bash
python -m app.run_pipeline
```

This executes:

1. cleaning;
2. PostgreSQL ingestion;
3. session reconstruction;
4. match reconstruction.

After successful execution, generated files are written to:

```text
output_data/
reports/
```

The API can be started after the pipeline finishes.

### 2. Start the API server

```bash
uvicorn app.main:app --reload
```

By default, the API is available at:

```text
http://127.0.0.1:8000
```

Interactive API documentation is available at:

```text
http://127.0.0.1:8000/docs
```

To stop the API server, press:

```text
Ctrl + C
```

Stopping the API server does not delete or modify the PostgreSQL data.

## API Endpoints

### Health check

```http
GET /health
```

Example:

```text
http://127.0.0.1:8000/health
```

Example response:

```json
{
  "status": "ok"
}
```

---

### User statistics

```http
GET /user-stats
```

Optional query parameters:

| Parameter | Type | Description |
|---|---|---|
| `countries` | list of strings | Optional country-code filter. Applies to `users.country`. |
| `os` | list of strings | Optional session operating-system filter. Applies to `sessions.device_os`, not registration OS. |

Example requests:

```text
http://127.0.0.1:8000/user-stats
http://127.0.0.1:8000/user-stats?countries=DEU
http://127.0.0.1:8000/user-stats?countries=DEU&countries=USA
http://127.0.0.1:8000/user-stats?os=iOS
http://127.0.0.1:8000/user-stats?countries=DEU&os=iOS
```

Response fields:

```text
username
country
fav_map
fav_map_win_ratio
total_playtime
total_win_ratio
avg_matches_per_session
registration_date
```

Notes:

- `total_playtime` is calculated from reconstructed sessions.
- The OS filter uses the session OS, not the registration OS.
- Match statistics are counted only when a player result can be assigned to one of that player’s reconstructed sessions. This is necessary because otherwise the session OS is unknown.
- `fav_map` is the map where the player has the highest win ratio.
- If multiple maps have the same win ratio, the implementation uses deterministic tie-breakers: more matches on the map first, then map name alphabetically.

Invalid OS values return `400 Bad Request`.
Invalid country codes return `400 Bad Request`.

---

### Map statistics

```http
GET /map-stats/{map_name}
```

Path parameter:

| Parameter | Type | Description |
|---|---|---|
| `map_name` | string | Name of the map to return statistics for. |

Optional query parameters:

| Parameter | Type | Description |
|---|---|---|
| `date_from` | date | Optional lower date boundary in `YYYY-MM-DD` format. |
| `date_to` | date | Optional upper date boundary in `YYYY-MM-DD` format. |

Example requests:

```text
http://127.0.0.1:8000/map-stats/Desert
http://127.0.0.1:8000/map-stats/Desert?date_from=2026-04-04
http://127.0.0.1:8000/map-stats/Desert?date_to=2026-04-06
http://127.0.0.1:8000/map-stats/Desert?date_from=2026-04-04&date_to=2026-04-06
```

Response fields:

```text
date
avg_playtime
best_player_username
match_cnt
```

Definitions:

- `date`: date on which the matches ended.
- `avg_playtime`: average match duration on the selected map on that date.
- `match_cnt`: number of matches on the selected map on that date.
- `best_player_username`: registered player with the highest cumulative win ratio on the selected map up to and including that date.

The date filters control which daily rows are returned. The cumulative best-player calculation still uses all previous map results up to each returned date.

Error behavior:

- Unknown map names return `404 Not Found`.
- `date_from > date_to` returns `400 Bad Request`.
- Valid map and valid date range with no matching statistics returns `404 Not Found` with an explanatory message.

---

### Match count chart

```http
GET /match-count-chart
```

Example:

```text
http://127.0.0.1:8000/match-count-chart
```

This route returns an HTML line chart showing match counts by map over the last 7 available match dates in the dataset. Each map is represented by a separate line.

The chart visualizes the same `match_cnt` metric returned by `/map-stats/{map_name}`. For efficiency, it queries the persisted PostgreSQL data model directly instead of making internal HTTP calls to the `/map-stats` endpoint.

## Error Handling

Implemented API error handling includes:

| Situation | Response |
|---|---|
| Invalid OS filter | `400 Bad Request` |
| Invalid country filter | `400 Bad Request` |
| Invalid date range where `date_from > date_to` | `400 Bad Request` |
| Unknown map name | `404 Not Found` |
| Valid map/date range but no map statistics found | `404 Not Found` |
| Database error | `500 Internal Server Error` |

FastAPI also automatically validates date format for `date_from` and `date_to`.

## Generated Reports

Each pipeline stage writes a report into `reports/`:

```text
reports/cleaning_summary.txt
reports/ingestion_summary.txt
reports/session_build_summary.txt
reports/match_build_summary.txt
```

These reports are useful for checking how many records were processed, rejected, inserted, or reconstructed.


## Notes on Data Interpretation

- The maps file uses raw fields `id` and `name`, which are normalized into `map_id` and `map_name` during ingestion.
- Session pings are loaded only for users with valid registration records.
- Match events are loaded more permissively than session pings because the task states that match delivery may be partial and unreliable.
- Match events are not required to reference registered users, but API fields requiring usernames can only use users present in `golf_rival.users`.
- Some reconstructed match-player rows cannot be assigned to a reconstructed session. These rows are excluded from `/user-stats` because the endpoint requires OS filtering based on session OS.
- The line chart uses the last 7 available match dates in the dataset, ending at `MAX(match_date)`, rather than the current system date. This makes the chart reproducible for static challenge data.
