"""
build_sessions.py

Builds reconstructed user sessions from golf_rival.session_pings.

Input table:
    - golf_rival.session_pings

Output table:
    - golf_rival.sessions

Report file:
    - reports/session_build_summary.txt

Session reconstruction rules:
    - For each user, pings are ordered by timestamp.
    - If the gap between two consecutive pings is greater than 120 seconds,
      a new session starts.
    - If the gap is exactly 120 seconds or less, the pings belong to the same
      session, unless device_os changes.
    - If device_os changes between consecutive pings, a new session starts.

The reconstruction does not rely on the state column. The state column is validated
during cleaning and used here only for post-build diagnostics.
"""

from __future__ import annotations

import psycopg

from app.config import (
    SESSION_BUILD_SUMMARY_PATH,
    ensure_output_directories,
)
from app.utils import get_connection, write_text_file


def clear_sessions_table(conn: psycopg.Connection) -> None:
    """
    Clear the derived sessions table before rebuilding it.

    The table structure is defined in db_schema.sql.
    This script only rebuilds the derived data.
    """

    conn.execute(
        """
        TRUNCATE TABLE golf_rival.sessions RESTART IDENTITY;
        """
    )


def build_sessions(conn: psycopg.Connection) -> int:
    """
    Reconstruct sessions from session_ping events and insert them into golf_rival.sessions.

    Session grouping rule:
        A new session starts when:
            - the current ping is the first ping for the user;
            - the gap from the previous ping is greater than 120 seconds;
            - the device_os differs from the previous ping's device_os.

    This makes the session device_os unambiguous, which is important because
    the user-stats API must support filtering by session OS.
    """

    result = conn.execute(
        """
        WITH ordered_pings AS (
            SELECT
                event_id,
                user_id,
                ping_timestamp,
                device_os,
                LAG(ping_timestamp) OVER (
                    PARTITION BY user_id
                    ORDER BY ping_timestamp, event_id
                ) AS previous_ping_timestamp,
                LAG(device_os) OVER (
                    PARTITION BY user_id
                    ORDER BY ping_timestamp, event_id
                ) AS previous_device_os
            FROM golf_rival.session_pings
        ),
        session_flags AS (
            SELECT
                event_id,
                user_id,
                ping_timestamp,
                device_os,
                CASE
                    WHEN previous_ping_timestamp IS NULL THEN 1
                    WHEN ping_timestamp - previous_ping_timestamp > 120 THEN 1
                    WHEN device_os <> previous_device_os THEN 1
                    ELSE 0
                END AS is_new_session
            FROM ordered_pings
        ),
        session_groups AS (
            SELECT
                event_id,
                user_id,
                ping_timestamp,
                device_os,
                SUM(is_new_session) OVER (
                    PARTITION BY user_id
                    ORDER BY ping_timestamp, event_id
                ) AS session_number
            FROM session_flags
        ),
        session_rows AS (
            SELECT
                user_id,
                session_number,
                device_os,
                MIN(ping_timestamp) AS session_start_timestamp,
                MAX(ping_timestamp) AS session_end_timestamp
            FROM session_groups
            GROUP BY
                user_id,
                session_number,
                device_os
        )
        INSERT INTO golf_rival.sessions (
            user_id,
            device_os,
            session_start_timestamp,
            session_end_timestamp,
            playtime_seconds
        )
        SELECT
            user_id,
            device_os,
            session_start_timestamp,
            session_end_timestamp,
            (session_end_timestamp - session_start_timestamp)::integer
                AS playtime_seconds
        FROM session_rows
        ORDER BY
            user_id,
            session_start_timestamp;
        """
    )

    return result.rowcount


def get_session_counts(conn: psycopg.Connection) -> dict[str, int]:
    """
    Return basic session-related counts.
    """

    session_count = conn.execute(
        """
        SELECT COUNT(*)
        FROM golf_rival.sessions;
        """
    ).fetchone()[0]

    user_count_with_sessions = conn.execute(
        """
        SELECT COUNT(DISTINCT user_id)
        FROM golf_rival.sessions;
        """
    ).fetchone()[0]

    zero_duration_sessions = conn.execute(
        """
        SELECT COUNT(*)
        FROM golf_rival.sessions
        WHERE playtime_seconds = 0;
        """
    ).fetchone()[0]

    return {
        "sessions": session_count,
        "users_with_sessions": user_count_with_sessions,
        "zero_duration_sessions": zero_duration_sessions,
    }


def get_session_os_counts(conn: psycopg.Connection) -> dict[str, int]:
    """
    Return session counts grouped by session device_os.
    """

    rows = conn.execute(
        """
        SELECT
            device_os,
            COUNT(*)
        FROM golf_rival.sessions
        GROUP BY device_os
        ORDER BY device_os;
        """
    ).fetchall()

    return {
        device_os: count
        for device_os, count in rows
    }


def get_playtime_summary(conn: psycopg.Connection) -> dict[str, int | float | None]:
    """
    Return basic playtime statistics.
    """

    row = conn.execute(
        """
        SELECT
            COALESCE(SUM(playtime_seconds), 0) AS total_playtime_seconds,
            MAX(playtime_seconds) AS max_playtime_seconds,
            ROUND(AVG(playtime_seconds), 2) AS avg_playtime_seconds
        FROM golf_rival.sessions;
        """
    ).fetchone()

    return {
        "total_playtime_seconds": row[0],
        "max_playtime_seconds": row[1],
        "avg_playtime_seconds": row[2],
    }


def get_session_state_diagnostics(conn: psycopg.Connection) -> dict[str, int]:
    """
    Run diagnostic checks comparing reconstructed sessions with session_ping state values.

    These checks do not affect reconstructed sessions. They are used only to report
    possible telemetry inconsistencies.

    The state column is not used for grouping sessions. It is used here only as a
    quality-control signal.
    """

    sessions_not_starting_with_started = conn.execute(
        """
        SELECT COUNT(*)
        FROM (
            SELECT DISTINCT ON (s.session_id)
                s.session_id,
                sp.state
            FROM golf_rival.sessions s
            JOIN golf_rival.session_pings sp
                ON sp.user_id = s.user_id
               AND sp.device_os = s.device_os
               AND sp.ping_timestamp BETWEEN s.session_start_timestamp
                                         AND s.session_end_timestamp
            ORDER BY
                s.session_id,
                sp.ping_timestamp,
                sp.event_id
        ) first_pings
        WHERE state <> 'started';
        """
    ).fetchone()[0]

    sessions_not_ending_with_ended = conn.execute(
        """
        SELECT COUNT(*)
        FROM (
            SELECT DISTINCT ON (s.session_id)
                s.session_id,
                sp.state
            FROM golf_rival.sessions s
            JOIN golf_rival.session_pings sp
                ON sp.user_id = s.user_id
               AND sp.device_os = s.device_os
               AND sp.ping_timestamp BETWEEN s.session_start_timestamp
                                         AND s.session_end_timestamp
            ORDER BY
                s.session_id,
                sp.ping_timestamp DESC,
                sp.event_id DESC
        ) last_pings
        WHERE state <> 'ended';
        """
    ).fetchone()[0]

    sessions_without_started_or_ended = conn.execute(
        """
        SELECT COUNT(*)
        FROM (
            SELECT
                s.session_id
            FROM golf_rival.sessions s
            JOIN golf_rival.session_pings sp
                ON sp.user_id = s.user_id
               AND sp.device_os = s.device_os
               AND sp.ping_timestamp BETWEEN s.session_start_timestamp
                                         AND s.session_end_timestamp
            GROUP BY s.session_id
            HAVING
                COUNT(*) FILTER (WHERE sp.state = 'started') = 0
                AND COUNT(*) FILTER (WHERE sp.state = 'ended') = 0
        ) sessions_without_boundary_states;
        """
    ).fetchone()[0]

    single_ping_sessions = conn.execute(
        """
        SELECT COUNT(*)
        FROM (
            SELECT
                s.session_id,
                COUNT(sp.event_id) AS ping_count
            FROM golf_rival.sessions s
            JOIN golf_rival.session_pings sp
                ON sp.user_id = s.user_id
               AND sp.device_os = s.device_os
               AND sp.ping_timestamp BETWEEN s.session_start_timestamp
                                         AND s.session_end_timestamp
            GROUP BY s.session_id
        ) session_ping_counts
        WHERE ping_count = 1;
        """
    ).fetchone()[0]

    return {
        "sessions_not_starting_with_started": sessions_not_starting_with_started,
        "sessions_not_ending_with_ended": sessions_not_ending_with_ended,
        "sessions_without_started_or_ended": sessions_without_started_or_ended,
        "single_ping_sessions": single_ping_sessions,
    }


def build_session_summary(
    inserted_sessions: int,
    session_counts: dict[str, int],
    session_os_counts: dict[str, int],
    playtime_summary: dict[str, int | float | None],
    state_diagnostics: dict[str, int],
) -> str:
    """
    Build the session reconstruction summary printed in terminal and written to a report.
    """

    lines = [
        "=== SESSION BUILD REPORT ===",
        f"Sessions inserted: {inserted_sessions}",
        "",
        "=== SESSION TABLE COUNTS ===",
        f"sessions: {session_counts['sessions']}",
        f"users_with_sessions: {session_counts['users_with_sessions']}",
        f"zero_duration_sessions: {session_counts['zero_duration_sessions']}",
        "",
        "=== SESSION OS COUNTS ===",
    ]

    for device_os in ["Android", "iOS"]:
        lines.append(f"{device_os}: {session_os_counts.get(device_os, 0)}")

    lines.extend(
        [
            "",
            "=== PLAYTIME SUMMARY ===",
            f"total_playtime_seconds: {playtime_summary['total_playtime_seconds']}",
            f"max_playtime_seconds: {playtime_summary['max_playtime_seconds']}",
            f"avg_playtime_seconds: {playtime_summary['avg_playtime_seconds']}",
            "",
            "=== SESSION STATE DIAGNOSTICS ===",
            f"sessions_not_starting_with_started: "
            f"{state_diagnostics['sessions_not_starting_with_started']}",
            f"sessions_not_ending_with_ended: "
            f"{state_diagnostics['sessions_not_ending_with_ended']}",
            f"sessions_without_started_or_ended: "
            f"{state_diagnostics['sessions_without_started_or_ended']}",
            f"single_ping_sessions: {state_diagnostics['single_ping_sessions']}",
        ]
    )

    return "\n".join(lines)


def main() -> None:
    """
    Run the session reconstruction step.

    This function is called by:
        - python -m app.build_sessions
        - python -m app.run_pipeline
    """

    ensure_output_directories()

    with get_connection() as conn:
        with conn.transaction():
            clear_sessions_table(conn)
            inserted_sessions = build_sessions(conn)

        session_counts = get_session_counts(conn)
        session_os_counts = get_session_os_counts(conn)
        playtime_summary = get_playtime_summary(conn)
        state_diagnostics = get_session_state_diagnostics(conn)

    session_summary = build_session_summary(
        inserted_sessions=inserted_sessions,
        session_counts=session_counts,
        session_os_counts=session_os_counts,
        playtime_summary=playtime_summary,
        state_diagnostics=state_diagnostics,
    )

    print(session_summary)

    write_text_file(
        SESSION_BUILD_SUMMARY_PATH,
        session_summary,
    )


if __name__ == "__main__":
    main()