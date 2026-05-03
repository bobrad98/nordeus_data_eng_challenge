"""
main.py

FastAPI application for the Golf Rival data API.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated

import psycopg
import plotly.graph_objects as go

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import HTMLResponse

from app.config import VALID_OS_VALUES
from app.queries import (
    get_invalid_country_codes,
    get_last_7_days_match_counts,
    get_map_stats,
    get_user_stats,
    map_exists,
)
from app.utils import get_connection


app = FastAPI(
    title="Golf Rival Data API",
    version="0.1.0",
)


@app.get("/health")
def health_check() -> dict[str, str]:
    """
    Check whether the API is running.
    """

    return {"status": "ok"}

@app.get("/match-count-chart", response_class=HTMLResponse)
def match_count_chart() -> str:
    """
    Return an HTML line chart showing match counts by map over the last 7
    available match dates in the dataset.
    """

    try:
        with get_connection(as_dict=True) as conn:
            rows = get_last_7_days_match_counts(conn)

    except psycopg.Error as error:
        raise HTTPException(
            status_code=500,
            detail="Database error while building match count chart.",
        ) from error

    if not rows:
        raise HTTPException(
            status_code=404,
            detail="No match data available for chart generation.",
        )

    map_names = sorted({row["map_name"] for row in rows})

    figure = go.Figure()

    for map_name in map_names:
        map_rows = [
            row
            for row in rows
            if row["map_name"] == map_name
        ]

        figure.add_trace(go.Scatter(
                x=[row["date"] for row in map_rows],
                y=[row["match_cnt"] for row in map_rows],
                mode="lines+markers",
                name=map_name,
            )
        )

    figure.update_layout(
        title="Match Count by Map Over the Last 7 Available Days",
        xaxis_title="Date",
        yaxis_title="Match Count",
        template="plotly_white",
    )

    return figure.to_html(
        full_html=True,
        include_plotlyjs="cdn",
    )


def validate_os_filter(os_values: list[str] | None) -> None:
    """
    Validate OS query parameter values.
    """

    if os_values is None:
        return

    invalid_values = sorted(set(os_values) - VALID_OS_VALUES)

    if invalid_values:
        raise HTTPException(
            status_code=400,
            detail=(
                "Invalid OS filter value. "
                f"Allowed values are: {sorted(VALID_OS_VALUES)}. "
                f"Invalid values received: {invalid_values}."
            ),
        )


def validate_date_range(date_from: date | None, date_to: date | None) -> None:
    """
    Validate optional date range.
    """

    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=400,
            detail="date_from cannot be later than date_to.",
        )


@app.get("/user-stats")
def user_stats(
    countries: Annotated[
        list[str] | None,
        Query(
            description="Optional list of country codes, for example DEU or USA.",
        ),
    ] = None,
    os: Annotated[
        list[str] | None,
        Query(
            description="Optional list of session operating systems: iOS, Android.",
        ),
    ] = None,
) -> list[dict]:
    """
    Return player statistics.

    Filters:

    - countries: Optional list of country codes. Applies to users.country.
    - os: Optional list of operating systems. Applies to sessions.device_os,
      not users.registration_device_os.
    """

    validate_os_filter(os)

    try:
        with get_connection(as_dict=True) as conn:
            invalid_country_codes = get_invalid_country_codes(
                conn=conn,
                country_codes=countries,
            )

            if invalid_country_codes:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        "Invalid country filter value. "
                        f"Country codes not found: {invalid_country_codes}."
                    ),
                )

            return get_user_stats(
                conn=conn,
                country_codes=countries,
                os_list=os,
            )

    except HTTPException:
        raise

    except psycopg.Error as error:
        raise HTTPException(
            status_code=500,
            detail="Database error while retrieving user statistics.",
        ) from error


@app.get("/map-stats/{map_name}")
def map_stats(map_name: str, date_from: date | None = None, date_to: date | None = None) -> list[dict]:
    """
    Return daily statistics for a selected map.

    - date: date when matches ended.
    - avg_playtime: average match duration on the map on that date.
    - best_player_username: registered player with the highest cumulative win
      ratio on the map up to and including that date.
    - match_cnt: number of matches on the map on that date.

    Optional filters:

    - date_from: lower date boundary in YYYY-MM-DD format.
    - date_to: upper date boundary in YYYY-MM-DD format.
    """

    validate_date_range(
        date_from=date_from,
        date_to=date_to,
    )

    try:
        with get_connection(as_dict=True) as conn:
            if not map_exists(conn, map_name):
                raise HTTPException(
                    status_code=404,
                    detail=f"Map '{map_name}' was not found.",
                )

            map_statistics = get_map_stats(
                conn=conn,
                map_name=map_name,
                date_from=date_from,
                date_to=date_to,
            )

            if not map_statistics:
                raise HTTPException(
                    status_code=404,
                    detail=(
                        f"No statistics found for map '{map_name}' in the selected date range."
                    ),
                )

            return map_statistics

    except HTTPException:
        raise

    except psycopg.Error as error:
        raise HTTPException(
            status_code=500,
            detail="Database error while retrieving map statistics.",
        ) from error