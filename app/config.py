"""
config.py

Central configuration for paths and database connection settings.

The project expects raw input files in input_data/.
Generated intermediate files are written to output_data/.
Human-readable reports are written to reports/.

Database URL is read from the DB_URL environment variable when available.
A local fallback is provided for development.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[1]

load_dotenv(PROJECT_ROOT / ".env")

INPUT_DATA_DIR = PROJECT_ROOT / "input_data"
OUTPUT_DATA_DIR = PROJECT_ROOT / "output_data"
REPORTS_DIR = PROJECT_ROOT / "reports"

APP_DIR = PROJECT_ROOT / "app"

EVENTS_PATH = INPUT_DATA_DIR / "events.jsonl"
MAPS_PATH = INPUT_DATA_DIR / "maps.jsonl"

CLEAN_EVENTS_PATH = OUTPUT_DATA_DIR / "clean_events.jsonl"
REJECTED_EVENTS_PATH = OUTPUT_DATA_DIR / "rejected_events.jsonl"
DUPLICATE_EVENTS_PATH = OUTPUT_DATA_DIR / "duplicate_events.jsonl"

CLEANING_SUMMARY_PATH = REPORTS_DIR / "cleaning_summary.txt"
INGESTION_SUMMARY_PATH = REPORTS_DIR / "ingestion_summary.txt"
SESSION_BUILD_SUMMARY_PATH = REPORTS_DIR / "session_build_summary.txt"
MATCH_BUILD_SUMMARY_PATH = REPORTS_DIR / "match_build_summary.txt"

SCHEMA_PATH = APP_DIR / "db_schema.sql"

VALID_OS_VALUES = {"iOS", "Android"}

DB_URL = os.getenv("DB_URL")

if DB_URL is None:
    raise RuntimeError(
        "DB_URL is not set. Create a .env file in the project root or set DB_URL as an environment variable."
    )

def ensure_output_directories() -> None:
    """
    Create generated-output directories if they do not already exist.
    """

    OUTPUT_DATA_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)