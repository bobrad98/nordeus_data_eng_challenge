-- db_schema.sql
-- PostgreSQL schema for the Golf Rival data engineering challenge.

CREATE SCHEMA IF NOT EXISTS golf_rival;

/* Maps

 - Stores golf course metadata from maps.jsonl.

 - The raw maps file uses fields named id and name. During ingestion these are loaded as map_id and map_name.
*/

CREATE TABLE IF NOT EXISTS golf_rival.maps (
    map_id text PRIMARY KEY,
    map_name text NOT NULL UNIQUE
);


/* Users

 - Stores valid registration events.

 - One user should have one registration record.
 - If repeated registration events exist for the same user, the ingestion process keeps the first inserted one.
 - Since clean events are ordered by timestamp, this means the earliest registration timestamp is kept.
 */

CREATE TABLE IF NOT EXISTS golf_rival.users (
    user_id text PRIMARY KEY,
    username text NOT NULL,
    country text NOT NULL,
    registration_device_os text NOT NULL,
    registration_timestamp bigint NOT NULL,

    CONSTRAINT chk_users_country_code_length
        CHECK (length(country) BETWEEN 1 AND 3),

    CONSTRAINT chk_users_registration_device_os
        CHECK (registration_device_os IN ('iOS', 'Android')),

    CONSTRAINT chk_users_registration_timestamp_non_negative
        CHECK (registration_timestamp >= 0)
);


/* Session pings

 - Stores valid session_ping events.

 - Session pings are loaded only for users with valid registration records.
 - Sessions are later reconstructed from these rows by ordering pings by user_id, device_os, and timestamp.
 */

CREATE TABLE IF NOT EXISTS golf_rival.session_pings (
    event_id bigint PRIMARY KEY,
    user_id text NOT NULL REFERENCES golf_rival.users,
    ping_timestamp bigint NOT NULL,
    state text NOT NULL,
    device_os text NOT NULL,

    CONSTRAINT chk_session_pings_timestamp_non_negative
        CHECK (ping_timestamp >= 0),

    CONSTRAINT chk_session_pings_state
        CHECK (state IN ('started', 'in_progress', 'ended')),

    CONSTRAINT chk_session_pings_device_os
        CHECK (device_os IN ('iOS', 'Android'))
);

-- Helpful for session reconstruction.
CREATE INDEX IF NOT EXISTS idx_session_pings_user_timestamp
    ON golf_rival.session_pings (user_id, ping_timestamp);

CREATE INDEX IF NOT EXISTS idx_session_pings_user_os_timestamp
    ON golf_rival.session_pings (user_id, device_os, ping_timestamp);


/* Match events

 - Stores valid match_start and match_finish events.

 - Raw match events do not contain an explicit match_id.
 - Matches are later reconstructed using:
     - unordered pair of user_id and opponent_id
     - map_id
     - event type
     - event timestamp

 - Match events are intentionally not foreign-keyed to golf_rival.users, because the task states that match event
 delivery may be partial and unreliable. This preserves structurally valid match evidence even if one player does not
 have a valid registration record.

 - For match_start events, outcome is NULL.
 - For match_finish events, outcome must be 0, 0.5, or 1.
 */

CREATE TABLE IF NOT EXISTS golf_rival.match_events (
    event_id bigint PRIMARY KEY,
    event_timestamp bigint NOT NULL,
    event_type text NOT NULL,
    user_id text NOT NULL,
    opponent_id text NOT NULL,
    map_id text NOT NULL REFERENCES golf_rival.maps (map_id),
    outcome numeric(2, 1),

    CONSTRAINT chk_match_events_timestamp_non_negative
        CHECK (event_timestamp >= 0),

    CONSTRAINT chk_match_events_event_type
        CHECK (event_type IN ('match_start', 'match_finish')),

    CONSTRAINT chk_match_events_players_different
        CHECK (user_id <> opponent_id),

    CONSTRAINT chk_match_events_outcome
        CHECK (
            (event_type = 'match_start' AND outcome IS NULL)
            OR
            (event_type = 'match_finish' AND outcome IN (0, 0.5, 1))
        )
);

-- Helpful for match reconstruction.
CREATE INDEX IF NOT EXISTS idx_match_events_pair_map_timestamp
    ON golf_rival.match_events (
        LEAST(user_id, opponent_id),
        GREATEST(user_id, opponent_id),
        map_id,
        event_timestamp
    );

CREATE INDEX IF NOT EXISTS idx_match_events_type
    ON golf_rival.match_events (event_type);

CREATE INDEX IF NOT EXISTS idx_match_events_map_timestamp
    ON golf_rival.match_events (map_id, event_timestamp);

/* Sessions

 - Derived table reconstructed from session_ping events.

 - A new session starts when:
     - this is the first ping for the user;
     - the gap between consecutive pings is greater than 120 seconds;
     - device_os changes.

 - playtime_seconds is calculated as:
     session_end_timestamp - session_start_timestamp

 - Sessions with only one ping are retained with playtime_seconds = 0.
*/

CREATE TABLE IF NOT EXISTS golf_rival.sessions (
    session_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id text NOT NULL REFERENCES golf_rival.users (user_id),
    device_os text NOT NULL,
    session_start_timestamp bigint NOT NULL,
    session_end_timestamp bigint NOT NULL,
    playtime_seconds integer NOT NULL,

    CONSTRAINT chk_sessions_device_os
        CHECK (device_os IN ('iOS', 'Android')),

    CONSTRAINT chk_sessions_timestamp_order
        CHECK (session_end_timestamp >= session_start_timestamp),

    CONSTRAINT chk_sessions_playtime_non_negative
        CHECK (playtime_seconds >= 0)
);

CREATE INDEX IF NOT EXISTS idx_sessions_user_start
    ON golf_rival.sessions (user_id, session_start_timestamp);

CREATE INDEX IF NOT EXISTS idx_sessions_user_os
    ON golf_rival.sessions (user_id, device_os);


/* Matches

 - Derived table reconstructed from match_start and match_finish events.

 - Raw match events do not contain an explicit match_id.

 - Reconstruction approach:
     - match_start events are grouped by unordered player pair, map_id, event_type, and exact timestamp;
     - match_finish events are grouped by unordered player pair, map_id, event_type, and exact timestamp;
     - each finish group is paired with the latest unmatched preceding start group from the same player-pair/map stream.

 - A valid reconstructed match requires at least one match_start and at least one match_finish across the two
 participating players.

 - start_event_id and finish_event_id store representative source event IDs for basic traceability.
 Detailed grouped-event lineage is reported in the Python build summary rather than stored in an additional SQL table.
*/

CREATE TABLE IF NOT EXISTS golf_rival.matches (
    match_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    player_1_id text NOT NULL,
    player_2_id text NOT NULL,
    map_id text NOT NULL REFERENCES golf_rival.maps (map_id),
    match_start_timestamp bigint NOT NULL,
    match_finish_timestamp bigint NOT NULL,
    duration_seconds integer NOT NULL,
    match_date date NOT NULL,
    start_event_id bigint REFERENCES golf_rival.match_events (event_id),
    finish_event_id bigint REFERENCES golf_rival.match_events (event_id),

    CONSTRAINT chk_matches_players_different
        CHECK (player_1_id <> player_2_id),

    CONSTRAINT chk_matches_timestamp_order
        CHECK (match_finish_timestamp >= match_start_timestamp),

    CONSTRAINT chk_matches_duration_non_negative
        CHECK (duration_seconds >= 0)
);

CREATE INDEX IF NOT EXISTS idx_matches_map_date
    ON golf_rival.matches (map_id, match_date);

CREATE INDEX IF NOT EXISTS idx_matches_players
    ON golf_rival.matches (player_1_id, player_2_id);

CREATE INDEX IF NOT EXISTS idx_matches_finish_timestamp
    ON golf_rival.matches (match_finish_timestamp);

CREATE INDEX IF NOT EXISTS idx_matches_start_event
    ON golf_rival.matches (start_event_id);

CREATE INDEX IF NOT EXISTS idx_matches_finish_event
    ON golf_rival.matches (finish_event_id);


/* Match players

 - Stores player-specific outcomes for reconstructed matches.

 - A reconstructed match can have one or two player outcome rows depending on which match_finish events were available.
*/

CREATE TABLE IF NOT EXISTS golf_rival.match_players (
    match_id bigint NOT NULL REFERENCES golf_rival.matches (match_id) ON DELETE CASCADE,
    user_id text NOT NULL,
    opponent_id text NOT NULL,
    outcome numeric(2, 1) NOT NULL,

    CONSTRAINT pk_match_players
        PRIMARY KEY (match_id, user_id),

    CONSTRAINT chk_match_players_different
        CHECK (user_id <> opponent_id),

    CONSTRAINT chk_match_players_outcome
        CHECK (outcome IN (0, 0.5, 1))
);

CREATE INDEX IF NOT EXISTS idx_match_players_user
    ON golf_rival.match_players (user_id);

CREATE INDEX IF NOT EXISTS idx_match_players_match
    ON golf_rival.match_players (match_id);