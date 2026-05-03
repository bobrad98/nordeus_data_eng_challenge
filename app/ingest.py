"""
ingest.py

Loads cleaned data into PostgreSQL staging tables.

Input files:
    - input_data/maps.jsonl
    - output_data/clean_events.jsonl

Target tables:
    - golf_rival.maps
    - golf_rival.users
    - golf_rival.session_pings
    - golf_rival.match_events

This script assumes that:
    - data cleaning has already been done by app.cleaning
    - app/db_schema.sql exists and creates the required database schema
"""

from __future__ import annotations

from typing import Any

import psycopg

from app.config import (
    SCHEMA_PATH,
    MAPS_PATH,
    CLEAN_EVENTS_PATH,
    INGESTION_SUMMARY_PATH,
    ensure_output_directories,
)
from app.utils import get_connection, read_jsonl, write_text_file


def run_schema(conn: psycopg.Connection) -> None:
    """
    Execute db_schema.sql.

    During development, db_schema.sql may drop and recreate the schema.
    """

    with open(SCHEMA_PATH, "r", encoding="utf-8") as schema_file:
        schema_sql = schema_file.read()

    conn.execute(schema_sql)


def normalize_map_record(record: dict[str, Any]) -> tuple[str, str]:
    """
    Normalize map fields from maps.jsonl.

    The input file uses:
        - id
        - name

    The database uses:
        - map_id
        - map_name
    """

    map_id = record["id"].strip()
    map_name = record["name"].strip()

    return map_id, map_name


def load_maps(conn: psycopg.Connection) -> int:
    """
    Load maps into golf_rival.maps.

    Existing map_id rows are treated as already loaded.
    """

    map_records = read_jsonl(MAPS_PATH)
    loaded_count = 0

    for record in map_records:
        map_id, map_name = normalize_map_record(record)

        result = conn.execute(
            """
            INSERT INTO golf_rival.maps (
                map_id,
                map_name
            )
            VALUES (%s, %s)
            ON CONFLICT (map_id) DO NOTHING;
            """,
            (map_id, map_name),
        )

        loaded_count += result.rowcount

    return loaded_count


def load_users(conn: psycopg.Connection, clean_events: list[dict[str, Any]]) -> int:
    """
    Load registration events into golf_rival.users.

    Existing user_id rows are treated as already loaded.
    """

    loaded_count = 0

    for event in clean_events:
        if event["event_type"] != "registration":
            continue

        event_data = event["event_data"]

        result = conn.execute(
            """
            INSERT INTO golf_rival.users (
                user_id,
                username,
                country,
                registration_device_os,
                registration_timestamp
            )
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (user_id) DO NOTHING;
            """,
            (
                event["user_id"],
                event_data["username"],
                event_data["country"],
                event_data["device_os"],
                event["timestamp"],
            ),
        )

        loaded_count += result.rowcount

    return loaded_count


def load_session_pings(
    conn: psycopg.Connection,
    clean_events: list[dict[str, Any]],
) -> int:
    """
    Load session_ping events into golf_rival.session_pings.

    Session pings are loaded only when:
        - the user exists in golf_rival.users;
        - the ping timestamp is not earlier than the user's registration timestamp.

    This enforces the assumption that gameplay sessions belong to registered users
    and cannot occur before registration.
    """

    loaded_count = 0

    for event in clean_events:
        if event["event_type"] != "session_ping":
            continue

        event_data = event["event_data"]

        result = conn.execute(
            """
            INSERT INTO golf_rival.session_pings (
                event_id,
                user_id,
                ping_timestamp,
                state,
                device_os
            )
            SELECT
                %s,
                %s,
                %s,
                %s,
                %s
            WHERE EXISTS (
                SELECT 1
                FROM golf_rival.users u
                WHERE u.user_id = %s
                  AND u.registration_timestamp <= %s
            )
            ON CONFLICT (event_id) DO NOTHING;
            """,
            (
                event["id"],
                event["user_id"],
                event["timestamp"],
                event_data["state"],
                event_data["device_os"],
                event["user_id"],
                event["timestamp"],
            ),
        )

        loaded_count += result.rowcount

    return loaded_count


def load_match_events(
    conn: psycopg.Connection,
    clean_events: list[dict[str, Any]],
) -> int:
    """
    Load match_start and match_finish events into golf_rival.match_events.

    Match events are loaded more permissively than session pings:
        - user_id and opponent_id are not required to exist in golf_rival.users;
        - map_id must exist in golf_rival.maps.

    This preserves structurally valid match evidence because the task states that
    match event delivery can be partial and unreliable.
    """

    loaded_count = 0

    for event in clean_events:
        if event["event_type"] not in {"match_start", "match_finish"}:
            continue

        event_data = event["event_data"]

        outcome = None

        if event["event_type"] == "match_finish":
            outcome = event_data["outcome"]

        result = conn.execute(
            """
            INSERT INTO golf_rival.match_events (
                event_id,
                event_timestamp,
                event_type,
                user_id,
                opponent_id,
                map_id,
                outcome
            )
            SELECT
                %s,
                %s,
                %s,
                %s,
                %s,
                %s,
                %s
            WHERE EXISTS (
                SELECT 1
                FROM golf_rival.maps m
                WHERE m.map_id = %s
            )
            ON CONFLICT (event_id) DO NOTHING;
            """,
            (
                event["id"],
                event["timestamp"],
                event["event_type"],
                event["user_id"],
                event_data["opponent_id"],
                event_data["map_id"],
                outcome,
                event_data["map_id"],
            ),
        )

        loaded_count += result.rowcount

    return loaded_count


def get_table_counts(conn: psycopg.Connection) -> dict[str, int]:
    """
    Return row counts for staging tables.
    """

    tables = [
        "maps",
        "users",
        "session_pings",
        "match_events",
    ]

    table_counts: dict[str, int] = {}

    for table in tables:
        count = conn.execute(
            f"SELECT COUNT(*) FROM golf_rival.{table};"
        ).fetchone()[0]

        table_counts[table] = count

    return table_counts


def get_match_event_type_counts(conn: psycopg.Connection) -> dict[str, int]:
    """
    Return match event counts grouped by event_type.
    """

    rows = conn.execute(
        """
        SELECT
            event_type,
            COUNT(*)
        FROM golf_rival.match_events
        GROUP BY event_type
        ORDER BY event_type;
        """
    ).fetchall()

    return {
        event_type: count
        for event_type, count in rows
    }


def build_ingestion_summary(
    clean_events_read: int,
    maps_loaded: int,
    users_loaded: int,
    session_ping_count: int,
    match_event_count: int,
    table_counts: dict[str, int],
    match_event_type_counts: dict[str, int],
) -> str:
    """
    Build the ingestion summary printed in the terminal and written to a report.
    """

    lines = [
        "=== INGESTION REPORT ===",
        f"Clean events read: {clean_events_read}",
        f"Maps newly inserted: {maps_loaded}",
        f"Users newly inserted: {users_loaded}",
        f"Session pings newly inserted: {session_ping_count}",
        f"Match events newly inserted: {match_event_count}",
        "",
        "=== DATABASE TABLE COUNTS ===",
    ]

    for table_name in ["maps", "users", "session_pings", "match_events"]:
        lines.append(f"{table_name}: {table_counts.get(table_name, 0)}")

    lines.append("")
    lines.append("=== MATCH EVENT TYPE COUNTS ===")

    for event_type in ["match_finish", "match_start"]:
        lines.append(f"{event_type}: {match_event_type_counts.get(event_type, 0)}")

    return "\n".join(lines)


def main() -> None:
    """
    Run the ingestion step.

    This function is called by:
        - python -m app.ingest
        - python -m app.run_pipeline
    """

    ensure_output_directories()

    clean_events = read_jsonl(CLEAN_EVENTS_PATH)

    with get_connection() as conn:
        with conn.transaction():
            run_schema(conn)

            maps_loaded = load_maps(conn)
            users_loaded = load_users(conn, clean_events)
            session_ping_count = load_session_pings(conn, clean_events)
            match_event_count = load_match_events(conn, clean_events)

        table_counts = get_table_counts(conn)
        match_event_type_counts = get_match_event_type_counts(conn)

    ingestion_summary = build_ingestion_summary(
        clean_events_read=len(clean_events),
        maps_loaded=maps_loaded,
        users_loaded=users_loaded,
        session_ping_count=session_ping_count,
        match_event_count=match_event_count,
        table_counts=table_counts,
        match_event_type_counts=match_event_type_counts,
    )

    print(ingestion_summary)

    write_text_file(
        INGESTION_SUMMARY_PATH,
        ingestion_summary,
    )


if __name__ == "__main__":
    main()