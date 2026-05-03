"""
queries.py

SQL queries used by the API layer.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import psycopg

def map_exists(conn: psycopg.Connection,map_name: str) -> bool:
    """
    Check whether a map exists.
    """

    row = conn.execute(
        """
        SELECT EXISTS (
            SELECT 1
            FROM golf_rival.maps
            WHERE map_name = %(map_name)s
        );
        """,
        {
            "map_name": map_name,
        },
    ).fetchone()

    return bool(row["exists"] if isinstance(row, dict) else row[0])

def get_invalid_country_codes(conn: psycopg.Connection, country_codes: list[str] | None) -> list[str]:
    """
    Return requested country codes that do not exist in golf_rival.users.
    """

    if not country_codes:
        return []

    rows = conn.execute(
        """
        SELECT requested.country_code
        FROM unnest(%(country_codes)s::text[]) AS requested(country_code)
        LEFT JOIN (
            SELECT DISTINCT country
            FROM golf_rival.users
        ) existing_countries
            ON existing_countries.country = requested.country_code
        WHERE existing_countries.country IS NULL
        ORDER BY requested.country_code;
        """,
        {
            "country_codes": country_codes,
        },
    ).fetchall()

    return [row["country_code"] for row in rows]

USER_STATS_QUERY = """
WITH filtered_users AS (
    SELECT
        u.user_id,
        u.username,
        u.country,
        u.registration_timestamp
    FROM golf_rival.users u
    WHERE
        (%(country_codes)s::text[] IS NULL OR u.country = ANY(%(country_codes)s::text[]))
),
filtered_sessions AS (
    SELECT
        s.session_id,
        s.user_id,
        s.device_os,
        s.session_start_timestamp,
        s.session_end_timestamp,
        s.playtime_seconds
    FROM golf_rival.sessions s
    JOIN filtered_users u
        ON u.user_id = s.user_id
    WHERE
        (%(os_list)s::text[] IS NULL OR s.device_os = ANY(%(os_list)s::text[]))
),
session_summary AS (
    SELECT
        fs.user_id,
        COUNT(*) AS session_count,
        COALESCE(SUM(fs.playtime_seconds), 0) AS total_playtime
    FROM filtered_sessions fs
    GROUP BY fs.user_id
),
matches_in_filtered_sessions AS (
    SELECT
        mp.user_id,
        mt.match_id,
        mt.map_id,
        mp.outcome
    FROM golf_rival.match_players mp
    JOIN golf_rival.matches mt
        ON mt.match_id = mp.match_id
    JOIN filtered_sessions fs
        ON fs.user_id = mp.user_id
       AND mt.match_finish_timestamp BETWEEN fs.session_start_timestamp
                                         AND fs.session_end_timestamp
),
user_match_summary AS (
    SELECT
        mifs.user_id,
        COUNT(DISTINCT mifs.match_id) AS match_count,
        COUNT(*) FILTER (WHERE mifs.outcome = 1) AS win_count,
        CASE
            WHEN COUNT(*) = 0 THEN 0
            ELSE ROUND(COUNT(*) FILTER (WHERE mifs.outcome = 1)::numeric / COUNT(*), 2)
        END AS total_win_ratio
    FROM matches_in_filtered_sessions mifs
    GROUP BY mifs.user_id
),
map_win_ratios AS (
    SELECT
        mifs.user_id,
        m.map_name,
        COUNT(*) AS matches_on_map,
        COUNT(*) FILTER (WHERE mifs.outcome = 1) AS wins_on_map,
        CASE
            WHEN COUNT(*) = 0 THEN 0
            ELSE ROUND(COUNT(*) FILTER (WHERE mifs.outcome = 1)::numeric / COUNT(*), 2)
        END AS map_win_ratio
    FROM matches_in_filtered_sessions mifs
    JOIN golf_rival.maps m
        ON m.map_id = mifs.map_id
    GROUP BY
        mifs.user_id,
        m.map_name
),
favorite_maps AS (
    SELECT
        user_id,
        map_name AS fav_map,
        map_win_ratio AS fav_map_win_ratio
    FROM (
        SELECT
            mwr.*,
            RANK() OVER (PARTITION BY mwr.user_id ORDER BY
                    mwr.map_win_ratio DESC,
                    mwr.matches_on_map DESC,
                    mwr.map_name ASC
            ) AS map_rank
        FROM map_win_ratios mwr
    ) ranked_maps
    WHERE map_rank = 1
)
SELECT
    u.username,
    u.country,
    fm.fav_map,
    COALESCE(fm.fav_map_win_ratio, 0) AS fav_map_win_ratio,
    COALESCE(ss.total_playtime, 0) AS total_playtime,
    COALESCE(ums.total_win_ratio, 0) AS total_win_ratio,
    CASE
        WHEN COALESCE(ss.session_count, 0) = 0 THEN 0
        ELSE ROUND(COALESCE(ums.match_count, 0)::NUMERIC / ss.session_count, 2)
    END AS avg_matches_per_session,
    to_timestamp(u.registration_timestamp)::date AS registration_date
FROM filtered_users u
LEFT JOIN session_summary ss
    ON ss.user_id = u.user_id
LEFT JOIN user_match_summary ums
    ON ums.user_id = u.user_id
LEFT JOIN favorite_maps fm
    ON fm.user_id = u.user_id
ORDER BY
    COALESCE(ss.total_playtime, 0) DESC,
    u.username ASC;
"""

def get_user_stats(conn: psycopg.Connection, country_codes: list[str] | None = None, os_list: list[str] | None = None,
                   ) -> list[dict[str, Any]]:
    """
    Return user statistics with optional country and session-OS filters.
    """

    rows = conn.execute(
        USER_STATS_QUERY,
        {
            "country_codes": country_codes,
            "os_list": os_list,
        },
    ).fetchall()

    return [dict(row) for row in rows]

MAP_STATS_QUERY = """
WITH selected_map AS (
    SELECT
        map_id,
        map_name
    FROM golf_rival.maps
    WHERE map_name = %(map_name)s
),
daily_map_matches AS (
    SELECT
        mt.match_id,
        mt.map_id,
        mt.match_date,
        mt.duration_seconds
    FROM golf_rival.matches mt
    JOIN selected_map sm
        ON sm.map_id = mt.map_id
    WHERE
        (%(date_from)s::date IS NULL OR mt.match_date >= %(date_from)s::date)
        AND (%(date_to)s::date IS NULL OR mt.match_date <= %(date_to)s::date)
),
daily_map_stats AS (
    SELECT
        dmm.match_date AS date,
        ROUND(AVG(dmm.duration_seconds), 2) AS avg_playtime,
        COUNT(*) AS match_cnt
    FROM daily_map_matches dmm
    GROUP BY dmm.match_date
),
output_dates AS (
    SELECT date
    FROM daily_map_stats
),
cumulative_player_stats AS (
    SELECT
        od.date,
        mp.user_id,
        COUNT(*) AS cumulative_matches,
        COUNT(*) FILTER (WHERE mp.outcome = 1) AS cumulative_wins,
        ROUND(
            COUNT(*) FILTER (WHERE mp.outcome = 1)::numeric / COUNT(*), 2) AS cumulative_win_ratio
    FROM output_dates od
    JOIN golf_rival.matches mt
        ON mt.match_date <= od.date
    JOIN selected_map sm
        ON sm.map_id = mt.map_id
    JOIN golf_rival.match_players mp
        ON mp.match_id = mt.match_id
    JOIN golf_rival.users u
        ON u.user_id = mp.user_id
    GROUP BY
        od.date,
        mp.user_id
),
best_players AS (
    SELECT
        date,
        user_id,
        cumulative_win_ratio
    FROM (
        SELECT
            cps.*,
            RANK() OVER (
                PARTITION BY cps.date
                ORDER BY
                    cps.cumulative_win_ratio DESC,
                    cps.cumulative_matches DESC,
                    cps.cumulative_wins DESC,
                    cps.user_id ASC
            ) AS player_rank
        FROM cumulative_player_stats cps
    ) ranked_players
    WHERE player_rank = 1
)
SELECT
    dms.date,
    dms.avg_playtime,
    u.username AS best_player_username,
    dms.match_cnt
FROM daily_map_stats dms
LEFT JOIN best_players bp
    ON bp.date = dms.date
LEFT JOIN golf_rival.users u
    ON u.user_id = bp.user_id
ORDER BY dms.date DESC;
"""

def get_map_stats(conn: psycopg.Connection, map_name: str, date_from: date | None = None, date_to: date | None = None,
                  ) -> list[dict[str, Any]]:
    """
    Return daily map statistics for one map.

    Args:
        conn:
            Open PostgreSQL connection.
        map_name:
            Name of the map from golf_rival.maps.map_name.
        date_from:
            Optional lower date boundary. If None, the lower side is unbounded.
        date_to:
            Optional upper date boundary. If None, the upper side is unbounded.
    """

    rows = conn.execute(
        MAP_STATS_QUERY,
        {
            "map_name": map_name,
            "date_from": date_from,
            "date_to": date_to,
        },
    ).fetchall()

    return [dict(row) for row in rows]

LAST_7_DAYS_MATCH_COUNTS_QUERY = """
WITH last_7_dates AS (
    SELECT generate_series(
        (
            SELECT MAX(match_date)
            FROM golf_rival.matches
        ) - INTERVAL '6 days',
        (
            SELECT MAX(match_date)
            FROM golf_rival.matches
        ),
        INTERVAL '1 day'
    )::date AS date
),
map_date_grid AS (
    SELECT
        m.map_id,
        m.map_name,
        d.date
    FROM golf_rival.maps m
    CROSS JOIN last_7_dates d
),
daily_match_counts AS (
    SELECT
        mt.map_id,
        mt.match_date AS date,
        COUNT(*) AS match_cnt
    FROM golf_rival.matches mt
    WHERE mt.match_date BETWEEN
        (
            SELECT MIN(date)
            FROM last_7_dates
        )
        AND
        (
            SELECT MAX(date)
            FROM last_7_dates
        )
    GROUP BY
        mt.map_id,
        mt.match_date
)
SELECT
    mdg.date,
    mdg.map_name,
    COALESCE(dmc.match_cnt, 0) AS match_cnt
FROM map_date_grid mdg
LEFT JOIN daily_match_counts dmc
    ON dmc.map_id = mdg.map_id
   AND dmc.date = mdg.date
ORDER BY
    mdg.date,
    mdg.map_name;
"""


def get_last_7_days_match_counts(conn: psycopg.Connection) -> list[dict[str, Any]]:
    """
    Return daily match counts for all maps over the last 7 available match dates.

    The last day is based on MAX(match_date) in golf_rival.matches, not the
    current system date. This makes the chart useful for static challenge data.
    """

    rows = conn.execute(LAST_7_DAYS_MATCH_COUNTS_QUERY).fetchall()

    return [dict(row) for row in rows]