"""
run_pipeline.py

Runs the full data preparation pipeline.
"""

from __future__ import annotations

from app.cleaning import main as run_cleaning
from app.ingest import main as run_ingestion
from app.build_sessions import main as build_sessions
from app.build_matches import main as build_matches


def main() -> None:
    print("=== STEP 1: CLEANING DATA ===")
    run_cleaning()

    print("\n=== STEP 2: INGESTING DATA ===")
    run_ingestion()

    print("\n=== STEP 3: BUILDING SESSIONS ===")
    build_sessions()

    print("\n=== STEP 4: BUILDING MATCHES ===")
    build_matches()

    print("\n=== PIPELINE COMPLETED SUCCESSFULLY ===")


if __name__ == "__main__":
    main()