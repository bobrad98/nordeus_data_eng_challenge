"""
cleaning.py

Validates, cleans, deduplicates, and exports JSONL data.

Input files:
    - input_data/maps.jsonl
    - input_data/events.jsonl

Output files:
    - output_data/clean_events.jsonl
    - output_data/rejected_events.jsonl
    - output_data/duplicate_events.jsonl
    - reports/cleaning_summary.txt

"""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.config import (
    EVENTS_PATH,
    MAPS_PATH,
    CLEAN_EVENTS_PATH,
    REJECTED_EVENTS_PATH,
    DUPLICATE_EVENTS_PATH,
    CLEANING_SUMMARY_PATH,
    ensure_output_directories,
)
from app.utils import write_jsonl, write_text_file

VALID_EVENT_TYPES = {
    "registration",
    "session_ping",
    "match_start",
    "match_finish",
}

VALID_DEVICE_OS = {
    "iOS",
    "Android",
}

VALID_SESSION_STATES = {
    "started",
    "in_progress",
    "ended",
}

VALID_OUTCOMES = {
    0,
    0.5,
    1,
}


@dataclass
class ValidationResult:
    """
    Represents the result of validating one JSON object.
    """

    is_valid: bool
    reason: str | None = None


@dataclass
class RejectedRecord:
    """
    Stores rejected input together with the reason why it was rejected.
    """

    reason: str
    raw_record: Any


def parse_jsonl_line(line: str) -> tuple[dict[str, Any] | None, str | None]:
    """
    Safely parse one JSONL line.

    Returns:
        - parsed JSON object, or None if parsing failed
        - rejection reason, or None if parsing succeeded
    """

    line = line.strip()

    if not line:
        return None, "line is empty"

    try:
        parsed = json.loads(line)
    except json.JSONDecodeError:
        return None, "line is not valid JSON"

    if not isinstance(parsed, dict):
        return None, "line is valid JSON, but not a JSON object"

    return parsed, None


def is_non_empty_string(value: Any) -> bool:
    """
    Check whether a value is a non-empty string after trimming whitespace.
    """

    return isinstance(value, str) and value.strip() != ""


def normalize_map_record(record: dict[str, Any]) -> dict[str, str]:
    """
    Normalize map records from maps.jsonl.

    The input file uses:
        - id
        - name

    The rest of the program uses:
        - map_id
        - map_name
    """

    map_id = record.get("id")
    map_name = record.get("name")

    return {
        "map_id": map_id.strip() if isinstance(map_id, str) else map_id,
        "map_name": map_name.strip() if isinstance(map_name, str) else map_name,
    }


def validate_map_record(record: dict[str, Any]) -> ValidationResult:
    """
    Validate one record from maps.jsonl.

    Required input fields:
        - id: non-empty string
        - name: non-empty string

    These fields are normalized to map_id and map_name for internal use.
    """

    normalized = normalize_map_record(record)

    if not is_non_empty_string(normalized.get("map_id")):
        return ValidationResult(False, "map id is missing or empty")

    if not is_non_empty_string(normalized.get("map_name")):
        return ValidationResult(False, "map name is missing or empty")

    return ValidationResult(True)


def load_valid_map_ids(maps_path: Path) -> tuple[set[str], list[RejectedRecord]]:
    """
    Load valid map IDs from maps.jsonl.

    Invalid map records are returned for logging/debugging.
    """

    valid_map_ids: set[str] = set()
    rejected_records: list[RejectedRecord] = []

    with open(maps_path, "r", encoding="utf-8") as maps_file:
        for line in maps_file:
            parsed, parse_error = parse_jsonl_line(line)

            if parse_error is not None:
                rejected_records.append(
                    RejectedRecord(
                        reason=parse_error,
                        raw_record=line,
                    )
                )
                continue

            assert parsed is not None

            validation = validate_map_record(parsed)

            if not validation.is_valid:
                rejected_records.append(
                    RejectedRecord(
                        reason=validation.reason or "invalid map record",
                        raw_record=parsed,
                    )
                )
                continue

            normalized_map = normalize_map_record(parsed)
            valid_map_ids.add(normalized_map["map_id"])

    return valid_map_ids, rejected_records


def validate_base_event(event: dict[str, Any]) -> ValidationResult:
    """
    Validate fields common to all event types.

    Required fields:
        - id: integer
        - timestamp: non-negative integer Unix timestamp
        - event_type: supported event type
        - user_id: non-empty string
        - event_data: JSON object / dictionary
    """

    if not isinstance(event.get("id"), int):
        return ValidationResult(False, "event id is missing or not an integer")

    if not isinstance(event.get("timestamp"), int):
        return ValidationResult(False, "timestamp is missing or not an integer")

    if event["timestamp"] < 0:
        return ValidationResult(False, "timestamp is negative")

    if event.get("event_type") not in VALID_EVENT_TYPES:
        return ValidationResult(False, "event_type is missing or unsupported")

    if not is_non_empty_string(event.get("user_id")):
        return ValidationResult(False, "user_id is missing or empty")

    if not isinstance(event.get("event_data"), dict):
        return ValidationResult(False, "event_data is missing or not a JSON object")

    return ValidationResult(True)


def validate_registration(event_data: dict[str, Any]) -> ValidationResult:
    """
    Validate event_data for registration events.

    Required fields:
        - country: non-empty string, maximum 3 characters
        - device_os: "iOS" or "Android"
        - username: non-empty string, maximum 50 characters
    """

    if "country" not in event_data:
        return ValidationResult(False, "registration country is missing")

    country = event_data.get("country")

    if not is_non_empty_string(country):
        return ValidationResult(False, "registration country is empty or invalid")

    if len(country.strip()) > 3:
        return ValidationResult(False, "registration country code is too long")

    if "device_os" not in event_data:
        return ValidationResult(False, "registration device_os is missing")

    device_os = event_data.get("device_os")

    if device_os not in VALID_DEVICE_OS:
        return ValidationResult(False, "registration device_os is invalid")

    if "username" not in event_data:
        return ValidationResult(False, "registration username is missing")

    username = event_data.get("username")

    if not is_non_empty_string(username):
        return ValidationResult(False, "registration username is empty or invalid")

    if len(username.strip()) > 50:
        return ValidationResult(False, "registration username is too long")

    return ValidationResult(True)


def validate_session_ping(event_data: dict[str, Any]) -> ValidationResult:
    """
    Validate event_data for session_ping events.

    Required fields:
        - state: "started", "in_progress", or "ended"
        - device_os: "iOS" or "Android"
    """

    if "state" not in event_data:
        return ValidationResult(False, "session_ping state is missing")

    state = event_data.get("state")

    if state not in VALID_SESSION_STATES:
        return ValidationResult(False, "session_ping state is invalid")

    if "device_os" not in event_data:
        return ValidationResult(False, "session_ping device_os is missing")

    device_os = event_data.get("device_os")

    if device_os not in VALID_DEVICE_OS:
        return ValidationResult(False, "session_ping device_os is invalid")

    return ValidationResult(True)


def validate_match_start(event: dict[str, Any], valid_map_ids: set[str]) -> ValidationResult:
    """
    Validate event_data for match_start events.

    Required fields:
        - map_id: non-empty string and known in maps.jsonl
        - opponent_id: non-empty string

    Common-sense checks:
        - user_id cannot be equal to opponent_id
    """

    event_data = event["event_data"]

    if "map_id" not in event_data:
        return ValidationResult(False, "match_start map_id is missing")

    map_id = event_data.get("map_id")

    if not is_non_empty_string(map_id):
        return ValidationResult(False, "match_start map_id is empty or invalid")

    if map_id.strip() not in valid_map_ids:
        return ValidationResult(False, "match_start map_id does not exist in maps")

    if "opponent_id" not in event_data:
        return ValidationResult(False, "match_start opponent_id is missing")

    opponent_id = event_data.get("opponent_id")
    user_id = event["user_id"]

    if not is_non_empty_string(opponent_id):
        return ValidationResult(False, "match_start opponent_id is empty or invalid")

    if opponent_id.strip() == user_id.strip():
        return ValidationResult(False, "match_start user_id equals opponent_id")

    return ValidationResult(True)


def validate_match_finish(event: dict[str, Any], valid_map_ids: set[str]) -> ValidationResult:
    """
    Validate event_data for match_finish events.

    Required fields:
        - map_id: non-empty string and known in maps.jsonl
        - opponent_id: non-empty string
        - outcome: 1, 0.5, or 0

    Common-sense checks:
        - user_id cannot be equal to opponent_id
    """

    event_data = event["event_data"]

    if "map_id" not in event_data:
        return ValidationResult(False, "match_finish map_id is missing")

    map_id = event_data.get("map_id")

    if not is_non_empty_string(map_id):
        return ValidationResult(False, "match_finish map_id is empty or invalid")

    if map_id.strip() not in valid_map_ids:
        return ValidationResult(False, "match_finish map_id does not exist in maps")

    if "opponent_id" not in event_data:
        return ValidationResult(False, "match_finish opponent_id is missing")

    opponent_id = event_data.get("opponent_id")
    user_id = event["user_id"]

    if not is_non_empty_string(opponent_id):
        return ValidationResult(False, "match_finish opponent_id is empty or invalid")

    if opponent_id.strip() == user_id.strip():
        return ValidationResult(False, "match_finish user_id equals opponent_id")

    if "outcome" not in event_data:
        return ValidationResult(False, "match_finish outcome is missing")

    outcome = event_data.get("outcome")

    if outcome not in VALID_OUTCOMES:
        return ValidationResult(False, "match_finish outcome is invalid")

    return ValidationResult(True)


def validate_event(event: dict[str, Any], valid_map_ids: set[str]) -> ValidationResult:
    """
    Validate one event from events.jsonl.

    Validation is done in two stages:
        1. Validate common/base event fields.
        2. Validate event_data depending on event_type.
    """

    base_validation = validate_base_event(event)

    if not base_validation.is_valid:
        return base_validation

    event_type = event["event_type"]

    if event_type == "registration":
        return validate_registration(event["event_data"])

    if event_type == "session_ping":
        return validate_session_ping(event["event_data"])

    if event_type == "match_start":
        return validate_match_start(event, valid_map_ids)

    if event_type == "match_finish":
        return validate_match_finish(event, valid_map_ids)

    return ValidationResult(False, "unknown event_type")


def normalize_event(event: dict[str, Any]) -> dict[str, Any]:
    """
    Normalize simple string fields after validation.

    This avoids storing values with accidental leading/trailing spaces.
    """

    normalized = dict(event)
    normalized["user_id"] = normalized["user_id"].strip()

    event_data = dict(normalized["event_data"])

    for key in (
        "country",
        "device_os",
        "username",
        "state",
        "map_id",
        "opponent_id",
    ):
        if key in event_data and isinstance(event_data[key], str):
            event_data[key] = event_data[key].strip()

    normalized["event_data"] = event_data

    return normalized


def read_and_clean_events(events_path: Path, valid_map_ids: set[str]
                          ) -> tuple[list[dict[str, Any]],list[RejectedRecord], list[dict[str, Any]]]:
    """
    Read events.jsonl, validate events, reject invalid records, and deduplicate.

    Deduplication assumption:
        Events are considered duplicates if they have the same event id.
        If duplicate event ids exist, the event with the earliest timestamp is kept.
    """

    valid_events_by_id: dict[int, dict[str, Any]] = {}
    rejected_records: list[RejectedRecord] = []
    duplicate_records: list[dict[str, Any]] = []

    with open(events_path, "r", encoding="utf-8") as events_file:
        for line in events_file:
            parsed, parse_error = parse_jsonl_line(line)

            if parse_error is not None:
                rejected_records.append(
                    RejectedRecord(
                        reason=parse_error,
                        raw_record=line,
                    )
                )
                continue

            assert parsed is not None

            validation = validate_event(parsed, valid_map_ids)

            if not validation.is_valid:
                rejected_records.append(
                    RejectedRecord(
                        reason=validation.reason or "invalid event",
                        raw_record=parsed,
                    )
                )
                continue

            normalized_event = normalize_event(parsed)
            event_id = normalized_event["id"]

            existing_event = valid_events_by_id.get(event_id)

            if existing_event is None:
                valid_events_by_id[event_id] = normalized_event
                continue

            if normalized_event["timestamp"] < existing_event["timestamp"]:
                duplicate_records.append(
                    {
                        "reason": "duplicate event id; replaced by earlier event",
                        "kept_record": normalized_event,
                        "discarded_record": existing_event,
                    }
                )
                valid_events_by_id[event_id] = normalized_event
            else:
                duplicate_records.append(
                    {
                        "reason": "duplicate event id; discarded because existing event is earlier",
                        "kept_record": existing_event,
                        "discarded_record": normalized_event,
                    }
                )

    clean_events = list(valid_events_by_id.values())

    clean_events.sort(
        key=lambda event: (
            event["timestamp"],
            event["id"],
        )
    )

    return clean_events, rejected_records, duplicate_records


def summarize_rejections(rejected_records: list[RejectedRecord]) -> dict[str, int]:
    """
    Count rejected records by rejection reason.
    """

    summary: dict[str, int] = {}

    for record in rejected_records:
        summary[record.reason] = summary.get(record.reason, 0) + 1

    return summary


def rejected_records_to_jsonl_format(rejected_records: list[RejectedRecord]) -> list[dict[str, Any]]:
    """
    Convert rejected records into dictionaries that can be written as JSONL.
    """

    return [
        {
            "reason": record.reason,
            "raw_record": record.raw_record,
        }
        for record in rejected_records
    ]



def build_cleaning_summary(
    valid_map_ids: set[str],
    rejected_maps: list[RejectedRecord],
    clean_events: list[dict[str, Any]],
    rejected_events: list[RejectedRecord],
    duplicate_events: list[dict[str, Any]]) -> str:
    """
    Build the cleaning summary printed in the terminal and written to a report.
    """

    lines = ["=== MAP CLEANING REPORT ===",
             f"Valid map ids loaded: {len(valid_map_ids)}",
             f"Rejected map records: {len(rejected_maps)}",
             f"Valid map ids: {sorted(valid_map_ids)}",
             "",
             "=== EVENT CLEANING REPORT ===", f"Clean events kept: {len(clean_events)}",
             f"Rejected events: {len(rejected_events)}",
             f"Duplicate events discarded: {len(duplicate_events)}",
             "",
             "=== CLEAN EVENT TYPE COUNTS ==="]

    clean_event_type_counts = Counter(event["event_type"] for event in clean_events)

    for event_type in [
        "registration",
        "session_ping",
        "match_start",
        "match_finish",
    ]:
        lines.append(f"{event_type}: {clean_event_type_counts.get(event_type, 0)}")

    lines.append("")
    lines.append("=== REJECTION SUMMARY ===")

    rejection_summary = summarize_rejections(rejected_events)

    for reason, count in sorted(rejection_summary.items()):
        lines.append(f"{reason}: {count}")

    return "\n".join(lines)


def main() -> None:
    """
    Run the full cleaning step.

    This function is called by:
        - python -m app.cleaning
        - python -m app.run_pipeline
    """

    ensure_output_directories()

    valid_map_ids, rejected_maps = load_valid_map_ids(MAPS_PATH)

    clean_events, rejected_events, duplicate_events = read_and_clean_events(
        events_path=EVENTS_PATH,
        valid_map_ids=valid_map_ids,
    )

    cleaning_summary = build_cleaning_summary(
        valid_map_ids=valid_map_ids,
        rejected_maps=rejected_maps,
        clean_events=clean_events,
        rejected_events=rejected_events,
        duplicate_events=duplicate_events,
    )

    print(cleaning_summary)

    write_text_file(CLEANING_SUMMARY_PATH, cleaning_summary)

    write_jsonl(CLEAN_EVENTS_PATH, clean_events)

    write_jsonl(
        REJECTED_EVENTS_PATH,
        rejected_records_to_jsonl_format(rejected_events),
    )

    write_jsonl(
        DUPLICATE_EVENTS_PATH,
        duplicate_events,
    )


if __name__ == "__main__":
    main()