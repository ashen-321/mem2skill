# mem2skills v0.4 — Operations Runbook

**Audience.** SREs, platform owners, and operators who run mem2skills against real session data.
**Pre-reads.** [`getting_started.md`](./getting_started.md), [`ARCHITECTURE.md`](./ARCHITECTURE.md), [`QA_TESTING.md`](./QA_TESTING.md).

> **Implementation status (v0.4.0-dev).** The runbook below is the design-level operating
> contract. The CLI shipped in `0.4.0-dev` covers the core pipeline; some operator
> conveniences are still on the roadmap. Run `m2s <command> --help` for the authoritative
> surface.
>
> **Shipped (current `0.5.1-dev`):**
> `m2s init`, `m2s extract`, `m2s abstract`, `m2s verify [--enable-game]`,
> `m2s curate`, `m2s compile --framework {claude_code|mcp|langgraph|crewai|letta|obsidian|all}`,
> `m2s skill {show,validate,list}`, plus all v0.1.1 legacy commands.
> The shipped code keeps its data under `~/.claude/mem2skills/`, not the
> `~/.mem2skills/` paths used below.
>
> **Roadmap (this doc anticipates):**
> `m2s run --budget USD 5`, `m2s status --json`, `m2s drift report`,
> `m2s verify --rerun-admitted --max-age`, `m2s compile <framework>` (positional).
> Until those land, use the flag-style equivalents and `sqlite3 ... drift_kpis`
> for ad-hoc drift queries.

---

## 1. Operating model at a glance

```
                     daily                  weekly              on-event
                     ─────                  ──────              ────────
extract  ─►  abstract  ─►  rlvr  ─►  game  ─►  curate
                                                  │
                                                  ▼
                                       drift_monitor (always on)
                                                  │
                                                  ▼
                              quarantine ──► refine ──► re-verify
```

- **Daily**: `m2s run` (default `pipeline.stages`).
- **Weekly**: re-verify the active library (`m2s verify --game --rerun-admitted`) to catch model-drift in judges.
- **On-event**: drift alarms fire mid-day; quarantine is automatic; the refine→re-verify path runs the next day.

---

## 2. Standard operating procedure

### 2.1 Daily run

```bash
m2s run --budget USD 5
m2s status --json | jq '.summary'
```

Expected `status --json` shape:

```json
{
  "summary": {
    "episodes": 1832,
    "candidates": 47,
    "rlvr_passed": 31,
    "admitted": 18,
    "quarantined": 2,
    "library_health": "green"
  },
  "drift_alarms": [],
  "cost_today_usd": 0.83
}
```

`library_health ∈ {green, yellow, red}`:
- `green`: ≥ 5 admitted skills, no drift alarms, cost < budget.
- `yellow`: ≥ 1 drift alarm OR cost ≥ 80% of budget.
- `red`: any of: A-MemGuard quarantine, judge panel API failures > 5%, schema integrity check failed.

### 2.2 Weekly re-verification

Judges drift over weeks/months as model providers update. Re-run Stage 4 on the admitted set on a fixed schedule:

```bash
m2s verify --game --rerun-admitted --max-age 7d --budget USD 20
```

Skills whose new `prover_verifier_score` drops below 0.8 are auto-quarantined.

### 2.3 Promoting compiled skills

```bash
m2s compile claude_code
# Sync to ~/.claude/skills
rsync -a --delete ~/.mem2skills/compiled/claude_code/ ~/.claude/skills/m2s/
# Or for live updates:
ln -snf ~/.mem2skills/compiled/claude_code ~/.claude/skills/m2s
```

---

## 3. Drift dashboard

`m2s drift report` is the operational pane of glass.

```text
$ m2s drift report

skill_id                   window  invocations  pass_rate  alarm
─────────────────────────  ──────  ───────────  ─────────  ─────
incident-bisect            7d      52           0.83        ·
schema-migration-dryrun    7d      12           0.92        ·
flaky-test-stabilizer      7d      31           0.42        ⚠
prompt-injection-redactor  7d      114          0.97        ·
dependency-bump-impact     7d      8            —           ·   (below floor)
```

Rules:
- `alarm = ⚠` whenever `pass_rate < drift_alarm_threshold` (default 0.50) **and** `invocations ≥ drift_window_invocations` (default 50).
- When alarmed, the skill auto-transitions to `status='quarantined'` and re-enters Stage 2 with the failing tasks as new training input.

Manual overrides:
```bash
m2s drift quarantine <skill_id>          # force quarantine (logged + auditable)
m2s drift unquarantine <skill_id>        # explicit override (logged)
```

---

## 4. Capacity planning

Per-stage rough numbers (laptop-class hardware, single user):

| Stage | Resource | Per 1000 episodes |
|---|---|---|
| Mine | CPU | ~30 s |
| Abstract | CPU + RAM (HDBSCAN) | ~60 s, ≤ 1 GB peak |
| RLVR | CPU + disk (worktrees) | ~10 s/skill × N variants |
| Game | API calls | ≤ 60 calls/skill × number admitted |
| Curate | CPU (LP solve) | ~5 s for 200 skills |

Disk:
- DB grows ~5 MB / 1000 episodes (mostly redacted text + tool args).
- Compiled artefacts: ~50 KB/skill across all five targets.

For a single power user (~50 episodes/day, ~50 skills active), a year's growth is well under 2 GB. For a fleet deployment, run a per-user instance — v0.4 is single-user scope (DESIGN.md §9 open question 5).

---

## 5. Observability

### 5.1 Logs

Every stage writes structured JSONL to `~/.mem2skills/logs/<stage>.log`. Common keys:

```json
{"ts": "2026-05-19T10:34:11Z", "stage": "rlvr", "skill_id": "incident-bisect",
 "event": "rollout", "variant": 3, "reward": 1, "walltime_ms": 24180}
```

Rotation: daily, 14 days retained, gzip after 1 day. `chmod 0600`.

### 5.2 Metrics

Optional Prometheus endpoint:

```bash
m2s metrics serve :9100
```

Exposed metrics:
- `m2s_pipeline_stage_duration_seconds{stage="..."}` (histogram)
- `m2s_skills_total{status="..."}` (gauge)
- `m2s_drift_alarms_total{skill_id="..."}` (counter)
- `m2s_judge_panel_calls_total{provider="...", outcome="..."}` (counter)
- `m2s_cost_usd_total{provider="..."}` (counter)

### 5.3 Status command

```bash
m2s status --verbose
m2s status --json
m2s status --cost            # spend per provider, per skill
```

---

## 6. Incident playbook

### 6.1 S1 — Secret leak / sandbox escape / API key exposure

1. Stop pipeline immediately: `m2s stop --all`.
2. Rotate any exposed credentials (provider API keys, Claude Code session if implicated).
3. Locate the offending data via `~/.mem2skills/logs/`.
4. `m2s privacy audit` runs the redactor across the entire DB; any hits trigger a full redaction pass.
5. File an S1 issue with the redacted log excerpt and full timeline.
6. Patch lands within 24 h; regression test required before merge.

### 6.2 S1 — A-MemGuard quarantine fires

Indicates a memory poisoning attempt or a malformed upstream MEMORY.md edit.

1. `m2s status --json | jq '.amemguard'` to see which entries.
2. Inspect quarantined bundle in `~/.mem2skills/staging/quarantine/`.
3. If legitimate (false positive): `m2s privacy unquarantine <bundle_id>` (logged).
4. If real attack: rotate any sessions sharing that MEMORY.md, file S1.

### 6.3 S2 — Drift cascade (multiple skills alarming together)

Often signals upstream tool/API change rather than skill rot.

1. `m2s drift report --since 24h` to confirm scope.
2. Check tool dependencies: did `git`, `pytest`, `alembic`, etc., change recently?
3. If yes: pause `m2s run`, fix the underlying tool stub, re-verify the affected skills.
4. If no: proceed with the standard refine→re-verify path.

### 6.4 S2 — Judge panel API failures > 5%

1. `m2s status --json | jq '.judges'` for per-provider breakdown.
2. If one provider degraded: `m2s config set verifier.game.judges[<n>].provider <fallback>` and re-run.
3. The diversity check still applies — picking another model in the same family is invalid.
4. Cache by `(ir_hash, task_hash)` covers transient blips automatically.

### 6.5 S3 — Library bloat

Symptom: `m2s skill list --status admitted | wc -l` grows unbounded; near-duplicates appear.

1. `m2s skill diff <a> <b>` to confirm overlap.
2. Lower `curator.mmr_lambda` (more diversity) or raise `curator.min_diversity_tau`.
3. Re-run `m2s curate`; the LP-based dispatcher will arbitrate.

---

## 7. Backups & disaster recovery

- The DB is the source of truth. Compiled artefacts and staging YAML can be regenerated.
- **Daily**: `cp -a ~/.mem2skills/mem2skills.db ~/backups/mem2skills/$(date +%F).db`.
- **Weekly**: snapshot the entire `~/.mem2skills/` directory.
- **Recovery**: `m2s init --restore <backup-path>` swaps the DB in atomically (with WAL handling).

The DB is small (< 100 MB for a year's data); cloud-sync to encrypted storage is cheap and recommended.

---

## 8. Security posture

- **Local-first.** Stages 1, 2, 5 do not touch the network.
- **Network egress.** Only Stage 4 (judges). Whitelist provider domains at firewall level if required.
- **Secrets at rest.** Provider API keys live in `~/.mem2skills/config.yaml` (chmod 0600 on init) or env vars (`M2S_ANTHROPIC_API_KEY`, etc.). Prefer env vars in shared environments.
- **Secrets in transit.** TLS to all providers; pinned via Python `truststore` if `M2S_PIN_CERTS=1`.
- **Audit log.** Every state transition (`candidate → rlvr_passed → admitted → quarantined → retired`) is logged with timestamp + actor (user, drift_monitor, refine_loop, manual_override).

---

## 9. Soak test (pre-release)

A 7-day soak runs `m2s run` on a real Claude Code project's daily session output and asserts:

- Zero unexpected quarantines.
- Library size stable (±2 skills/day).
- No drift alarms outside the seeded ones in `tests/fixtures/sessions/seeded_drift.jsonl`.
- Total Stage 4 cost ≤ $20.
- All five compilers produce valid artefacts every day.

A failed soak blocks release. Soak logs ship with the release notes.

---

## 10. Operator checklist

Daily:
- [ ] `m2s status` is green.
- [ ] No `⚠` rows in `m2s drift report`.
- [ ] Cost meter under budget.

Weekly:
- [ ] `m2s verify --game --rerun-admitted` completes within budget.
- [ ] Compiled artefacts synced to active framework targets.
- [ ] `~/.mem2skills/logs/` rotation is happening.

Monthly:
- [ ] Backup restore tested in a temp dir.
- [ ] `pyproject.toml` deps reviewed for upstream advisories.
- [ ] `m2s privacy audit` clean.

Pre-release:
- [ ] Soak test green for 7 days.
- [ ] CI matrix green (see [`QA_TESTING.md §5`](./QA_TESTING.md#5-ci-matrix)).
- [ ] Terminal-Bench 2.0 uplift ≥ +5 pp.
- [ ] [`MIGRATION.md`](./MIGRATION.md) verified by upgrading a real install.
