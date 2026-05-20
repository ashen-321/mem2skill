"""Bridge from v0.1 session/message/tool_use rows to v0.2 episodes table.

After extraction lands rows in `sessions` / `messages` / `tool_uses`, this module
walks those tables, segments each session into goal-bounded EpisodeBundles via
`segment_session`, and upserts them into `episodes`. Stage 2 (`m2s abstract`)
reads from that table.
"""

from __future__ import annotations

import json
import sqlite3
from typing import List

from mem2skills.core.segmenter import SessionEvent, segment_session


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


def build_episodes(conn: sqlite3.Connection, *, min_tool_calls: int = 3) -> dict[str, int]:
    """Segment every session in the DB into episodes; upsert into `episodes`.

    Returns counts: {sessions_seen, episodes_written}.
    """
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
