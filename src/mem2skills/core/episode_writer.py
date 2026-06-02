"""Bridge from v0.1 session/message/tool_use rows to v0.2 episodes table.

After extraction lands rows in `sessions` / `messages` / `tool_uses`, this module
walks those tables, segments each session into goal-bounded EpisodeBundles via
`segment_session`, and upserts them into `episodes`. Stage 2 (`m2s abstract`)
reads from that table.
"""

from __future__ import annotations

import json
import sqlite3
from typing import List, Optional

from mem2skills.core.episode import EpisodeBundle
from mem2skills.core.segmenter import SessionEvent, segment_session
from mem2skills.privacy.redactor import Redactor


def _redact_value(value, redactor: Redactor):
    """Redact a single tool-arg value (str → anonymize path + redact secrets)."""
    if isinstance(value, str):
        return redactor.redact(redactor.anonymize_path(value))
    if isinstance(value, list):
        return [_redact_value(v, redactor) for v in value]
    if isinstance(value, dict):
        return {k: _redact_value(v, redactor) for k, v in value.items()}
    return value


def _redact_bundle(bundle: EpisodeBundle, redactor: Redactor) -> EpisodeBundle:
    """Redact PII from an EpisodeBundle before it is persisted.

    Two passes: first anonymize every path-bearing arg so the redactor learns
    usernames into its cache, then scrub free-text fields (output/error) where
    that username appears (e.g. `ls -la` owner/group columns).
    """
    # Pass 1 — args (also teaches the redactor the username via paths).
    for tc in bundle.tool_calls:
        tc.args = {k: _redact_value(v, redactor) for k, v in (tc.args or {}).items()}
    # Pass 2 — free-text fields now that usernames are known.
    for tc in bundle.tool_calls:
        if tc.output_excerpt:
            tc.output_excerpt = redactor.redact(redactor.anonymize_path(tc.output_excerpt))
        if tc.error:
            tc.error = redactor.redact(redactor.anonymize_path(tc.error))
    # Intent / outcome are free text harvested from user/assistant messages.
    bundle.task_intent = redactor.redact(redactor.anonymize_path(bundle.task_intent)) or ""
    bundle.observable_outcome = (
        redactor.redact(redactor.anonymize_path(bundle.observable_outcome)) or ""
    )
    return bundle


def _events_for_session(conn: sqlite3.Connection, session_id: str) -> List[SessionEvent]:
    """Build an ordered SessionEvent stream for one session.

    Each message becomes one user/assistant event; each tool_use becomes a
    tool_use + tool_result pair. Seqs are spaced so the natural ordering is
    preserved without colliding.
    """
    events: List[SessionEvent] = []

    msg_rows = conn.execute(
        """
        SELECT message_id, role, content, seq, timestamp
        FROM messages
        WHERE session_id = ?
        ORDER BY COALESCE(seq, message_id)
        """,
        (session_id,),
    ).fetchall()

    msg_seq: dict[int, int] = {}
    for i, (mid, role, content, _seq, ts) in enumerate(msg_rows):
        base = (i + 1) * 1000
        msg_seq[mid] = base
        kind = role if role in ("user", "assistant") else "assistant"
        events.append(
            SessionEvent(
                seq=base,
                kind=kind,
                role=role,
                content=content,
                timestamp=ts,
            )
        )

    tool_rows = conn.execute(
        """
        SELECT message_id, tool_name, input_params, output, success, timestamp
        FROM tool_uses
        WHERE session_id = ?
        ORDER BY message_id, rowid
        """,
        (session_id,),
    ).fetchall()

    counter: dict[int, int] = {}
    for mid, tool_name, input_params, output, success, ts in tool_rows:
        base = msg_seq.get(mid, mid * 1000)
        n = counter.get(mid, 0)
        counter[mid] = n + 1
        use_seq = base + 1 + 2 * n
        res_seq = use_seq + 1
        try:
            args = json.loads(input_params) if input_params else {}
            if not isinstance(args, dict):
                args = {"_raw": args}
        except json.JSONDecodeError:
            args = {"_raw": input_params or ""}
        events.append(
            SessionEvent(
                seq=use_seq,
                kind="tool_use",
                tool_name=tool_name,
                tool_args=args,
                timestamp=ts,
            )
        )
        events.append(
            SessionEvent(
                seq=res_seq,
                kind="tool_result",
                output=output,
                exit_code=0 if success else 1,
                error=None if success else (output or "")[:500],
                timestamp=ts,
            )
        )
    return events


def build_episodes(
    conn: sqlite3.Connection,
    *,
    min_tool_calls: int = 3,
    redactor: Optional[Redactor] = None,
) -> dict[str, int]:
    """Segment every session in the DB into episodes; upsert into `episodes`.

    Each bundle is redacted before persistence so no PII (home paths,
    usernames, project roots, secrets) reaches `episodes.bundle_json` or any
    downstream compiled artefact. A default Redactor is used when none is given.

    Returns counts: {sessions_seen, episodes_written}.
    """
    if redactor is None:
        redactor = Redactor()
    sessions = conn.execute(
        "SELECT session_id, project_name FROM sessions"
    ).fetchall()

    seen = 0
    written = 0
    for session_id, project_name in sessions:
        seen += 1
        events = _events_for_session(conn, session_id)
        if not events:
            continue
        bundles = segment_session(
            session_id=session_id,
            project_name=project_name or "",
            events=events,
            min_tool_calls=min_tool_calls,
        )
        for b in bundles:
            b = _redact_bundle(b, redactor)
            conn.execute(
                """
                INSERT OR REPLACE INTO episodes
                    (episode_id, session_id, project_name, task_intent,
                     observable_outcome, success_signal, tool_call_count,
                     bundle_json, started_at, ended_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    b.episode_id,
                    b.session_id,
                    b.project_name,
                    b.task_intent,
                    b.observable_outcome,
                    b.success_signal,
                    len(b.tool_calls),
                    json.dumps(b.to_dict()),
                    b.started_at,
                    b.ended_at,
                ),
            )
            written += 1
    conn.commit()
    return {"sessions_seen": seen, "episodes_written": written}
