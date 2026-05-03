"""
build_matches.py

Builds reconstructed matches from golf_rival.match_events.

Input table:
    - golf_rival.match_events

Output tables:
    - golf_rival.matches
    - golf_rival.match_players

Report file:
    - reports/match_build_summary.txt

Improved reconstruction rule:
    - Events are grouped by unordered player pair and map_id.
    - match_start events with the same pair, map_id, and timestamp are grouped
      into one start group.
    - match_finish events with the same pair, map_id, and timestamp are grouped
      into one finish group.
    - Each finish group is paired with the latest unmatched start group before it.
    - Each reconstructed match can have one or two player outcome rows, depending
      on how many finish events were available in the finish group.

This version uses exact timestamp grouping only. No time-tolerance grouping is used.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone

import psycopg

from app.config import (
    MATCH_BUILD_SUMMARY_PATH,
    ensure_output_directories,
)
from app.utils import get_connection, write_text_file


@dataclass
class MatchEvent:
    """
    Represents one staged match_start or match_finish event.
    """

    event_id: int
    event_timestamp: int
    event_type: str
    user_id: str
    opponent_id: str
    map_id: str
    outcome: float | None


@dataclass
class MatchEventGroup:
    """
    Represents grouped start or finish events.

    Events are grouped when they have:
        - same unordered player pair
        - same map_id
        - same event_type
        - same event_timestamp
    """

    player_1_id: str
    player_2_id: str
    map_id: str
    event_type: str
    event_timestamp: int
    events: list[MatchEvent]


@dataclass
class ReconstructedMatch:
    """
    Represents one reconstructed match before database insertion.
    """

    player_1_id: str
    player_2_id: str
    map_id: str
    match_start_timestamp: int
    match_finish_timestamp: int
    duration_seconds: int
    match_date: date
    start_group: MatchEventGroup
    finish_group: MatchEventGroup


def unix_timestamp_to_utc_date(timestamp: int) -> date:
    """
    Convert Unix timestamp to UTC date.
    """

    return datetime.fromtimestamp(timestamp, tz=timezone.utc).date()


def get_unordered_player_pair(user_id: str, opponent_id: str) -> tuple[str, str]:
    """
    Return a deterministic unordered player pair.
    """

    return tuple(sorted((user_id, opponent_id)))


def clear_match_data(conn: psycopg.Connection) -> None:
    """
    Clear derived match rows before rebuilding matches.

    The table structures are defined in db_schema.sql.
    This function does not drop or recreate any database objects.

    match_players must be truncated before matches because it references matches.
    """

    conn.execute(
        """
        TRUNCATE TABLE
            golf_rival.match_players,
            golf_rival.matches
        RESTART IDENTITY;
        """
    )


def load_match_events(conn: psycopg.Connection) -> list[MatchEvent]:
    """
    Load staged match events in deterministic order.
    """

    rows = conn.execute(
        """
        SELECT
            event_id,
            event_timestamp,
            event_type,
            user_id,
            opponent_id,
            map_id,
            outcome
        FROM golf_rival.match_events
        ORDER BY
            LEAST(user_id, opponent_id),
            GREATEST(user_id, opponent_id),
            map_id,
            event_timestamp,
            CASE
                WHEN event_type = 'match_start' THEN 0
                ELSE 1
            END,
            event_id;
        """
    ).fetchall()

    return [
        MatchEvent(
            event_id=row[0],
            event_timestamp=row[1],
            event_type=row[2],
            user_id=row[3],
            opponent_id=row[4],
            map_id=row[5],
            outcome=float(row[6]) if row[6] is not None else None,
        )
        for row in rows
    ]


def group_match_events(
    match_events: list[MatchEvent],
) -> dict[tuple[str, str, str], list[MatchEventGroup]]:
    """
    Group match events by unordered player pair, map_id, event_type, and timestamp.

    Returns:
        Dictionary where key is:
            (player_1_id, player_2_id, map_id)

        and value is a timestamp-ordered list of start/finish event groups.
    """

    grouped_events: dict[
        tuple[str, str, str, str, int],
        list[MatchEvent],
    ] = {}

    for event in match_events:
        player_1_id, player_2_id = get_unordered_player_pair(
            event.user_id,
            event.opponent_id,
        )

        group_key = (
            player_1_id,
            player_2_id,
            event.map_id,
            event.event_type,
            event.event_timestamp,
        )

        grouped_events.setdefault(group_key, []).append(event)

    groups_by_stream: dict[
        tuple[str, str, str],
        list[MatchEventGroup],
    ] = {}

    for (
        player_1_id,
        player_2_id,
        map_id,
        event_type,
        event_timestamp,
    ), events in grouped_events.items():
        stream_key = (
            player_1_id,
            player_2_id,
            map_id,
        )

        groups_by_stream.setdefault(stream_key, []).append(
            MatchEventGroup(
                player_1_id=player_1_id,
                player_2_id=player_2_id,
                map_id=map_id,
                event_type=event_type,
                event_timestamp=event_timestamp,
                events=sorted(events, key=lambda event: event.event_id),
            )
        )

    for stream_groups in groups_by_stream.values():
        stream_groups.sort(
            key=lambda group: (
                group.event_timestamp,
                0 if group.event_type == "match_start" else 1,
                min(event.event_id for event in group.events),
            )
        )

    return groups_by_stream


def reconstruct_matches(
    groups_by_stream: dict[tuple[str, str, str], list[MatchEventGroup]],
) -> tuple[list[ReconstructedMatch], dict[str, int]]:
    """
    Reconstruct matches from grouped match events.

    Algorithm:
        - For each unordered player pair and map stream:
            - keep unmatched start groups in a stack;
            - when a finish group appears, pair it with the latest unmatched
              start group before it;
            - create one reconstructed match from that start group and finish group.
    """

    reconstructed_matches: list[ReconstructedMatch] = []

    diagnostics = {
        "match_start_events_seen": 0,
        "match_finish_events_seen": 0,
        "start_groups_seen": 0,
        "finish_groups_seen": 0,
        "unmatched_finish_groups": 0,
        "unmatched_finish_events": 0,
        "unmatched_start_groups_remaining": 0,
        "unmatched_start_events_remaining": 0,
        "negative_duration_candidates": 0,
        "two_start_event_groups": 0,
        "two_finish_event_groups": 0,
    }

    for stream_groups in groups_by_stream.values():
        unmatched_start_groups: list[MatchEventGroup] = []

        for group in stream_groups:
            if group.event_type == "match_start":
                diagnostics["start_groups_seen"] += 1
                diagnostics["match_start_events_seen"] += len(group.events)

                if len(group.events) >= 2:
                    diagnostics["two_start_event_groups"] += 1

                unmatched_start_groups.append(group)
                continue

            if group.event_type == "match_finish":
                diagnostics["finish_groups_seen"] += 1
                diagnostics["match_finish_events_seen"] += len(group.events)

                if len(group.events) >= 2:
                    diagnostics["two_finish_event_groups"] += 1

                if not unmatched_start_groups:
                    diagnostics["unmatched_finish_groups"] += 1
                    diagnostics["unmatched_finish_events"] += len(group.events)
                    continue

                start_group = unmatched_start_groups.pop()

                duration_seconds = group.event_timestamp - start_group.event_timestamp

                if duration_seconds < 0:
                    diagnostics["negative_duration_candidates"] += 1
                    continue

                reconstructed_matches.append(
                    ReconstructedMatch(
                        player_1_id=group.player_1_id,
                        player_2_id=group.player_2_id,
                        map_id=group.map_id,
                        match_start_timestamp=start_group.event_timestamp,
                        match_finish_timestamp=group.event_timestamp,
                        duration_seconds=duration_seconds,
                        match_date=unix_timestamp_to_utc_date(group.event_timestamp),
                        start_group=start_group,
                        finish_group=group,
                    )
                )

        diagnostics["unmatched_start_groups_remaining"] += len(unmatched_start_groups)
        diagnostics["unmatched_start_events_remaining"] += sum(
            len(group.events)
            for group in unmatched_start_groups
        )

    return reconstructed_matches, diagnostics


def insert_reconstructed_matches(
    conn: psycopg.Connection,
    reconstructed_matches: list[ReconstructedMatch],
) -> tuple[int, int, dict[str, int]]:
    """
    Insert reconstructed matches and available player outcomes.

    The database stores one representative start_event_id and one representative
    finish_event_id in golf_rival.matches for basic traceability.

    Detailed grouped event usage is not stored in a separate table to keep the
    SQL schema focused on analytical output.
    """

    matches_inserted = 0
    match_players_inserted = 0

    insert_diagnostics = {
        "start_events_grouped_into_matches": 0,
        "finish_events_grouped_into_matches": 0,
        "duplicate_player_outcomes_in_finish_group": 0,
        "inconsistent_two_player_outcome_groups": 0,
    }

    for match in reconstructed_matches:
        representative_start_event_id = min(
            event.event_id
            for event in match.start_group.events
        )

        representative_finish_event_id = min(
            event.event_id
            for event in match.finish_group.events
        )

        match_id = conn.execute(
            """
            INSERT INTO golf_rival.matches (
                player_1_id,
                player_2_id,
                map_id,
                match_start_timestamp,
                match_finish_timestamp,
                duration_seconds,
                match_date,
                start_event_id,
                finish_event_id
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING match_id;
            """,
            (
                match.player_1_id,
                match.player_2_id,
                match.map_id,
                match.match_start_timestamp,
                match.match_finish_timestamp,
                match.duration_seconds,
                match.match_date,
                representative_start_event_id,
                representative_finish_event_id,
            ),
        ).fetchone()[0]

        matches_inserted += 1

        insert_diagnostics["start_events_grouped_into_matches"] += len(
            match.start_group.events
        )
        insert_diagnostics["finish_events_grouped_into_matches"] += len(
            match.finish_group.events
        )

        finish_events_by_user: dict[str, MatchEvent] = {}

        for finish_event in match.finish_group.events:
            if finish_event.user_id in finish_events_by_user:
                insert_diagnostics["duplicate_player_outcomes_in_finish_group"] += 1
                continue

            finish_events_by_user[finish_event.user_id] = finish_event

        if len(finish_events_by_user) == 2:
            outcome_sum = sum(
                event.outcome
                for event in finish_events_by_user.values()
                if event.outcome is not None
            )

            if outcome_sum != 1:
                insert_diagnostics["inconsistent_two_player_outcome_groups"] += 1

        for finish_event in finish_events_by_user.values():
            conn.execute(
                """
                INSERT INTO golf_rival.match_players (
                    match_id,
                    user_id,
                    opponent_id,
                    outcome
                )
                VALUES (%s, %s, %s, %s);
                """,
                (
                    match_id,
                    finish_event.user_id,
                    finish_event.opponent_id,
                    finish_event.outcome,
                ),
            )

            match_players_inserted += 1

    return matches_inserted, match_players_inserted, insert_diagnostics


def get_match_table_counts(conn: psycopg.Connection) -> dict[str, int]:
    """
    Return row counts for derived match tables.
    """

    matches_count = conn.execute(
        """
        SELECT COUNT(*)
        FROM golf_rival.matches;
        """
    ).fetchone()[0]

    match_players_count = conn.execute(
        """
        SELECT COUNT(*)
        FROM golf_rival.match_players;
        """
    ).fetchone()[0]

    matches_with_one_player_result = conn.execute(
        """
        SELECT COUNT(*)
        FROM (
            SELECT
                match_id,
                COUNT(*) AS player_result_count
            FROM golf_rival.match_players
            GROUP BY match_id
        ) x
        WHERE player_result_count = 1;
        """
    ).fetchone()[0]

    matches_with_two_player_results = conn.execute(
        """
        SELECT COUNT(*)
        FROM (
            SELECT
                match_id,
                COUNT(*) AS player_result_count
            FROM golf_rival.match_players
            GROUP BY match_id
        ) x
        WHERE player_result_count = 2;
        """
    ).fetchone()[0]

    return {
        "matches": matches_count,
        "match_players": match_players_count,
        "matches_with_one_player_result": matches_with_one_player_result,
        "matches_with_two_player_results": matches_with_two_player_results,
    }


def get_match_duration_summary(conn: psycopg.Connection) -> dict[str, int | float | None]:
    """
    Return basic match duration statistics.
    """

    row = conn.execute(
        """
        SELECT
            COALESCE(SUM(duration_seconds), 0) AS total_match_duration_seconds,
            MAX(duration_seconds) AS max_match_duration_seconds,
            ROUND(AVG(duration_seconds), 2) AS avg_match_duration_seconds
        FROM golf_rival.matches;
        """
    ).fetchone()

    return {
        "total_match_duration_seconds": row[0],
        "max_match_duration_seconds": row[1],
        "avg_match_duration_seconds": row[2],
    }


def get_matches_by_map_counts(conn: psycopg.Connection) -> dict[str, int]:
    """
    Return reconstructed match counts grouped by map name.
    """

    rows = conn.execute(
        """
        SELECT
            m.map_name,
            COUNT(*) AS match_count
        FROM golf_rival.matches mt
        JOIN golf_rival.maps m
            ON m.map_id = mt.map_id
        GROUP BY m.map_name
        ORDER BY m.map_name;
        """
    ).fetchall()

    return {
        map_name: count
        for map_name, count in rows
    }


def build_match_summary(
    raw_match_events_read: int,
    matches_inserted: int,
    match_players_inserted: int,
    reconstruction_diagnostics: dict[str, int],
    insert_diagnostics: dict[str, int],
    table_counts: dict[str, int],
    duration_summary: dict[str, int | float | None],
    matches_by_map_counts: dict[str, int],
) -> str:
    """
    Build the match reconstruction summary printed in terminal and written to a report.
    """

    lines = [
        "=== MATCH BUILD REPORT ===",
        f"Raw staged match events read: {raw_match_events_read}",
        f"Matches inserted: {matches_inserted}",
        f"Match player rows inserted: {match_players_inserted}",
        "",
        "=== MATCH RECONSTRUCTION DIAGNOSTICS ===",
        f"match_start_events_seen: {reconstruction_diagnostics['match_start_events_seen']}",
        f"match_finish_events_seen: {reconstruction_diagnostics['match_finish_events_seen']}",
        f"start_groups_seen: {reconstruction_diagnostics['start_groups_seen']}",
        f"finish_groups_seen: {reconstruction_diagnostics['finish_groups_seen']}",
        f"two_start_event_groups: {reconstruction_diagnostics['two_start_event_groups']}",
        f"two_finish_event_groups: {reconstruction_diagnostics['two_finish_event_groups']}",
        f"unmatched_finish_groups: {reconstruction_diagnostics['unmatched_finish_groups']}",
        f"unmatched_finish_events: {reconstruction_diagnostics['unmatched_finish_events']}",
        f"unmatched_start_groups_remaining: "
        f"{reconstruction_diagnostics['unmatched_start_groups_remaining']}",
        f"unmatched_start_events_remaining: "
        f"{reconstruction_diagnostics['unmatched_start_events_remaining']}",
        f"negative_duration_candidates: "
        f"{reconstruction_diagnostics['negative_duration_candidates']}",
        "",
        "=== MATCH INSERT DIAGNOSTICS ===",
        f"start_events_grouped_into_matches: "
        f"{insert_diagnostics['start_events_grouped_into_matches']}",
        f"finish_events_grouped_into_matches: "
        f"{insert_diagnostics['finish_events_grouped_into_matches']}",
        f"duplicate_player_outcomes_in_finish_group: "
        f"{insert_diagnostics['duplicate_player_outcomes_in_finish_group']}",
        f"inconsistent_two_player_outcome_groups: "
        f"{insert_diagnostics['inconsistent_two_player_outcome_groups']}",
        "",
        "=== MATCH TABLE COUNTS ===",
        f"matches: {table_counts['matches']}",
        f"match_players: {table_counts['match_players']}",
        f"matches_with_one_player_result: "
        f"{table_counts['matches_with_one_player_result']}",
        f"matches_with_two_player_results: "
        f"{table_counts['matches_with_two_player_results']}",
        "",
        "=== MATCH DURATION SUMMARY ===",
        f"total_match_duration_seconds: "
        f"{duration_summary['total_match_duration_seconds']}",
        f"max_match_duration_seconds: "
        f"{duration_summary['max_match_duration_seconds']}",
        f"avg_match_duration_seconds: "
        f"{duration_summary['avg_match_duration_seconds']}",
        "",
        "=== MATCHES BY MAP ===",
    ]

    for map_name, count in matches_by_map_counts.items():
        lines.append(f"{map_name}: {count}")

    return "\n".join(lines)


def main() -> None:
    """
    Run the match reconstruction step.

    This function is called by:
        - python -m app.build_matches
        - python -m app.run_pipeline
    """

    ensure_output_directories()

    with get_connection() as conn:
        with conn.transaction():
            clear_match_data(conn)

            match_events = load_match_events(conn)
            groups_by_stream = group_match_events(match_events)

            reconstructed_matches, reconstruction_diagnostics = reconstruct_matches(
                groups_by_stream
            )

            (
                matches_inserted,
                match_players_inserted,
                insert_diagnostics,
            ) = insert_reconstructed_matches(
                conn,
                reconstructed_matches,
            )

        table_counts = get_match_table_counts(conn)
        duration_summary = get_match_duration_summary(conn)
        matches_by_map_counts = get_matches_by_map_counts(conn)

    match_summary = build_match_summary(
        raw_match_events_read=len(match_events),
        matches_inserted=matches_inserted,
        match_players_inserted=match_players_inserted,
        reconstruction_diagnostics=reconstruction_diagnostics,
        insert_diagnostics=insert_diagnostics,
        table_counts=table_counts,
        duration_summary=duration_summary,
        matches_by_map_counts=matches_by_map_counts,
    )

    print(match_summary)

    write_text_file(
        MATCH_BUILD_SUMMARY_PATH,
        match_summary,
    )


if __name__ == "__main__":
    main()