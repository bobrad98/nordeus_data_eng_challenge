"""
utils.py

Reusable helper functions used across the data pipeline and API.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app.config import DB_URL


def write_text_file(path: Path, content: str) -> None:
    """
    Write text content to a file.
    """

    with open(path, "w", encoding="utf-8") as output_file:
        output_file.write(content)
        output_file.write("\n")


def write_jsonl(path: Path, records: list[Any]) -> None:
    """
    Write records to a JSONL file.
    """

    with open(path, "w", encoding="utf-8") as output_file:
        for record in records:
            output_file.write(json.dumps(record, ensure_ascii=False))
            output_file.write("\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    """
    Read a valid JSONL file into a list of dictionaries.

    Detailed validation is handled in the cleaning stage.
    """

    records: list[dict[str, Any]] = []

    with open(path, "r", encoding="utf-8") as input_file:
        for line in input_file:
            records.append(json.loads(line))

    return records

def get_connection(*, as_dict: bool = False) -> psycopg.Connection:
    """
    Open a PostgreSQL connection.

    Args:
        as_dict:
            If True, query rows are returned as dictionary-like rows.
            This is useful for API responses.

            If False, query rows are returned as tuples.
            This is useful for pipeline scripts that use row[0], row[1], etc.
    """

    if as_dict:
        return psycopg.connect(
            DB_URL,
            row_factory=dict_row,
        )

    return psycopg.connect(DB_URL)