# mem2skills — Interactive Demo

A local web UI that explains **what mem2skills is**, **why it matters**, and lets you
*watch* the pipeline that turns raw agent session memory into verified, reusable skills.

> mem2skills is the missing compiler from **agent memory → verified skills**. This demo
> reads your **real** local mem2skills database (read-only) and runs the **real** RLVR
> sandbox verifier live — it is not a mock-up.

---

## What you can do in the demo

| Section | What it shows |
|---|---|
| **Overview** | Value proposition + live counts (sessions, episodes, patterns, skills) from your DB. |
| **Pipeline** | The stages — *Mine → Abstract → Verify(RLVR) → Verify(Game) → Curate*, plus the prompt-time *Recall* read path and the *Learn* write-back (both default-off) — with the input/output of each, and what data each stage produces. |
| **Sessions & Episodes** | The raw material: real Claude Code sessions, segmented into goal-bounded **episodes** with a classified success signal. Drill into an episode to see its redacted tool-call trace. |
| **Patterns** | Recurring behaviour mined from sessions, scored and typed (error-recovery, command, tool-sequence…). A shared **triviality gate** keeps routine shell activity (`ls`, `cat`, `git status`…) from ever becoming a pattern — only transferable know-how survives. |
| **Skill Explorer** | Every synthesised skill with its state/tier/score. Open one to see its **provenance** (source pattern + sessions), its **lifecycle transitions**, and the actual generated `SKILL.md`. |
| **Lifecycle** | The "evolution": state transitions (staged → active → retired), tier decay, merge proposals, and **triviality-gate retirements** — skills minted from low-value patterns before the gates existed are retired with an audit trail. |
| **Knowledge Graph** | The [Obsidian](https://obsidian.md/) export (`m2s obsidian sync`): why turning the memory → pattern → skill → project chain into wikilinked Markdown matters (browsable provenance, native curation, no lock-in), live counts and a force-directed preview of the **real** note graph built in memory by the real exporter — redaction included, nothing written — plus an actual exported note. Superseded skills now carry `## Lineage` sections and `successor:` frontmatter, so version history is a wikilink away. |
| **Live Verify** | Press a button and run the **real** `verify_rlvr` sandbox on a command. Watch a passing command score reward `1.0` and a failing one score `0.0` — the same code path `m2s verify` uses. |
| **Recall** | v0.4's prompt-time read path: type a query and the **real** `recall_skills` (FTS5/BM25 over the active library, schema v5) plus `render_context` (≤800-token, redacted) run read-only against the connected DB — the exact block the `UserPromptSubmit` hook / `m2s_recall` MCP tool would inject. Honestly framed: recall ships **disabled by default** (`recall.enabled: false`) because the pre-registered retrieval-quality gates G1–G7 haven't been run yet; only the latency gate (p95 ≈ 13–35 ms @ 20k skills) and the default-off gate are demonstrated. On a v4 DB the section says "recall requires schema v5" instead of migrating anything; in snapshot mode it runs the same real query over an in-memory index rebuilt from the snapshot's skills (that rebuild carries only name/description/template text, so BM25 there matches on those fields alone). |
| **Continual Learning** | v0.5's closed loop: *recall → impression → outcome attribution → evidence → promote/protect → recall*. Shows the switch state, the impression tallies by attributed outcome, the treatment-vs-holdout split, trials in flight, skills promoted on evidence, and each skill's Wilson lower bound — plus the **skill-state histogram** that explains why the loop matters (recall only searches the *active* set). Every number is a `COUNT(*)` over rows the pipeline wrote; the demo never simulates learning, and says so when there are zero impressions. Ships **disabled by default** (`learning.enabled: false`) until the pre-registered gate **G10** (treatment vs holdout application rate over ≥30 sessions) is measured. |
| **Honesty Map** | The project's own real-vs-placeholder capability table. The demo never claims a placeholder is real. |

---

## Getting started

### Prerequisites
- [`uv`](https://docs.astral.sh/uv/) (0.4+)
- Python 3.10+
- The parent `mem2skills` package (this lives in `mem2skills/demo/`, so it's right there).

### Run it

```bash
cd mem2skills/demo
uv run mem2skills-demo
```

Then open **http://0.0.0.0:8080**.

That single command:
1. creates a virtualenv,
2. installs FastAPI + uvicorn and an editable install of `mem2skills`,
3. starts the server.

Equivalent forms:

```bash
uv run python app.py                     # same thing
uv run uvicorn app:app --reload          # dev mode with autoreload
```

### Where the data comes from

On startup the demo looks for a populated mem2skills database, in order:

1. `$M2S_DEMO_DB` (if set)
2. `~/.claude/mem2skills/mem2skills.db`  ← the default `m2s` location
3. `/data/mem2skills/mem2skills.db`
4. `../mem2skills.db`  (repo-local)

The first non-empty hit wins and is opened **read-only / immutable** — the demo
*cannot* modify your data. If none is found, it falls back to a bundled, redacted
**sample snapshot** (`sample_data/snapshot.json`) so the UI still works on a fresh clone.

The active backend ("live DB" vs "sample snapshot") is shown in the header.

#### No data yet? Generate some

```bash
cd ..                 # the mem2skills repo root
uv run m2s init
uv run m2s run        # extract → analyze → synthesize → update
# (or the v0.4 path:)  uv run m2s run --v2
```

…then restart the demo. To refresh the bundled snapshot from your live DB:

```bash
cd demo
uv run python export_snapshot.py
```

---

## How the demo is built

```
demo/
├── app.py              # FastAPI: serves the SPA + read-only JSON API + POST /api/verify + POST /api/recall
├── data_source.py      # DB discovery, read-only queries, defensive PII scrub, snapshot fallback
├── verifier_bridge.py  # wraps the REAL mem2skills RLVR sandbox verifier
├── status_map.py       # value prop, the 7 stages, the honest capability map
├── export_snapshot.py  # dump a live DB → redacted sample_data/snapshot.json
├── static/             # index.html + style.css + app.js (vanilla, no build step)
└── sample_data/        # snapshot.json fallback
```

- **Backend:** FastAPI + uvicorn. Endpoints under `/api/*`.
- **Frontend:** one `index.html`, vanilla JS, no bundler — nothing to compile.
- **Verification is real:** `POST /api/verify` calls `mem2skills.core.verifier_rlvr.verify_rlvr`,
  which runs the skill's command via `core.rollout_sandbox.run_rollout`.

### API quick reference

| Method | Path | Returns |
|---|---|---|
| GET | `/api/meta` | backend + value prop + stage definitions |
| GET | `/api/overview` | headline counts, pattern-type mix, top tools |
| GET | `/api/sessions` | recent sessions (computed message/tool counts) |
| GET | `/api/episodes` · `/api/episodes/{id}` | episodes + redacted tool-call trace |
| GET | `/api/patterns` | scored, typed patterns |
| GET | `/api/skills` · `/api/skills/{id}` | skills + provenance + transitions + `SKILL.md` |
| GET | `/api/lifecycle` | transitions, edge counts, merge proposals |
| GET | `/api/obsidian` | the Obsidian vault export summarized: note counts by kind, wikilink edges, graph preview, sample note (built in memory by the real exporter — no files written) |
| GET | `/api/status-map` | the real-vs-placeholder capability map |
| GET | `/api/recall/info` | whether recall can run here (schema v5 / `skills_fts`), active-skill count |
| POST | `/api/recall` | run the real `recall_skills` + `render_context` on a free-text query (read-only) |
| GET | `/api/learning` | continual-learning state: switch, impressions by outcome, holdout split, trials, evidence-promoted skills, skill-state histogram |
| GET | `/api/verify/presets` | safe, read-only verification presets |
| POST | `/api/verify` | run the real RLVR sandbox on a preset/skill |

---

## Safety notes

- **Read-only:** the DB is opened with SQLite's `immutable=1&mode=ro` URI. No write path exists.
- **No arbitrary shell:** `/api/verify` only accepts a **curated preset** or a command
  already stored on a skill in your DB. Free-form command input is intentionally rejected.
- **Recall is query-only:** `/api/recall` takes free text, but `recall_skills` tokenizes it
  to alphanumeric terms and binds it as a SQL parameter against the read-only connection —
  nothing is executed, written, or injected into any agent. If the DB is schema v4 (no
  `skills_fts`), the demo reports that instead of migrating.
- **Learning view is counts-only:** `/api/learning` aggregates existing `recall_impressions`
  and `skills` rows. It logs no impression of its own, never drains the spool (it only
  `stat`s its size), and on a pre-v6 DB reports that instead of migrating.
- **Sandboxed execution:** verified commands run in an ephemeral temp dir with a hard
  timeout and no network, and **destructive commands are refused** before execution
  (the same `_is_destructive` guard the pipeline uses).
- **Defensive redaction:** every payload is scrubbed of your home directory and username
  before it reaches the browser, on top of the pipeline's own redaction.
- **Network bind:** the server binds to `0.0.0.0`.
