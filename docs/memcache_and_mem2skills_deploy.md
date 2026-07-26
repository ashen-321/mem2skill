# mem2skills Deployment Plan: Continual Self-Learning Without the Memory-Caching Port

**Status:** operational plan. Synthesizes `memcache_and_mem2skills.md` (v1 — the Memory Caching
analysis and port design, 2 951 lines) and `memcache_and_mem2skills_v2.md` (v2 — the critical review
that refuted the port and converged on R0–R5, 1 020 lines).

**Relationship to the two source documents:**

| Document | Role here |
|---|---|
| v1 | Source of the surviving mechanisms: `RENDERCONTEXT`, budget-derived top-$k$, near-duplicate suppression, FTS5-as-retriever, `UserPromptSubmit` injection, Obsidian export, `as_of` time travel. Its paper analysis (Algorithms 1–5) is retained as a literature note only. |
| v2 | Source of the verdict and the guard rails: the eight refuted codebase premises, the §4.2 counter-construction, the A0–A7 ablation, falsifiers G0–G9, risks S1–S8. |
| **This document** | Turns v2's R0–R5 into work packages with exact file targets, SQL, tests, exit criteria, and rollback. Nothing here is new design; it is v2's recommendation made executable. |

**Scope of change:** `+2` columns on `skills`, `+1` FTS5 virtual table with 3 triggers, `+1` schema
version (4 → 5), `+1` hook, `+1` MCP tool, `~400` LOC across files that already exist. **No new
package. No new dependency. No `memcache/` namespace. No `mc_*` tables.**

---

## Table of contents

- [Part 1 — What the live database actually says](#part-1--what-the-live-database-actually-says)
- [Part 2 — Revised diagnosis, and what it changes](#part-2--revised-diagnosis-and-what-it-changes)
- [Part 3 — Work package map](#part-3--work-package-map)
- [W0 — Instrument and freeze](#w0--instrument-and-freeze)
- [W1 — Make the corpus usable (promotion)](#w1--make-the-corpus-usable-promotion)
- [W2 — Query-time retrieval path](#w2--query-time-retrieval-path)
- [W3 — Evaluation harness and the A0–A7 ablation](#w3--evaluation-harness-and-the-a0a7-ablation)
- [W4 — Injection surface: hook and MCP tool](#w4--injection-surface-hook-and-mcp-tool)
- [W5 — Conditional scoring terms](#w5--conditional-scoring-terms)
- [W6 — Bitemporal validity and drift wiring](#w6--bitemporal-validity-and-drift-wiring)
- [Part 4 — Sequencing, gates, and rollback](#part-4--sequencing-gates-and-rollback)
- [Part 5 — Test matrix](#part-5--test-matrix)
- [Part 6 — Config surface, final](#part-6--config-surface-final)
- [Part 7 — Explicitly not being built](#part-7--explicitly-not-being-built)

---

# Part 1 — What the live database actually says

v2 §10.2 registered falsifier **G0**: *"After R0's fix, retired fraction is still ≥ 0.9 → the defect
is in synthesis quality, not policy."* That diagnostic has now been run against
`~/.claude/mem2skills/mem2skills.db` (265 MB). The answer is **neither branch of G0**. All figures
below are measured, not estimated.

## 1.1 Corpus census

```sql
SELECT (SELECT COUNT(*) FROM sessions),   -- 538
       (SELECT COUNT(*) FROM patterns),   -- 2195
       (SELECT COUNT(*) FROM episodes),   -- 762
       (SELECT COUNT(*) FROM skill_ir);   -- 0
```

| Table | Rows | Note |
|---|---:|---|
| `sessions` | 538 | — |
| `patterns` | 2 195 | `file_association` 1 701, `error_recovery` 206, `tool_sequence` 184, `command_pattern` 97, `preference_signal` 7 |
| `episodes` | 762 | v0.4 IR pipeline input |
| **`skill_ir`** | **0** | ★ The entire v0.4 Skill-IR pipeline has **never produced a row** |
| `skills` | 1 640 | 1 active / 95 staged / 1 544 retired |

## 1.2 Skill state histogram and its cause

```sql
SELECT state, COUNT(*) FROM skills GROUP BY state;
-- active|1   retired|1544   staged|95

SELECT reason, COUNT(*) FROM skill_transitions GROUP BY reason ORDER BY 2 DESC;
-- retired: low-value pattern (triviality gate)|1533
-- merged into '...'                          |11 (spread over 8 survivors)
```

**99.3 % of retirements have a single cause:** `_retire_low_value` (`updater.py:152`) applying
`pattern_is_low_value` (`skill_value.py:232`). Neither `_compute_decay_tiers` (`updater.py:296`) nor
`_enforce_max_skills` (`updater.py:367`) contributed a single retirement.

By pattern type: `file_association` 1 239, `error_recovery` 168, `command_pattern` 86, orphaned
(pattern row gone) 50, `tool_sequence` 1. The `file_association` branch
(`skill_value.py:259-269`) retires any co-edit pair confined to a single project — which is most of
them.

## 1.3 The timeline is the decisive fact

```sql
SELECT MIN(created_at), MAX(created_at) FROM skills WHERE state='retired';
-- 2026-03-06T20:55:17Z | 2026-03-10T23:16:56Z

SELECT DATE(retired_at), COUNT(*) FROM skills WHERE state='retired' GROUP BY 1;
-- 2026-07-24 | 1544        ← all of them, on one day
```

Those 1 544 skills were minted over four days in **March**, and retired in a **single sweep on
2026-07-24** — when the triviality gate was back-filled over legacy rows. The synthesizer now
applies the same gate *before* minting (`synthesizer.py:227`), so this cohort cannot recur.

> **The 1 544 retirements are a completed one-time cleanup, not an ongoing defect.** v2's framing of
> the histogram as "a promotion/retirement policy defect in `updater.py`" was wrong in its
> attribution, though right that the corpus is unusable. Recorded here rather than quietly fixed,
> per v2 §10.4's discipline.

## 1.4 The actual gap: 95 staged skills that were never promoted

```sql
SELECT ROUND(score,1) b, COUNT(*) FROM skills WHERE state='staged' GROUP BY b ORDER BY b DESC;
-- 1.0|1   0.9|9   0.8|31   0.7|30   0.6|23   0.5|1

SELECT COUNT(*) FROM skills WHERE state='staged' AND score >= 0.85;  -- 15
SELECT COUNT(*) FROM skills WHERE state='staged' AND score >= 0.70;  -- 53
```

- `synthesis.auto_promote` defaults to **`False`** (`config.py:61`, read at `synthesizer.py:164`).
- `synthesis.auto_promote_threshold` is **`0.85`** (`config.py:62`, `synthesizer.py:158`).
- **15 staged skills already clear that threshold** and would install immediately if the flag were on.
- They were created 2026-03-06 … 2026-03-10 and have sat staged for ~4.5 months. `promote()`
  (`synthesizer.py:278`) is manual by design; nobody ran it.
- The one active skill is `pip install`, score 1.0, promoted 2026-03-06T20:55.

Staged skills by pattern type: orphaned 26, `tool_sequence` 24, `error_recovery` 24,
`file_association` 12, `command_pattern` 9 — a materially better mix than the retired cohort.

---

# Part 2 — Revised diagnosis, and what it changes

| Finding | Consequence for the plan |
|---|---|
| Retirement sweep is historical and correct | **R0 shrinks.** No policy fix needed. R0 becomes instrumentation + snapshot freeze only. |
| 95 staged / 15 above threshold / promotion off by default | **New W1, and it is the true precondition.** Retrieval over one skill is meaningless; retrieval over ~50 is testable. |
| `skill_ir` has 0 rows | **R4 (MMR) and R5 have no input today.** `curator.mmr_select(pool: Sequence[SkillIR], …)` (`curator.py:49`) types on `SkillIR`; the legacy `skills` table is a different object. W5 must adapt or defer. |
| No retirement from decay or eviction | `lifecycle.*_days` and `max_active_skills` are untested in practice. W1 must not assume they behave. |
| 2 195 patterns → 1 640 skills, 1 installed | The bottleneck is **promotion throughput**, then **retrieval**. Nothing upstream is starved. |

**Unchanged from v2:** the port stays dead. Every refutation in v2 §2 and §4 holds — retrieval is
still absent, retirement is still archival, RLVR still cannot fail for non-shell skills, and the
§4.2 counter-construction is untouched by anything above.

---

# Part 3 — Work package map

| WP | Name | Blocks | Est. LOC | Falsifier |
|---|---|---|---:|---|
| **W0** | Instrument and freeze | W1 | 60 | — (complete; see Part 1) |
| **W1** | Make the corpus usable (promotion) | W3 | 70 | **G0′** |
| **W2** | Query-time retrieval path (`skills_fts` + `recall_skills`) | W3 | 130 | **G1** |
| **W3** | Evaluation harness + A0–A7 ablation | W4, W5 | 160 | **G2–G6** |
| **W4** | Injection surface (hook + MCP tool) | — | 90 | **G9** |
| **W5** | Conditional scoring terms (only what W3 justifies) | — | 0–110 | **G3–G7** |
| **W6** | Bitemporal validity + drift wiring | — | 80 | — |

Hard ordering: **W0 → W1 → W2 → W3 → {W4, W5} → W6.** W3 gates W5 entirely; if the ablation says
BM25 wins, W5 is *zero* lines and that is the success case (v2 §10.2, G2).

---

# W0 — Instrument and freeze

**Status: complete.** Part 1 is the deliverable. Two artifacts remain to be committed so the
diagnostic is repeatable rather than a one-off.

## W0.1 A `m2s doctor` subcommand

Add to `cli.py` alongside `run` (`cli.py:753`), reusing `db/queries.py` conventions (plain dicts, no
ORM):

```python
@cli.command()
@click.pass_context
def doctor(ctx):
    """Corpus health: state histogram, retirement causes, staging dwell time."""
```

Emits exactly the four Part 1 queries plus staging dwell time:

```sql
-- state histogram
SELECT state, COUNT(*) FROM skills GROUP BY state;

-- retirement cause attribution
SELECT reason, COUNT(*) FROM skill_transitions
WHERE to_state = 'retired' GROUP BY reason ORDER BY 2 DESC;

-- retirement timeline (detects sweeps vs. steady-state)
SELECT DATE(retired_at) d, COUNT(*) FROM skills
WHERE state = 'retired' GROUP BY d ORDER BY d;

-- staging dwell time
SELECT COUNT(*) AS staged,
       ROUND(AVG(julianday('now') - julianday(created_at)), 1) AS mean_days,
       SUM(score >= 0.85) AS above_threshold
FROM skills WHERE state = 'staged';

-- pipeline reach
SELECT (SELECT COUNT(*) FROM patterns), (SELECT COUNT(*) FROM episodes),
       (SELECT COUNT(*) FROM skill_ir), (SELECT COUNT(*) FROM skills);
```

**Why a command and not a script:** every subsequent gate (G0′ … G9) is checked by re-running this.
It is also the honest replacement for v1's eight evaluation suites, six of which were unmeasurable
(v2 §8.0).

## W0.2 Snapshot freeze

```bash
sqlite3 ~/.claude/mem2skills/mem2skills.db ".backup /tmp/m2s-eval-snapshot.db"
sha256sum /tmp/m2s-eval-snapshot.db > /tmp/m2s-eval-snapshot.sha256
```

Every W3 measurement runs against the frozen copy. **Rationale — risk S4 (v2 §10.3):** W1 changes the
corpus, so any retrieval number taken before and after W1 is incomparable. Freeze *after* W1
completes, never interleave.

**Exit criteria**

| Check | Target |
|---|---|
| `m2s doctor` runs on the live DB | exit 0, all six blocks populated |
| Retirement timeline shows no new sweep | all `retired_at` on 2026-07-24 |
| Snapshot hash recorded | file + sha256 present |

**Rollback:** delete the subcommand. Read-only; nothing to undo.

---

# W1 — Make the corpus usable (promotion)

**Precondition for everything downstream.** No retrieval architecture improves a library with one
installed skill.

## W1.1 Review, do not bulk-promote

The 15 skills at `score ≥ 0.85` are from March and were never human-reviewed. `_can_promote`
(`synthesizer.py:316`) enforces the `max_active_skills = 20` cap and, when at cap, only admits a new
skill whose score exceeds the lowest incumbent — so flipping `auto_promote: true` would install
~15–19 skills and then start evicting. That is a live-fire test of untested code paths (Part 2).

Procedure:

1. `m2s list --state staged --min-score 0.7` → 53 candidates.
2. Manually inspect the 15 at `≥ 0.85`. Reject any whose `SKILL.md` is a single trivial command
   (the March cohort predates the triviality gate at `synthesizer.py:227`, so some slipped through
   the *synthesizer* even though the *updater* sweep spared them).
3. `m2s promote <name>` for each survivor. This runs `_promote_skill` (`synthesizer.py:857`), which
   copies staging → `skills_dir` and executes
   `UPDATE skills SET state='active', install_path=?, promoted_at=?, content_hash=?`
   (`synthesizer.py:874`), then logs a transition.

**Target: 20–50 active skills.** Raise `synthesis.max_active_skills` from `20` (`config.py:63`) to
`50` if review yields more than 20 keepers. Do **not** raise it above 50 — `_enforce_max_skills`
eviction has never fired in production and should be exercised gradually.

## W1.2 Leave `auto_promote` off

Keep `synthesis.auto_promote: false`. Reasons:

- Risk **S2** (v2 §10.3): every active skill is a file Claude Code loads, consuming context budget on
  *every* session, not just when retrieved.
- The 0.85 threshold was never calibrated against outcomes; `score` is the analyzer's composite
  (`0.35 · frequency_score · min(1, isf) + …`, `analyzer.py:456-458`), not a utility measurement.
- W3 will produce the first evidence about which skills are worth surfacing. Automate after that,
  not before.

## W1.3 Do not touch the retirement sweep

Explicit non-action, recorded so it is not revisited: the 1 544 retired rows stay retired. They are
archival (`updater.py:720` moved the files to `archive_dir`), fully audited in `skill_transitions`,
and recoverable with `UPDATE skills SET state='active'` — there is no CHECK constraint on
`skills.state` (`schema.py:452`). v1's `RESURRECT` (Algorithm 7) remains dropped.

**Exit criteria (falsifier G0′)**

| Check | Target | If it fails |
|---|---|---|
| Active skill count | $\ge 20$ | **G0′ fires.** Fewer than 20 of 95 staged skills survive human review → the defect is synthesis quality. Halt W2–W5; open a synthesis investigation against `analyzer.py` / `skill_value.py` instead. |
| Retired fraction after promotion | reported, not gated | Historical; see §1.3 |
| `m2s doctor` staging dwell time | drops for promoted skills | — |

**Rollback:** `m2s retire <name>` per skill, or restore from the W0.2 snapshot. Fully reversible.

---

# W2 — Query-time retrieval path

This is v2's **R2**, and v1's single most valuable finding (v2 §6.1): *skills are never retrieved at
query time*. `db/queries.py` references the `skills` table **zero** times; the only search is
`search_tool_uses` (`queries.py:11`) over `tool_uses_fts`.

## W2.1 Schema: `skills_fts` (migration v4 → v5)

Mirror the existing `patterns_fts` pattern exactly (`schema.py:674-684` for the table,
`schema.py:742-763` for the triggers). External-content FTS5, so no data duplication.

In `_create_fts_tables` (`schema.py:648`):

```sql
CREATE VIRTUAL TABLE IF NOT EXISTS skills_fts USING fts5(
    skill_id UNINDEXED,
    skill_name,
    display_name,
    description,
    template_content,
    content='skills',
    content_rowid='rowid'
);
```

Three triggers, byte-for-byte parallel to `patterns_fts_insert` / `_delete` / `_update`:

```sql
CREATE TRIGGER IF NOT EXISTS skills_fts_insert AFTER INSERT ON skills BEGIN
    INSERT INTO skills_fts(rowid, skill_id, skill_name, display_name, description, template_content)
    VALUES (new.rowid, new.skill_id, new.skill_name, new.display_name, new.description, new.template_content);
END;

CREATE TRIGGER IF NOT EXISTS skills_fts_delete AFTER DELETE ON skills BEGIN
    DELETE FROM skills_fts WHERE rowid = old.rowid;
END;

CREATE TRIGGER IF NOT EXISTS skills_fts_update AFTER UPDATE ON skills BEGIN
    DELETE FROM skills_fts WHERE rowid = old.rowid;
    INSERT INTO skills_fts(rowid, skill_id, skill_name, display_name, description, template_content)
    VALUES (new.rowid, new.skill_id, new.skill_name, new.display_name, new.description, new.template_content);
END;
```

Migration function `_migrate_v4_to_v5(conn)`, registered two ways to match the file's established
(slightly redundant) convention:

1. In the ladder at `schema.py:334-340`: `if cv < 5: _migrate_v4_to_v5(conn)`
2. Unconditionally after `_migrate_v3_to_v4(conn)` at `schema.py:574` — the existing v4 call is
   unconditional and idempotent; follow suit rather than inventing a second pattern.
3. Bump `SCHEMA_VERSION = 5` (`schema.py:14`).

Backfill inside the migration, since triggers only fire on future writes:

```sql
INSERT INTO skills_fts(rowid, skill_id, skill_name, display_name, description, template_content)
SELECT rowid, skill_id, skill_name, display_name, description, template_content FROM skills;
```

Guard the backfill with `DELETE FROM skills_fts;` first so re-running is idempotent.

## W2.2 `recall_skills()` in `db/queries.py`

New function immediately after `search_tool_uses` (`queries.py:11`), same contract: takes a
`sqlite3.Connection`, returns plain dicts, no side effects.

```python
def recall_skills(
    conn: sqlite3.Connection,
    query: str,
    *,
    k: int = 5,
    state: str = "active",
    project: str | None = None,
    as_of: str | None = None,
) -> list[dict]:
    """Rank installed skills against a free-text query via FTS5 BM25.

    This is arm A1 of the W3 ablation and the default shipped behaviour.
    """
```

Baseline SQL — arm **A1**, and per v2 §10.2 G2 the *expected winner*:

```sql
SELECT s.skill_id, s.skill_name, s.display_name, s.description,
       s.install_path, s.score, s.state, s.promoted_at
FROM skills_fts fts
JOIN skills s ON fts.rowid = s.rowid
WHERE skills_fts MATCH ?
  AND s.state = ?
ORDER BY fts.rank
LIMIT ?
```

Notes on correctness:

- **`ORDER BY fts.rank`** is BM25 (ascending = better in FTS5). Identical idiom to `queries.py:11`.
- **Query sanitization is mandatory.** Raw user prompts contain FTS5 operators (`"`, `*`, `NEAR`,
  `:`) and will raise `sqlite3.OperationalError`. Tokenize to alphanumerics and join with `OR`:
  ```python
  terms = re.findall(r"[A-Za-z0-9_]{3,}", query.lower())[:32]
  match = " OR ".join(terms)
  if not match:
      return []
  ```
  This is a boundary-validation point, so validation belongs here (and only here).
- **`as_of`** appends `AND s.promoted_at <= ?` until W6 lands, then becomes the `valid_from` /
  `valid_to` predicate. This is v1 §6.3's time travel, now a one-line `WHERE` clause.
- `project` filters on `source_projects` with `LIKE`; `source_projects` is a JSON array column
  (`schema.py:456`). Defer unless W3 shows project filtering matters.

## W2.3 `RENDERCONTEXT` — kept from v1 verbatim

v1's Algorithm 16 is the one algorithm v2 kept unchanged (v2 §9.1). Place in `core/curator.py`
beside `mmr_select` (`curator.py:49`).

```
════════════════════════════════════════════════════════════════════
 Algorithm  RENDERCONTEXT
════════════════════════════════════════════════════════════════════
 Require: ranked skills R = ⟨σ₁ … σₙ⟩; token budget B; renderer ρ
 Ensure:  text T with tokens(T) ≤ B, and T monotone in B
────────────────────────────────────────────────────────────────────
  1  T ← ""; b ← B
  2  for i = 1 to n do
  3      t ← ρ(σᵢ)                        ▷ header + description, no body
  4      if tokens(t) > b then break      ▷ stop at first overflow
  5      T ← T ‖ t ; b ← b − tokens(t)
  6  end for
  7  return T
════════════════════════════════════════════════════════════════════
 Cost: O(n) renders, O(1) extra memory. Property: B₁ ≤ B₂ ⟹ T(B₁) is a prefix of T(B₂).
```

Break-on-first-overflow (not skip-and-continue) is what gives the prefix property, which is what
makes the budget test deterministic. Token count via `len(text) // 4` — a real tokenizer is a new
dependency and the estimate only needs to be conservative.

**Redaction (risk S5, v2 §10.3):** route every rendered field through `Redactor`
(`privacy/redactor.py:18`, factory `create_redactor` at `:260`) at render time. Skills were redacted
at extract time, but `description` and `template_content` are being newly injected into prompts.

**Exit criteria (falsifier G1)**

| Check | Target | If it fails |
|---|---|---|
| Migration idempotent | `init_db` twice on a fresh DB and on a v4 DB → identical `skills_fts` row count | fix before proceeding |
| FTS/`skills` consistency | `SELECT COUNT(*) FROM skills` = `SELECT COUNT(*) FROM skills_fts` after insert/update/delete | fix triggers |
| `recall_skills` returns | non-empty top-5 for 20 hand-written queries against the W1 corpus | — |
| Latency | $\lambda_{95} < 50$ ms at 20 000 synthetic skills | see v2 Appendix A.1 C2 — *now* routing becomes relevant |
| **G1** | arm A0 (random) not within 0.02 nDCG@5 of A1 | corpus has no exploitable signal; ship W0–W1 only |

**Rollback:** `DROP TABLE skills_fts; DROP TRIGGER skills_fts_*;` and set `schema_version` back to 4.
Purely additive — no existing column or query changes, so v4 readers keep working.

---

# W3 — Evaluation harness and the A0–A7 ablation

This is v2 §8.2–§8.3 made executable. It is the **decision engine** for W5: no scoring term is
written until its arm clears the bar.

## W3.1 Ground truth from provenance (no labelling)

Relevance judgements come free from provenance. For a held-out episode $e$ with tool sequence
$\tau_e$:

$$
q_e = \text{tokens}(c_e), \qquad
\mathcal{R}_e = \{\sigma : \tau_\sigma \sqsubseteq \tau_e\}
$$

Subsequence containment $\sqsubseteq$ is computed by the **existing** `_lcs_indices`
(`anti_unify.py:50`, `difflib.SequenceMatcher` over tool-name lists) — no new matching code.

$$
\text{recall@}k=\frac{1}{|Q|}\sum_{e}\frac{|\text{top}_k(q_e)\cap\mathcal{R}_e|}{\min(k,|\mathcal{R}_e|)},
\qquad
\text{nDCG@}k=\frac{1}{|Q|}\sum_{e}\frac{1}{Z_e}\sum_{i=1}^{k}\frac{\mathbb{1}[\sigma_i\in\mathcal{R}_e]}{\log_2(i+1)}
$$

**Split discipline:** grouped 5-fold CV by `session_id`, never by episode. Skills whose provenance
includes $e$'s session are excluded from the index for that fold, otherwise recall is trivially 1.0.

**Corpus reality check:** 762 episodes over 538 sessions, and after W1 roughly 20–50 active skills.
With $|\Sigma| \approx 35$ and $k = 5$, nDCG@5 has coarse granularity — each fold contributes a
handful of distinguishable values. **Therefore report bootstrap CIs, and treat a 0.02 threshold as
the floor of what this corpus can resolve.** If CIs on every arm overlap A1, the honest report is
"undecidable at this corpus size" and the default (A1) ships. That outcome is anticipated, not a
failure.

## W3.2 Harness location and shape

`tests/eval/test_recall_ablation.py` (new directory; `tests/` currently has `unit/`, `integration/`,
`e2e/`). Marked `@pytest.mark.eval` and excluded from the default run — it needs the frozen snapshot
from W0.2, not a fixture DB.

```python
ARMS = {
    "A0": lambda rows, q: random.Random(0).sample(rows, len(rows)),
    "A1": lambda rows, q: rows,                      # FTS5 rank order, unmodified
    "A2": lambda rows, q: rerank(rows, recency=True),
    "A3": lambda rows, q: rerank(rows, usage=True),
    "A4": lambda rows, q: rerank(rows, verified=True),
    "A5": lambda rows, q: rerank(rows, recency=True, usage=True, verified=True),
    "A6": lambda rows, q: mmr(rerank(rows, all=True), k=5, lam=0.65),
    "A7": lambda rows, q: llm_listwise(rows[:20], q),
}
```

`rerank` is a pure function over the A1 result rows — arms are evaluated by **reordering the same
FTS5 candidate set**, so the ablation isolates the scoring terms and does not conflate them with
candidate generation.

## W3.3 The candidate score (only if arms justify it)

$$
\text{score}(\sigma\mid q)=\underbrace{\text{bm25}(q,\sigma)}_{\text{A1}}
+\underbrace{\lambda_r e^{-\Delta_\sigma/h}}_{\text{A2}}
+\underbrace{\lambda_u\log(1+u_\sigma)}_{\text{A3}}
+\underbrace{\lambda_v\nu_\sigma}_{\text{A4}}
$$

with $\Delta_\sigma$ = days since `last_used` (fallback `promoted_at`), $h$ = `half_life_days`,
$u_\sigma$ = `use_count`, $\nu_\sigma$ = `skills.score`.

**Known weakness of A4, stated up front:** $\nu_\sigma$ is the analyzer's composite
(`analyzer.py:456-458`), and after W1 the active set will be heavily concentrated at 0.8–1.0 (§1.4
distribution). A near-constant feature cannot rank. **Expect G5 to fire.** It is included only
because it costs one column read and its failure is informative.

```
════════════════════════════════════════════════════════════════════
 Algorithm  RECALLSKILLS
════════════════════════════════════════════════════════════════════
 Require: conn; query q; k; weights (λ_r, λ_u, λ_v); half-life h
 Ensure:  ⟨σ₁ … σ_k⟩ ranked, |result| ≤ k
────────────────────────────────────────────────────────────────────
  1  terms ← TOKENIZE(q)                     ▷ [A-Za-z0-9_]{3,}, capped at 32
  2  if terms = ∅ then return ⟨⟩
  3  C ← FTS5MATCH(skills_fts, terms, state='active', limit = 4k)
  4  if λ_r = λ_u = λ_v = 0 then return C[1 … k]   ▷ arm A1, the default
  5  for each σ ∈ C do
  6      s_σ ← −rank(σ)                       ▷ FTS5 rank ascends; negate
  7      s_σ ← s_σ + λ_r · exp(−Δ_σ / h)
  8      s_σ ← s_σ + λ_u · log(1 + u_σ)
  9      s_σ ← s_σ + λ_v · ν_σ
 10  end for
 11  return TOP-k(C, key = s_σ)
════════════════════════════════════════════════════════════════════
 Cost: O(|C| log|C|), |C| = 4k. Line 4 makes the default path zero extra work.
```

Line 4 matters operationally: with all weights at 0 (the shipped default, Part 6) the function is
literally `ORDER BY fts.rank LIMIT k` and the reranking code never executes.

## W3.4 Pre-registered decision rules

Registered **before** any arm is run. Paired bootstrap, 10 000 resamples over sessions, 95 % CI.

| Gate | Rule | Action if it fires |
|---|---|---|
| **G1** | $\text{nDCG}_{A1} - \text{nDCG}_{A0} < 0.02$ | Stop. Ship W0–W2 read path unused; no injection. |
| **G2** | $\text{nDCG}_{A5} - \text{nDCG}_{A1} < 0.02$ | **Ship A1.** W5 = 0 LOC. Report as the headline result. |
| **G3** | $\text{nDCG}_{A2} - \text{nDCG}_{A1} < 0.02$ | Drop $\lambda_r$, `half_life_days`. |
| **G4** | $\text{nDCG}_{A3} - \text{nDCG}_{A1} < 0.02$ | Drop `use_count` / `last_used` (2 columns, 20 LOC). |
| **G5** | $\text{nDCG}_{A4} - \text{nDCG}_{A1} < 0.02$ | Drop $\lambda_v$. Expected to fire. |
| **G6** | $\text{nDCG}_{A6} - \text{nDCG}_{A5} < 0.02$ | Drop MMR. Voorhees SIGIR'85 / Tombros 2002 say do not assume diversity pays. |
| **G7** | $\text{nDCG}_{A7} - \text{nDCG}_{A5} < 0.05$, or $\lambda_{95} > 800$ ms, or fail-open $< 1.0$ | Drop the LLM reranker. |

## W3.5 Latency as one CI assertion

Not a suite. One `pytest` test in `tests/unit/`, seeded synthetic corpus:

$$
\lambda_{95}\bigl(\texttt{recall\_skills}(q, k{=}5)\bigr) < 50\ \text{ms at } |\Sigma| = 20\,000
$$

Reference measurements (v2 §3.1): pure-Python exhaustive cosine was 1.87 ms @ 1 k and 37.34 ms @
20 k. FTS5 in C will be faster. If this test ever fails, that is falsifier **G8** and the signal to
re-read v1 — see v2 Appendix A.

## W3.6 Reporting

One table. Rows A0–A7, columns recall@5 / nDCG@5 / $\lambda_{95}$, with CIs and fold-level scatter in
an appendix. No composite indices, no new acronyms. Written to `tasks/eval-recall-<date>.md`.

**Exit criteria**

| Check | Target |
|---|---|
| All arms run on the frozen snapshot | 8 rows, reproducible from the recorded sha256 |
| G1 evaluated | pass, else halt |
| G2–G7 evaluated | each recorded pass/fire, with the resulting W5 scope |
| Latency assertion in CI | green |

**Rollback:** the harness is test-only. Delete `tests/eval/`.

---

# W4 — Injection surface: hook and MCP tool

v1's best idea (v2 §6.1, §9.5): a `UserPromptSubmit` hook that injects retrieved skills. It appears
nowhere in the repo today — `plugin/hooks/hooks.json` registers **only** `Stop`.

## W4.1 `m2s recall` CLI

Thin wrapper so the hook is a two-line shell script and all logic stays testable in Python.

```
m2s recall "<query>" --k 5 --format text|json
```

`--format text` emits `RENDERCONTEXT` output; `json` emits the raw dicts for the MCP tool and tests.
Exit 0 with empty stdout when there are no matches — never non-zero for "nothing found."

## W4.2 The hook

`plugin/hooks/on-prompt-submit.sh`, modelled on `on-session-end.sh` line for line. The fail-open
discipline there is the reference implementation and must be copied, not reinvented:

```bash
#!/usr/bin/env bash
# Inject relevant skills into the prompt context. Best-effort; must never block.
set -uo pipefail

LOCK_DIR="${HOME}/.claude/mem2skills"

command -v m2s >/dev/null 2>&1 || exit 0
[ -f "${LOCK_DIR}/mem2skills.db" ] || exit 0

PROMPT="$(cat)"                       # UserPromptSubmit delivers the prompt on stdin
[ -n "${PROMPT}" ] || exit 0

timeout 3 m2s recall "${PROMPT}" --k 5 --format text 2>/dev/null || true
exit 0
```

Registered in `hooks.json` beside `Stop`, using the identical guard idiom:

```json
"UserPromptSubmit": [
  {
    "matcher": "",
    "hooks": [
      {
        "type": "command",
        "command": "HOOK=\"${CLAUDE_PLUGIN_ROOT:-}/hooks/on-prompt-submit.sh\"; [ ! -x \"$HOOK\" ] || \"$HOOK\"",
        "timeout": 5000
      }
    ]
  }
]
```

Differences from `on-session-end.sh`, each deliberate:

| Aspect | `on-session-end.sh` | `on-prompt-submit.sh` | Why |
|---|---|---|---|
| Concurrency | `flock` + 60 s cooldown | none | Read-only; concurrent reads are safe under WAL |
| Execution | `nohup … &` fire-and-forget | synchronous, `timeout 3` | Output must reach the prompt |
| Output | to log file | to stdout | stdout *is* the injection channel |
| Failure | `exit 0` | `exit 0` + `|| true` | Identical: never block a turn |

**Hard requirement (risk S3):** the hook runs on *every* prompt. A non-zero exit or a hang blocks
every turn of every session. `timeout 3`, `|| true`, and `exit 0` on every path are non-negotiable.

## W4.3 MCP tool

One tool in `mcp_server.py`, following the flat decorator pattern at `mcp_server.py:59` with the
implementation in `mcp_tools.py`:

```python
@mcp.tool()
def m2s_recall(query: str, k: int = 5) -> str:
    """Retrieve installed skills relevant to a task description.

    Args:
        query: Free-text description of the task
        k: Maximum skills to return (default 5)
    """
    return _recall(query, k=k)
```

This gives the agent an explicit, MemGPT-style pull channel alongside the hook's automatic push —
and it is the safer of the two, since the agent asks only when it wants context.

## W4.4 Default off, and the gate for turning it on

`recall.enabled: false`. Both the hook and the CLI return empty when disabled.

**Falsifier G9 (v2 §10.2) — the deepest open risk in the whole plan.** Whether injected skills help
the agent is not answered by any W3 metric; the provenance oracle measures lexical-structural recall,
not utility (risk S1).

Protocol before defaulting on: $\ge 30$ real sessions with `enabled: true`, compared against a
matched set with it off, on task-completion rate and turn count. If there is no measurable
improvement, **the hook stays opt-in and `m2s_recall` remains the only surface.** Anyone reading
either source document as licence to default the hook on has read it wrong.

**Exit criteria**

| Check | Target |
|---|---|
| Hook fail-open | Runs clean with `m2s` absent, DB absent, and empty stdin — exit 0, empty stderr. Mirror `test_hook_script_skips_when_m2s_is_unavailable` (`tests/integration/test_plugin_structure.py:91`) |
| Hook latency | $< 3$ s wall clock, enforced by `timeout` |
| `hooks.json` valid | extend `test_hooks_json_valid` (`test_plugin_structure.py:59`) to assert `UserPromptSubmit` |
| Budget monotonicity | `RENDERCONTEXT` output for $B_1 \le B_2$ is a prefix |
| Redaction | no secret pattern survives into rendered output |
| **G9** | recorded per protocol above; default stays `false` until it passes |

**Rollback:** remove the `UserPromptSubmit` block from `hooks.json`. The `Stop` hook is untouched;
`m2s recall` and `m2s_recall` remain available as manual surfaces.

---

# W5 — Conditional scoring terms

**Scope is decided entirely by W3.** This section is a menu, not a commitment. The most likely
outcome (v2 §10.2 G2) is that **W5 ships zero lines.**

## W5.1 If G4 does *not* fire — usage priors

Two columns, in `_migrate_v4_to_v5` alongside `skills_fts`:

```sql
ALTER TABLE skills ADD COLUMN use_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE skills ADD COLUMN last_used TEXT;
```

Bumped from `recall_skills` on return — the retrieval event is the only usage signal available,
since actual skill invocation happens inside Claude Code and is not observable:

```sql
UPDATE skills SET use_count = use_count + 1, last_used = ?
WHERE skill_id IN (...);
```

**Honest caveat:** this counts *retrievals*, not *uses*. It creates a rich-get-richer feedback loop —
a skill retrieved once becomes more retrievable. Mitigate with the $\log(1+u)$ compression already in
the formula, and re-run W3 after 30 days to confirm the term has not degenerated into a popularity
ratchet. If it has, drop it.

## W5.2 If G3 does *not* fire — recency

No schema change; $\Delta_\sigma$ derives from `last_used` with `promoted_at` fallback. Two config
keys (`lambda_recency`, `half_life_days`). Note the codebase currently has **no exponential decay
anywhere** — `_compute_decay_tiers` (`updater.py:296`) is a 4-way integer day-threshold bucket. This
would be the first continuous decay in the system; keep it confined to ranking and do not let it
leak into lifecycle decisions.

## W5.3 If G6 does *not* fire — MMR

`curator.mmr_select` (`curator.py:49`) already implements MMR with `lam=0.65`,
`min_diversity_tau=0.30`, relevance from `_relevance` (`curator.py:40`) and token overlap from
`_tokens` (`curator.py:30`).

**Blocker: it types on `SkillIR`, and `skill_ir` has 0 rows (§1.1).** Two options:

| Option | Cost | Recommendation |
|---|---|---|
| Generalize `mmr_select` to accept `(text, relevance)` pairs | ~25 LOC, touches working code | **Preferred.** Keeps one MMR implementation. |
| Run the v0.4 IR pipeline to populate `skill_ir` | Unknown; the pipeline has never run end-to-end | Out of scope here. Worth a separate investigation, but do not couple retrieval to it. |

## W5.4 If G7 does *not* fire — LLM reranking and HyDE

Both use the in-loop LLM rather than a new dependency, which is what makes the "no new deps"
constraint defensible rather than self-harming (v2 §7.6).

- **RankGPT-style listwise rerank** ([2304.09542](https://arxiv.org/abs/2304.09542)): one prompt over
  `recall_skills(k=20)`, returns a permutation. Must be skippable and fail-open.
- **HyDE** ([2212.10496](https://arxiv.org/abs/2212.10496)): the agent writes a hypothetical skill
  description, and *that* is the FTS5 query. Addresses vocabulary mismatch — the real weakness of
  keyword retrieval.

Determinism is a genuine cost: report Kendall's $\tau$ over 5 repeats (v2 §8.5). A retrieval path
that returns different results for identical inputs is harder to debug and harder to trust.

## W5.5 Near-duplicate suppression (independent of W3)

v1's M5 / Algorithm 11 "surprise-gated write admission," reduced to what it actually is. In
`synthesizer.py`, before minting: reject if
`_jaccard_similarity(new_tools, existing_tools) > 0.8` against any non-retired skill, using the
existing `updater._jaccard_similarity` (`updater.py:712`) and the existing
`lifecycle.merge_similarity_threshold` (`config.py:66`).

~15 LOC. Drop the Titans/momentum framing entirely — it is shingling (Broder), not surprise. Note
`_execute_merges` (`updater.py:463`) already does survivor-takes-all merging at the same threshold
*after* minting; this moves the check earlier so duplicates are never created.

---

# W6 — Bitemporal validity and drift wiring

Independent of the retrieval gates. Both items activate machinery that already exists.

## W6.1 Validity columns (v2 R1)

```sql
ALTER TABLE skills ADD COLUMN valid_from TEXT;
ALTER TABLE skills ADD COLUMN valid_to   TEXT;
```

Standard SCD-Type-2 / bitemporal pattern. `valid_from` set at promotion (`synthesizer.py:874`),
`valid_to` set at every retirement site (`updater.py:119, 201, 360, 400, 564`) — all five already
write `retired_at`, so this is a mechanical addition to existing `UPDATE` statements.

**What it buys:** `as_of` time travel becomes a `WHERE` predicate in `recall_skills`
(`valid_from <= ? AND (valid_to IS NULL OR valid_to > ?)`), which is v1 §6.3 delivered in one line.

**What it does not buy:** recovery. Retirement was already archival (v2 ★1); `retired_at` +
`skill_transitions` already reconstruct history. These columns make queries *cleaner*, not the data
*safer*. Do not oversell them.

## W6.2 Wire the dead `DriftMonitor`

`DriftMonitor` (`curator.py:108`) tracks per-skill pass/fail deques (window 50, alarm 0.50). It is
imported **only** by `tests/unit/test_curator.py:4`, is never instantiated in `cli.py`, and is never
persisted. The `drift_kpis` table exists and is **never written**.

Wire the two together: one write per pipeline run, monitoring **skill success rate**, not gate
entropy — there are no gates (v1's Algorithm 17 repurposed per v2 §9.1).

**Prerequisite:** a success signal. Today there is none — `use_count` (W5.1) counts retrievals, not
outcomes. So W6.2 reduces to persisting *retrieval* volume and staleness until a real outcome signal
exists. State that limitation in the emitted KPI rather than labelling retrieval counts "success."

## W6.3 Obsidian export of skills and lineage

`ObsidianVaultExporter.sync_to_files` (`obsidian.py:442`) already exports memories, patterns,
projects, and skills. Add `skill_transitions` edges so the lineage — including the 1 544-skill March
cohort and the 8 merge survivors — becomes navigable. Purely additive, independently valuable, and
the one v1 novel integration (N-2) that v2 kept unchanged.

Note the pre-existing stale sibling `adapters/.ipynb_checkpoints/obsidian-checkpoint.py`. Flagged,
not deleted — it predates this work.

---

# Part 4 — Sequencing, gates, and rollback

## 4.1 Dependency graph

```
W0 (instrument, freeze) ──► W1 (promote 20–50 skills) ──► W2 (skills_fts + recall_skills)
                                     │                              │
                                     │                              ▼
                                     │                     W3 (A0–A7 ablation)
                                     │                        │          │
                                     │                        ▼          ▼
                                     │                  W4 (hook+MCP)  W5 (0–110 LOC,
                                     │                        │         scope = W3 verdict)
                                     ▼                        ▼
                              W6 (validity, drift, Obsidian — independent)
```

## 4.2 Gate ladder

| Gate | Checked at | Fires when | Effect |
|---|---|---|---|
| **G0′** | end of W1 | active skills $< 20$ after review | Halt W2–W5; investigate synthesis quality |
| **G1** | W3 | A1 $\approx$ A0 | Ship W0–W2 with no injection |
| **G2** | W3 | A5 $\approx$ A1 | **W5 = 0 LOC.** Ship BM25. Success case. |
| **G3–G6** | W3 | per-term | Drop that term and its config keys |
| **G7** | W3 | reranker fails any of 3 conditions | Drop W5.4 |
| **G8** | CI, ongoing | $\lambda_{95} > 50$ ms at 20 k | Re-open v1 per v2 Appendix A |
| **G9** | after W4, $\ge 30$ sessions | no measurable task improvement | Hook stays opt-in permanently |

## 4.3 Rollback summary

| WP | Rollback | Reversible? |
|---|---|---|
| W0 | Delete `doctor` subcommand | Yes — read-only |
| W1 | `m2s retire <name>` per skill, or restore snapshot | Yes |
| W2 | `DROP TABLE skills_fts`, drop 3 triggers, `SCHEMA_VERSION` → 4 | Yes — purely additive |
| W3 | Delete `tests/eval/` | Yes — test-only |
| W4 | Remove `UserPromptSubmit` from `hooks.json` | Yes — `Stop` untouched |
| W5 | Set weights to 0 (columns stay, unused) | Yes — behaviour reverts to A1 |
| W6 | Columns stay nullable and unread | Yes |

Every work package is independently revertible, and no work package modifies an existing column's
semantics or an existing query's behaviour.

## 4.4 Risk register (from v2 §10.3, mapped to work packages)

| ID | Risk | Owned by | Mitigation in this plan |
|---|---|---|---|
| S1 | Provenance oracle is circular | W3 | Session-grouped CV (§W3.1) + G9 real-session check |
| S2 | Context pollution | W4 | `RENDERCONTEXT` budget cap, default off, G9 gate |
| S3 | Hook blocks turns | W4 | `timeout 3`, `\|\| true`, `exit 0` on all paths; fail-open tests |
| S4 | R0 moving target | W0/W1 | Freeze snapshot *after* W1; never interleave |
| S5 | Privacy — re-surfacing redacted content | W2.3 | `create_redactor` (`redactor.py:260`) at render time |
| S6 | FTS index drift | W2.1 | Triggers mirroring `patterns_fts`; consistency test |
| S7 | This review is wrong | — | Every claim carries a `path:line` or a SQL query; v2 Appendix A states revival conditions |
| S8 | Sunk-cost pressure from v1 | Part 7 | Every v1 element has an explicit disposition (v2 §9) |

---

# Part 5 — Test matrix

| Test | File | Asserts |
|---|---|---|
| `test_migrate_v4_to_v5_idempotent` | `tests/unit/test_schema.py` | Double `init_db` → same `skills_fts` count; v4 DB upgrades cleanly |
| `test_skills_fts_triggers_stay_in_sync` | `tests/unit/test_schema.py` | insert / update / delete on `skills` reflected in `skills_fts` |
| `test_recall_skills_returns_ranked` | `tests/unit/test_queries.py` | top-$k$ ordering, `state` filter, `k` respected |
| `test_recall_skills_sanitizes_fts_operators` | `tests/unit/test_queries.py` | prompts containing `"`, `*`, `NEAR`, `:` do not raise |
| `test_recall_skills_empty_query` | `tests/unit/test_queries.py` | returns `[]`, no exception |
| `test_recall_skills_as_of` | `tests/unit/test_queries.py` | excludes skills promoted after the timestamp |
| `test_render_context_budget_monotone` | `tests/unit/test_curator.py` | $B_1 \le B_2$ ⟹ prefix property |
| `test_render_context_redacts` | `tests/unit/test_curator.py` | no secret pattern in output |
| `test_recall_latency_20k` | `tests/unit/test_perf.py` | $\lambda_{95} < 50$ ms (falsifier G8) |
| `test_hooks_json_has_user_prompt_submit` | `tests/integration/test_plugin_structure.py` | extends `:59` |
| `test_prompt_hook_skips_when_m2s_unavailable` | `tests/integration/test_plugin_structure.py` | mirrors `:91`; exit 0, empty stderr |
| `test_prompt_hook_handles_empty_stdin` | `tests/integration/test_plugin_structure.py` | exit 0, empty stdout |
| `test_prompt_hook_script_is_valid_shell` | `tests/integration/test_plugin_structure.py` | `bash -n`, mirrors `:49` |
| `test_mcp_recall_tool_registered` | `tests/unit/test_mcp.py` | `m2s_recall` present |
| `test_recall_ablation_arms` | `tests/eval/` | `@pytest.mark.eval`, all 8 arms run on the frozen snapshot |
| `test_doctor_reports_all_blocks` | `tests/unit/test_cli.py` | six query blocks populated |

Existing suite is **~484 tests in 28 files**; this adds ~16. Version assertions in
`test_plugin_structure.py:33` (`0.4.3-dev`) must be updated in the same commit as any version bump.

---

# Part 6 — Config surface, final

Replaces v1's entire `memcache:` block (Appendix B). Rationale for minimalism: `config.py:90` already
carries a dead `pipeline.stages` key that `cli.py:753` never reads — this project has a demonstrated
history of config keys outliving their consumers.

```yaml
recall:
  enabled: false          # W4 default. Flip only after G9 passes.
  k: 5                    # top-k injected
  max_tokens: 800         # RENDERCONTEXT budget
  # --- everything below stays 0 / absent until its W3 arm clears the bar ---
  lambda_recency: 0.0     # G3
  half_life_days: 14.0    # read only when lambda_recency > 0
  lambda_usage: 0.0       # G4
  lambda_verified: 0.0    # G5
  mmr_lambda: 0.0         # G6; 0 disables diversification
  rerank: false           # G7
```

With every weight at 0, `RECALLSKILLS` line 4 short-circuits and the shipped default behaviour is
**exactly arm A1** — `ORDER BY fts.rank LIMIT k`. The default is the baseline, and per G2 the baseline
is the expected winner.

Changes to existing keys:

| Key | Current | Change | Why |
|---|---|---|---|
| `synthesis.max_active_skills` | `20` (`config.py:63`) | → `50` if W1 review yields > 20 keepers | Eviction has never fired; raise gradually |
| `synthesis.auto_promote` | `false` (`config.py:61`) | **unchanged** | W1.2 — no evidence yet that the 0.85 threshold predicts utility |
| `pipeline.stages` | dead (`config.py:90`) | flagged, not deleted | Pre-existing dead config; not this change's business |

---

# Part 7 — Explicitly not being built

Restated from v2 §9 so this plan is self-contained and the omissions are visible rather than
inferred.

| Not built | Why |
|---|---|
| All 8 `mc_*` tables | Epochs are a `GROUP BY` column, not a capacity mechanism (v2 §4.2) |
| `memcache/` package (~20 modules) | Surviving work is ~400 LOC in files that already exist |
| ISF-gated epoch routing (v1 M2, Alg 6) | Keystone refuted by counter-construction (v2 §4.2) |
| Symbolic Skill Soup (v1 M3, Alg 9) | Anti-unification is not parameter averaging; `anti_unify` returns `None` on failure, averaging never does (v2 §5.3) |
| `RESURRECT` (v1 Alg 7) | Retirement is archival; `UPDATE skills SET state='active'` — no CHECK constraint on `skills.state` (`schema.py:452`) |
| Gate temperature calibration (v1 Alg 8) | No gates; v1's own derivation argued against small $\tau$ (v2 §4.3) |
| `SSCSELECT` top-$k$ routing (v1 Alg 10) | Optimizes a 1.87 ms operation |
| Geometric Recency Segmentation (v1 M7, Alg 12) | `segment_session` (`segmenter.py:137`) is event-based, not temporal |
| Residual Synthesis (v1 M9, Alg 13) | Presupposes a cache-hit signal that no retrieval path produces |
| `BUILDQUERYVECTOR` / hand-rolled ISF cosine (v1 Alg 15) | FTS5 BM25 already exists (`queries.py:11`); HyDE covers vocabulary mismatch |
| Speculative prefetch (v1 N-5) | Prefetching a 1.87 ms query |
| Evaluation suites E1–E8 | 6 unmeasurable at 538 sessions / 4-day span, E4 vacuous, E6 already passed (v2 §8.0) |
| RLVR as a blend safety gate | Cannot fail for non-shell skills — `_default_score` is `coverage · (1 − 0.05(n−1))` plus seeded jitter (`verifier_rlvr.py:37`) |
| Embedding / vector retrieval | `memory_entries.embedding_vector` (`schema.py:502`) exists and is never read or written. Do not add a second unused vector column. |

**Conditions that would revive any of the above** are enumerated in v2 Appendix A — principally
**C1** (state becomes size-bounded, the load-bearing condition), **C2** (falsifier G8 fires),
**C3** (a real similarity function exists), and **C4** (retrieval exceeds 10 % of turn latency).
The nearest threshold is v1's E2 needing $\Delta \ge 10^3$ interleaved sessions, roughly $2\times$
today's 538 — worth re-checking in months, not years.

---

# Closing

The measured state is 538 sessions, 2 195 patterns, 762 episodes, 1 640 skills, **1 installed**, and
**no query-time retrieval path at all**. 1 544 skills were retired in a single correct one-time sweep
on 2026-07-24; 95 remain staged since March, 15 of them already above the auto-promote threshold.

The plan is therefore: **promote a real working set, give it a BM25 read path, prove the read path
helps before injecting anything, and let seven pre-registered gates decide how much of the rest gets
written.** Most likely final artifact: one FTS5 table, `ORDER BY fts.rank`, a fail-open hook, and a
`m2s doctor` command.

That is a smaller deliverable than v1 proposed by roughly two orders of magnitude, and per v2 §10.2
G2 it should be reported as the win.
