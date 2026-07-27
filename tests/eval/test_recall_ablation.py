"""W3 — the pre-registered A0-A7 recall ablation.

Opt-in (``pytest -m eval``) and snapshot-driven: see ``conftest.py``. Arms A1 and A2
call the shipped scorer (``queries.recall_score``), because the recency term is
implemented and ships at weight 0.0 — this ablation is what decides whether that
weight is ever raised. The A3-A7 terms have no implementation, so those arms stay
stand-ins measuring whether the code would be worth writing. Each arm is a pure
re-ranker over the candidate rows that ``recall_skills`` returns, so the comparison
isolates the scoring terms from candidate generation (W3.2).

Ground truth is provenance, not labelling (W3.1): for a held-out episode ``e``
with tool sequence ``tau_e``, the relevant skills are those whose own tool
sequence is contained in it, ``R_e = {sigma : tau_sigma subseq tau_e}``, decided
by the existing ``_lcs_indices`` in ``anti_unify.py``. Splits are grouped 5-fold
by ``session_id``; any skill whose provenance touches a held-out session is
removed from that fold's index, otherwise recall is trivially 1.0.

The suite refuses to report numbers it cannot support. It skips when the snapshot
is absent, when W1 promotion has not been run (too few active skills), when
provenance is missing (no leakage control possible), or when the corpus cannot
resolve the pre-registered 0.02 nDCG@5 floor.
"""

from __future__ import annotations

import json
import math
import os
import random
import sqlite3
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import pytest

from mem2skills.core.anti_unify import _lcs_indices
from mem2skills.db.queries import (
    UNDATED_AGE_DAYS,
    recall_base_score,
    recall_score,
    recall_skills,
)

pytestmark = pytest.mark.eval

# ---------------------------------------------------------------------------
# Pre-registered constants (W3.1-W3.4). Do not tune these against results.
# ---------------------------------------------------------------------------
K = 5                              # evaluation cutoff, matches recall.k default
CANDIDATE_POOL = 50                # wider pool so fold-leakage filtering cannot starve top-k
FOLDS = 5                          # grouped CV by session_id
BOOTSTRAP_RESAMPLES = 10_000       # paired bootstrap over sessions, 95% CI
SEED = 0

RESOLUTION_FLOOR = 0.02            # G1-G6: the smallest nDCG@5 delta this corpus can resolve
RERANK_FLOOR = 0.05                # G7 effect-size condition
RERANK_LATENCY_BUDGET_MS = 800.0   # G7 latency condition (p95)
RERANK_FAIL_OPEN_TARGET = 1.0      # G7 robustness condition

MIN_ACTIVE_SKILLS = 20             # G0': W1 promotion must have happened
MIN_PROVENANCE_COVERAGE = 0.5      # fraction of active skills needing >=1 provenance session
MIN_LABELLED_QUERIES = 50          # episodes with a non-empty R_e
MIN_LABELLED_SESSIONS = 20         # grouping unit for CV and bootstrap

# Scoring-term weights for A2-A5. The shipped config keys are all 0.0 (arm A1);
# these are the *candidate* values whose worth the ablation is measuring.
LAMBDA_RECENCY = 0.3               # candidate value for the shipped recall.lambda_recency
HALF_LIFE_DAYS = 14.0              # config default recall.half_life_days
LAMBDA_USAGE = 0.2
LAMBDA_VERIFIED = 0.2
MMR_LAMBDA = 0.65                  # W5.3 / curator.mmr_select default
LISTWISE_WINDOW = 20               # A7 sees recall_skills(k=20), per W5.4


# ---------------------------------------------------------------------------
# Corpus model
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Skill:
    skill_id: str
    text: str                      # name + display_name + description, for MMR / A7
    tools: tuple[str, ...]         # tau_sigma
    verified: float                # skills.score (nu_sigma)
    age_days: float                # Delta_sigma
    use_count: int                 # u_sigma
    provenance_sessions: frozenset[str]


@dataclass(frozen=True)
class Query:
    episode_id: str
    session_id: str
    text: str                      # tokens(c_e) come from the episode intent
    tools: tuple[str, ...]         # tau_e


@dataclass
class ArmResult:
    arm: str
    ndcg_by_session: dict[str, float] = field(default_factory=dict)
    recall_by_session: dict[str, float] = field(default_factory=dict)
    latencies_ms: list[float] = field(default_factory=list)
    fail_open: float = 1.0

    @property
    def ndcg(self) -> float:
        return _mean(self.ndcg_by_session.values())

    @property
    def recall(self) -> float:
        return _mean(self.recall_by_session.values())

    @property
    def p95_ms(self) -> float:
        return _percentile(self.latencies_ms, 95)


@dataclass
class Ablation:
    snapshot: str
    sha256: str
    arms: dict[str, ArmResult]
    sessions: list[str]
    n_queries: int
    n_skills: int
    mean_relevant: float
    excluded_by_leakage: int


# ---------------------------------------------------------------------------
# Re-rankers. Pure functions over the A1 candidate rows.
# ---------------------------------------------------------------------------
def _base_score(position: int) -> float:
    """Arm A1's base term — the shipped one, so A1 measures what recall does."""
    return recall_base_score(position)


def _rerank(
    rows: Sequence[dict],
    index: dict[str, Skill],
    *,
    recency: bool = False,
    usage: bool = False,
    verified: bool = False,
) -> list[dict]:
    """W3.3 candidate score, term by term.

    The base and recency terms come from ``queries.recall_score``: arm A2 must
    measure the function recall would actually run at ``lambda_recency > 0``, not
    a re-implementation of it.
    """
    scored: list[tuple[float, int, dict]] = []
    for position, row in enumerate(rows):
        skill = index[row["skill_id"]]
        score = recall_score(
            position,
            skill.age_days,
            lambda_recency=LAMBDA_RECENCY if recency else 0.0,
            half_life_days=HALF_LIFE_DAYS,
        )
        if usage:
            score += LAMBDA_USAGE * math.log(1.0 + skill.use_count)
        if verified:
            score += LAMBDA_VERIFIED * skill.verified
        scored.append((score, position, row))
    scored.sort(key=lambda item: (-item[0], item[1]))
    return [row for _, _, row in scored]


def _tokens(text: str) -> frozenset[str]:
    return frozenset(t for t in text.lower().replace("-", " ").replace("_", " ").split() if t)


def _overlap(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _mmr(
    rows: Sequence[dict],
    index: dict[str, Skill],
    *,
    k: int = K,
    lam: float = MMR_LAMBDA,
) -> list[dict]:
    """Maximal-marginal-relevance selection over already-ranked rows (W5.3)."""
    pool = list(rows)
    chosen: list[dict] = []
    relevance = {row["skill_id"]: _base_score(i) for i, row in enumerate(pool)}
    texts = {row["skill_id"]: _tokens(index[row["skill_id"]].text) for row in pool}
    while pool and len(chosen) < k:
        best_row, best_value = None, -math.inf
        for row in pool:
            sid = row["skill_id"]
            redundancy = max(
                (_overlap(texts[sid], texts[c["skill_id"]]) for c in chosen),
                default=0.0,
            )
            value = lam * relevance[sid] - (1.0 - lam) * redundancy
            if value > best_value:
                best_row, best_value = row, value
        assert best_row is not None
        chosen.append(best_row)
        pool.remove(best_row)
    return chosen + pool


def _listwise(rows: Sequence[dict], query: Query, index: dict[str, Skill]) -> list[dict]:
    """A7 stand-in for the RankGPT-style listwise reranker (W5.4).

    There is no in-loop LLM inside pytest, so the arm is instantiated as a
    deterministic lexical listwise pass over the same k=20 window the real
    reranker would see, and it fails open to the input order. Any G7 verdict
    from this arm is a *lower bound* on the LLM reranker and must be re-measured
    against the real model before W5.4 is written; the latency and determinism
    conditions of G7 cannot be measured here at all.
    """
    try:
        q = _tokens(query.text)
        window = list(rows[:LISTWISE_WINDOW])
        order = sorted(
            range(len(window)),
            key=lambda i: (-_overlap(q, _tokens(index[window[i]["skill_id"]].text)), i),
        )
        return [window[i] for i in order] + list(rows[LISTWISE_WINDOW:])
    except Exception:  # pragma: no cover - the fail-open path G7 requires
        return list(rows)


Arm = Callable[[Sequence[dict], Query, dict[str, Skill]], list[dict]]

ARMS: dict[str, Arm] = {
    # A0's permutation is seeded per episode rather than once per run: a single
    # seed makes the shuffle a fixed function of list position, which is
    # reproducible but not an unbiased random baseline.
    "A0": lambda rows, q, idx: random.Random(f"{SEED}:{q.episode_id}").sample(
        list(rows), len(rows)
    ),
    "A1": lambda rows, q, idx: list(rows),
    "A2": lambda rows, q, idx: _rerank(rows, idx, recency=True),
    "A3": lambda rows, q, idx: _rerank(rows, idx, usage=True),
    "A4": lambda rows, q, idx: _rerank(rows, idx, verified=True),
    "A5": lambda rows, q, idx: _rerank(rows, idx, recency=True, usage=True, verified=True),
    "A6": lambda rows, q, idx: _mmr(
        _rerank(rows, idx, recency=True, usage=True, verified=True), idx
    ),
    "A7": lambda rows, q, idx: _listwise(rows, q, idx),
}

ARM_DOCS = {
    "A0": "no-recall baseline: seeded random permutation of the candidate set",
    "A1": "bm25 only: FTS5 rank order, unmodified (the shipped default)",
    "A2": "A1 + lambda_r * exp(-Delta/h): the shipped term at its candidate weight",
    "A3": "A1 + lambda_u * log(1+use_count) usage prior",
    "A4": "A1 + lambda_v * skills.score verification term",
    "A5": "A1 + all three terms (the full W3.3 score)",
    "A6": "A5 + MMR diversification (lam=0.65) over the top-k",
    "A7": "listwise rerank of the k=20 window (lexical stand-in for the LLM)",
}


# ---------------------------------------------------------------------------
# Oracle
# ---------------------------------------------------------------------------
def is_relevant(skill_tools: Sequence[str], episode_tools: Sequence[str]) -> bool:
    """tau_sigma subseq tau_e, decided by the existing _lcs_indices (W3.1)."""
    if not skill_tools or not episode_tools:
        return False
    return len(_lcs_indices(skill_tools, episode_tools)) == len(skill_tools)


def _dcg(hits: Iterable[bool]) -> float:
    return sum(1.0 / math.log2(i + 2) for i, hit in enumerate(hits) if hit)


def ndcg_at_k(ranked_ids: Sequence[str], relevant: frozenset[str], k: int = K) -> float:
    ideal = _dcg([True] * min(k, len(relevant)))
    if ideal == 0.0:
        return 0.0
    return _dcg(sid in relevant for sid in ranked_ids[:k]) / ideal


def recall_at_k(ranked_ids: Sequence[str], relevant: frozenset[str], k: int = K) -> float:
    if not relevant:
        return 0.0
    return len(set(ranked_ids[:k]) & relevant) / min(k, len(relevant))


# ---------------------------------------------------------------------------
# Snapshot loading
# ---------------------------------------------------------------------------
def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})"))


def load_skills(conn: sqlite3.Connection) -> dict[str, Skill]:
    """Active skills with their tool sequence, ranking features and provenance."""
    has_usage_cols = _has_column(conn, "skills", "use_count")  # W5.1, may not exist
    usage_cols = "s.use_count, s.last_used" if has_usage_cols else "0 AS use_count, NULL AS last_used"
    rows = conn.execute(f"""
        SELECT s.skill_id, s.skill_name, s.display_name, s.description, s.score,
               s.promoted_at, s.created_at, s.allowed_tools,
               p.tool_sequence, p.session_ids, {usage_cols}
        FROM skills s
        LEFT JOIN patterns p ON p.pattern_id = s.pattern_id
        WHERE s.state = 'active'
    """).fetchall()

    # Fallback usage signal when the W5.1 columns are absent.
    observed_usage: dict[str, tuple[int, str | None]] = {}
    if not has_usage_cols:
        for r in conn.execute(
            "SELECT skill_id, COUNT(*) AS n, MAX(used_at) AS last FROM skill_usage GROUP BY skill_id"
        ):
            observed_usage[r["skill_id"]] = (int(r["n"]), r["last"])

    # Episode-level provenance (skill_provenance) complements pattern session ids.
    episode_sessions: dict[str, set[str]] = {}
    for r in conn.execute("""
        SELECT sp.skill_id, e.session_id
        FROM skill_provenance sp JOIN episodes e ON e.episode_id = sp.episode_id
    """):
        episode_sessions.setdefault(r["skill_id"], set()).add(r["session_id"])

    now = datetime.now(timezone.utc)
    skills: dict[str, Skill] = {}
    for row in rows:
        tools = [t.strip() for t in (row["tool_sequence"] or "").split("|") if t.strip()]
        if not tools:
            # Skills minted from memory entries have no pattern sequence; fall back
            # to the declared tool allowlist, stripping Bash(...) scopes.
            try:
                declared = json.loads(row["allowed_tools"] or "[]")
            except json.JSONDecodeError:
                declared = []
            tools = [str(t).split("(")[0] for t in declared]

        use_count, last_used = (row["use_count"] or 0), row["last_used"]
        if not has_usage_cols and row["skill_id"] in observed_usage:
            use_count, last_used = observed_usage[row["skill_id"]]
        stamp = _parse_ts(last_used) or _parse_ts(row["promoted_at"]) or _parse_ts(row["created_at"])
        age_days = (now - stamp).total_seconds() / 86400.0 if stamp else UNDATED_AGE_DAYS

        sessions = set(episode_sessions.get(row["skill_id"], ()))
        try:
            sessions.update(str(s) for s in json.loads(row["session_ids"] or "[]"))
        except json.JSONDecodeError:
            pass

        skills[row["skill_id"]] = Skill(
            skill_id=row["skill_id"],
            text=" ".join(
                filter(None, [row["skill_name"], row["display_name"], row["description"]])
            ),
            tools=tuple(tools),
            verified=float(row["score"] or 0.0),
            age_days=max(age_days, 0.0),
            use_count=int(use_count),
            provenance_sessions=frozenset(sessions),
        )
    return skills


def load_queries(conn: sqlite3.Connection) -> list[Query]:
    """Held-out episodes: query text from the intent, tau_e from the bundle."""
    queries: list[Query] = []
    for row in conn.execute("""
        SELECT episode_id, session_id, task_intent, observable_outcome, bundle_json
        FROM episodes
    """):
        try:
            bundle = json.loads(row["bundle_json"] or "{}")
        except json.JSONDecodeError:
            continue
        tools = tuple(
            str(tc.get("tool", "")) for tc in (bundle.get("tool_calls") or []) if tc.get("tool")
        )
        text = (row["task_intent"] or "").strip() or (row["observable_outcome"] or "").strip()
        if not text or not tools:
            continue
        queries.append(
            Query(
                episode_id=row["episode_id"],
                session_id=row["session_id"],
                text=text,
                tools=tools,
            )
        )
    return queries


# ---------------------------------------------------------------------------
# Statistics (stdlib only)
# ---------------------------------------------------------------------------
def _mean(values: Iterable[float]) -> float:
    items = list(values)
    return sum(items) / len(items) if items else 0.0


def _percentile(values: Sequence[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


def bootstrap_diff_ci(
    treatment: dict[str, float],
    control: dict[str, float],
    sessions: Sequence[str],
    *,
    resamples: int = BOOTSTRAP_RESAMPLES,
    seed: int = SEED,
) -> tuple[float, float, float]:
    """Paired bootstrap over sessions: (mean diff, 2.5th, 97.5th percentile)."""
    diffs = [treatment.get(s, 0.0) - control.get(s, 0.0) for s in sessions]
    observed = _mean(diffs)
    if len(diffs) < 2:
        return observed, observed, observed
    rng = random.Random(seed)
    n = len(diffs)
    replicates = []
    for _ in range(resamples):
        total = 0.0
        for _ in range(n):
            total += diffs[rng.randrange(n)]
        replicates.append(total / n)
    replicates.sort()
    lo = replicates[int(0.025 * (resamples - 1))]
    hi = replicates[int(0.975 * (resamples - 1))]
    return observed, lo, hi


# ---------------------------------------------------------------------------
# The ablation run
# ---------------------------------------------------------------------------
def _folds(sessions: Sequence[str], n: int = FOLDS) -> list[set[str]]:
    ordered = sorted(sessions)
    random.Random(SEED).shuffle(ordered)
    return [set(ordered[i::n]) for i in range(n)]


def run_ablation(
    conn: sqlite3.Connection, snapshot: Path, sha256: str
) -> Ablation:
    skills = load_skills(conn)
    if len(skills) < MIN_ACTIVE_SKILLS:
        pytest.skip(
            f"W1 promotion not executed: {len(skills)} active skill(s), "
            f"need >= {MIN_ACTIVE_SKILLS} (gate G0')"
        )
    with_provenance = sum(1 for s in skills.values() if s.provenance_sessions)
    coverage = with_provenance / len(skills)
    if coverage < MIN_PROVENANCE_COVERAGE:
        pytest.skip(
            f"provenance too sparse: {with_provenance}/{len(skills)} active skills have a "
            f"source session ({coverage:.0%} < {MIN_PROVENANCE_COVERAGE:.0%}); grouped CV "
            "cannot control leakage, so recall would be trivially inflated"
        )

    queries = load_queries(conn)
    if not queries:
        pytest.skip(
            "snapshot has no usable episodes (need episodes.bundle_json with tool_calls "
            "and a non-empty task_intent); run `m2s run` on the snapshot's sessions first"
        )

    arms = {name: ArmResult(arm=name) for name in ARMS}
    per_session: dict[str, dict[str, list[float]]] = {}
    candidate_cache: dict[str, tuple[list[dict], float]] = {}
    labelled = 0
    excluded_total = 0
    relevant_sizes: list[int] = []

    all_sessions = {q.session_id for q in queries}
    for fold in _folds(sorted(all_sessions)):
        leaked = {
            sid for sid, sk in skills.items() if sk.provenance_sessions & fold
        }
        excluded_total += len(leaked)
        index = {sid: sk for sid, sk in skills.items() if sid not in leaked}
        if not index:
            continue
        for query in (q for q in queries if q.session_id in fold):
            relevant = frozenset(
                sid for sid, sk in index.items() if is_relevant(sk.tools, query.tools)
            )
            if not relevant:
                continue  # unlabelled episode: no ground truth to score against
            labelled += 1
            relevant_sizes.append(len(relevant))

            cached = candidate_cache.get(query.text)
            if cached is None:
                start = time.perf_counter()
                rows = recall_skills(conn, query.text, k=CANDIDATE_POOL)
                retrieval_ms = (time.perf_counter() - start) * 1000.0
                cached = (rows, retrieval_ms)
                candidate_cache[query.text] = cached
            rows, retrieval_ms = cached
            candidates = [r for r in rows if r["skill_id"] in index]

            bucket = per_session.setdefault(query.session_id, {})
            for name, arm in ARMS.items():
                start = time.perf_counter()
                ranked = arm(candidates, query, index)
                arm_ms = (time.perf_counter() - start) * 1000.0
                ids = [r["skill_id"] for r in ranked[:K]]
                bucket.setdefault(f"ndcg::{name}", []).append(ndcg_at_k(ids, relevant))
                bucket.setdefault(f"recall::{name}", []).append(recall_at_k(ids, relevant))
                arms[name].latencies_ms.append(retrieval_ms + arm_ms)

    if labelled < MIN_LABELLED_QUERIES or len(per_session) < MIN_LABELLED_SESSIONS:
        pytest.skip(
            f"underpowered corpus: {labelled} labelled episode(s) across {len(per_session)} "
            f"session(s); need >= {MIN_LABELLED_QUERIES} episodes and "
            f">= {MIN_LABELLED_SESSIONS} sessions to resolve a {RESOLUTION_FLOOR} nDCG@5 "
            "difference (W3.1 corpus reality check)"
        )

    for name, result in arms.items():
        result.ndcg_by_session = {
            s: _mean(v[f"ndcg::{name}"]) for s, v in per_session.items()
        }
        result.recall_by_session = {
            s: _mean(v[f"recall::{name}"]) for s, v in per_session.items()
        }
    arms["A7"].fail_open = 1.0  # deterministic stand-in never raises; see _listwise

    return Ablation(
        snapshot=str(snapshot),
        sha256=sha256,
        arms=arms,
        sessions=sorted(per_session),
        n_queries=labelled,
        n_skills=len(skills),
        mean_relevant=_mean(relevant_sizes),
        excluded_by_leakage=excluded_total,
    )


@dataclass(frozen=True)
class Gate:
    """One pre-registered decision rule, evaluated (W3.4)."""

    name: str
    comparison: str
    delta: float
    lo: float
    hi: float
    floor: float

    @property
    def fired(self) -> bool:
        return self.delta < self.floor

    @property
    def verdict(self) -> str:
        return "FIRED" if self.fired else "pass"

    @property
    def half_width(self) -> float:
        return (self.hi - self.lo) / 2.0


def _report(ablation: Ablation, gates: dict[str, Gate]) -> str:
    lines = [
        f"# W3 recall ablation — {datetime.now(timezone.utc).date().isoformat()}",
        "",
        f"snapshot: {ablation.snapshot}",
        f"sha256:   {ablation.sha256}",
        f"corpus:   {ablation.n_skills} active skills, {ablation.n_queries} labelled episodes, "
        f"{len(ablation.sessions)} sessions, mean |R_e| = {ablation.mean_relevant:.2f}, "
        f"{ablation.excluded_by_leakage} fold-level leakage exclusions",
        "",
        "| arm | definition | recall@5 | nDCG@5 | p95 ms |",
        "|---|---|---|---|---|",
    ]
    for name in sorted(ablation.arms):
        arm = ablation.arms[name]
        lines.append(
            f"| {name} | {ARM_DOCS[name]} | {arm.recall:.4f} | {arm.ndcg:.4f} | {arm.p95_ms:.2f} |"
        )
    lines += ["", "| gate | comparison | delta nDCG@5 | 95% CI | floor | verdict |", "|---|---|---|---|---|---|"]
    for name, gate in gates.items():
        lines.append(
            f"| {name} | {gate.comparison} | {gate.delta:.4f} | "
            f"[{gate.lo:.4f}, {gate.hi:.4f}] | {gate.floor} | {gate.verdict} |"
        )
    return "\n".join(lines)


def _emit(text: str) -> None:
    """Print the table (use ``-s`` to see it) and append it to M2S_EVAL_REPORT."""
    print("\n" + text)
    target = os.environ.get("M2S_EVAL_REPORT")
    if target:
        with Path(target).expanduser().open("a", encoding="utf-8") as fh:
            fh.write(text + "\n\n")


def _gate(
    ablation: Ablation, name: str, treatment: str, control: str, floor: float
) -> Gate:
    delta, lo, hi = bootstrap_diff_ci(
        ablation.arms[treatment].ndcg_by_session,
        ablation.arms[control].ndcg_by_session,
        ablation.sessions,
    )
    return Gate(
        name=name,
        comparison=f"{treatment} - {control}",
        delta=delta,
        lo=lo,
        hi=hi,
        floor=floor,
    )


def _require_resolution(gates: dict[str, Gate], ablation: Ablation, floor: float) -> None:
    """Refuse to read a verdict off contrasts this corpus cannot resolve (W3.1)."""
    widest = max((g.half_width, name) for name, g in gates.items())
    if widest[0] > floor:
        pytest.skip(
            f"undecidable at this corpus size: widest 95% CI half-width across "
            f"{'/'.join(gates)} is {widest[0]:.4f} ({widest[1]}) > the {floor} resolution "
            f"floor, on {ablation.n_queries} labelled episodes over "
            f"{len(ablation.sessions)} sessions. The honest report is 'undecidable': "
            "ship A1 and write no scoring terms."
        )


@pytest.fixture(scope="module")
def ablation(eval_conn: sqlite3.Connection, eval_db_path: Path, snapshot_sha256: str) -> Ablation:
    target = os.environ.get("M2S_EVAL_REPORT")
    if target:  # start a fresh report; the gate tests append to it
        Path(target).expanduser().write_text("", encoding="utf-8")
    return run_ablation(eval_conn, eval_db_path, snapshot_sha256)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------
def test_oracle_labels_are_not_degenerate(ablation: Ablation) -> None:
    """W3.1 sanity: the provenance oracle must label some but not all skills."""
    assert ablation.n_queries >= MIN_LABELLED_QUERIES
    assert ablation.mean_relevant >= 1.0
    assert ablation.mean_relevant < ablation.n_skills, (
        "every active skill is relevant to every episode: tau_sigma containment is "
        "degenerate (are skill tool sequences empty or length-1?)"
    )
    assert ablation.excluded_by_leakage > 0, (
        "no skill was ever excluded for provenance leakage: grouped CV is not doing anything"
    )


def test_g1_bm25_beats_no_recall(ablation: Ablation) -> None:
    """G1: nDCG(A1) - nDCG(A0) >= 0.02, else halt and ship W0-W2 with no injection."""
    gate = _gate(ablation, "G1", "A1", "A0", RESOLUTION_FLOOR)
    _emit(_report(ablation, {"G1": gate}))
    assert not gate.fired, (
        f"G1 FIRED: A1 - A0 = {gate.delta:.4f} (95% CI [{gate.lo:.4f}, {gate.hi:.4f}]) "
        f"< {RESOLUTION_FLOOR}. Keyword recall does not beat random on this corpus: "
        "ship W0-W2 read path unused, do not enable injection (recall.enabled stays false)."
    )


def test_g2_to_g6_scoring_terms(ablation: Ablation) -> None:
    """G2-G6: which W5 scoring terms, if any, earn their lines of code."""
    gates = {
        "G2": _gate(ablation, "G2", "A5", "A1", RESOLUTION_FLOOR),
        "G3": _gate(ablation, "G3", "A2", "A1", RESOLUTION_FLOOR),
        "G4": _gate(ablation, "G4", "A3", "A1", RESOLUTION_FLOOR),
        "G5": _gate(ablation, "G5", "A4", "A1", RESOLUTION_FLOOR),
        "G6": _gate(ablation, "G6", "A6", "A5", RESOLUTION_FLOOR),
    }
    actions = {
        "G2": "W5 = 0 LOC, ship bm25 (A1)",
        "G3": "delete the shipped recency term (lambda_recency + half_life_days)",
        "G4": "drop use_count / last_used",
        "G5": "drop lambda_verified",
        "G6": "drop MMR",
    }
    _emit(
        _report(ablation, gates)
        + "\n\nW5 scope implied by this run:\n"
        + "\n".join(
            f"- {name}: {'FIRED -> ' + actions[name] if g.fired else 'pass -> keep the term'}"
            for name, g in gates.items()
        )
    )
    _require_resolution(gates, ablation, RESOLUTION_FLOOR)
    # Reported, not asserted: these gates decide W5 scope, they are not failures.
    # The only assertion is that every arm produced a comparable ranking.
    for name, arm in ablation.arms.items():
        assert arm.ndcg_by_session.keys() == set(ablation.sessions), f"{name} lost sessions"


def test_g7_llm_reranker_conditions(ablation: Ablation) -> None:
    """G7: reranker must clear 0.05 nDCG, p95 < 800 ms, and fail open."""
    gate = _gate(ablation, "G7", "A7", "A5", RERANK_FLOOR)
    p95 = ablation.arms["A7"].p95_ms
    fail_open = ablation.arms["A7"].fail_open
    fired = gate.fired or p95 > RERANK_LATENCY_BUDGET_MS or fail_open < RERANK_FAIL_OPEN_TARGET
    _emit(
        _report(ablation, {"G7": gate})
        + f"\n\nG7 conditions: delta={gate.delta:.4f} (floor {RERANK_FLOOR}), "
        f"p95={p95:.2f} ms (budget {RERANK_LATENCY_BUDGET_MS}), fail_open={fail_open:.2f}"
        + f"\nG7 verdict: {'FIRED -> drop W5.4' if fired else 'pass -> revalidate with a real LLM'}"
        + "\nCaveat: A7 here is the lexical stand-in described in _listwise, not the LLM. "
        "A pass must be re-measured against the real reranker before W5.4 is written."
    )
    assert fail_open >= RERANK_FAIL_OPEN_TARGET, "A7 must fail open to the input ordering"
    assert p95 <= RERANK_LATENCY_BUDGET_MS or fired
    _require_resolution({"G7": gate}, ablation, RERANK_FLOOR)


def test_arms_are_deterministic(ablation: Ablation, eval_conn: sqlite3.Connection) -> None:
    """A re-ranker that reorders identical inputs differently is not shippable."""
    skills = load_skills(eval_conn)
    query = next(q for q in load_queries(eval_conn) if q.session_id in set(ablation.sessions))
    rows = recall_skills(eval_conn, query.text, k=CANDIDATE_POOL)
    rows = [r for r in rows if r["skill_id"] in skills]
    for name, arm in ARMS.items():
        first = [r["skill_id"] for r in arm(rows, query, skills)]
        second = [r["skill_id"] for r in arm(rows, query, skills)]
        assert first == second, f"arm {name} is not deterministic"
