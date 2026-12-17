# Migration — mem2skills v0.1.1 → v0.4.0

**Audience.** Anyone running v0.1.1 today.
**Time.** ≤ 5 minutes for typical installs (≤ 1 k staged skills).
**Reversible.** Yes — every step has an explicit rollback.

> **Implementation status.** This is the migration plan as designed. In the shipped code
> (current `0.5.1-dev`) migrations run automatically and additively when the database is
> opened, or via the idempotent `m2s init`; `m2s init --upgrade`, `m2s init --restore`,
> `m2s drift`, `m2s replay`, `m2s mcp serve` and the `m2s config set` subcommand form are
> not implemented (use `m2s config --set <key> <value>`), and data lives under
> `~/.claude/mem2skills/` rather than `~/.mem2skills/`. For the shipped upgrade steps see
> [Upgrading](../getting_started.md#upgrading) in the main getting-started guide.

---

## 1. What's actually changing

| Concern | v0.1.1 | v0.4.0 | Migration impact |
|---|---|---|---|
| DB schema | v1 (sessions, tool_uses, patterns, skills_legacy) | v2 (adds skill_ir, verification, drift_kpis, skill_provenance) | Additive — no v1 tables dropped |
| Config | flat YAML | extended (`pipeline.stages`, `verifier.*`, `curator.*`, `compilers.*`) | Backwards compatible; old keys still honoured |
| Output | `SKILL.md` files in staging | typed IR + 5 compilers | v0.1.1 staged skills are kept and rendered as legacy IR (status=`candidate`) |
| CLI | `extract`, `analyze`, `synthesize`, `update`, `status` | adds `abstract`, `verify`, `curate`, `compile`, `drift`, `skill`, `replay`, `mcp` | All v0.1.1 commands preserved; new ones additive |
| MCP server | exposes legacy commands | exposes new pipeline + dynamic per-skill tools | Restart required after upgrade |

The migration is **additive everywhere it can be**. No v0.1.1 data is destroyed. No v0.1.1 command is removed.

---

## 2. Pre-flight checklist

```bash
# 1. Stop anything running against the old install
pkill -f 'm2s mcp serve'        # if you have an MCP server up
pkill -f 'm2s '                  # any in-flight pipeline runs

# 2. Snapshot
cp -a ~/.mem2skills ~/.mem2skills.v011-backup

# 3. Confirm version + integrity
m2s --version                    # → mem2skills 0.1.1
sqlite3 ~/.mem2skills/mem2skills.db 'pragma integrity_check;'  # → ok
```

If the integrity check fails, fix the DB first (or restore from your last working backup) — do not proceed.

---

## 3. Upgrade

```bash
cd <your-mem2skills-repo>
git fetch --tags
git checkout v0.4.0
uv sync --dev                    # or: pip install -e ".[dev,mcp]"
m2s --version                    # → mem2skills 0.4.0

m2s init --upgrade               # runs the schema migration; idempotent
m2s status                       # confirm v0.4 stages visible in output
```

`m2s init --upgrade` will:
1. Detect the v1 schema via `pragma user_version`.
2. Take an automatic backup at `~/.mem2skills/mem2skills.db.v011.bak`.
3. Run `db/migrations/0002_skill_ir.sql` (idempotent; safe to rerun).
4. Bump `pragma user_version` to 2.
5. Materialise legacy `skills_legacy` rows into v0.4 `skill_ir` rows with `status='candidate'`, `provenance.induction_method='legacy-import'`. The original `skills_legacy` table is left intact for safety.
6. Write a default `compilers.enabled: [claude_code]` to your config (preserving everything you had before).

---

## 4. Verify

```bash
m2s status                       # should show counts under all five stages
m2s skill list --status candidate
m2s skill show <some_id>         # full IR dump

# Spot-check the migration
sqlite3 ~/.mem2skills/mem2skills.db 'pragma user_version;'   # → 2
sqlite3 ~/.mem2skills/mem2skills.db '.tables'                # see new tables
```

Run the v0.1.1 → v0.4 test fixtures to confirm parity:

```bash
pytest tests/integration/test_migration.py -xvs
```

This test exercises the full upgrade path on a synthetic v0.1.1 db with 50 staged skills.

---

## 5. Incremental opt-in

After the schema upgrade, the **v0.4 default config keeps Stages 3 and 4 disabled** so the first run feels identical to v0.1.1 (offline, deterministic, no LLM cost). Adopt the new stages at your own pace:

```bash
# Step 1 — enable the new offline stages
m2s config set pipeline.stages '[mine, abstract, curate]'
m2s run                          # offline; no API cost

# Step 2 — turn on Stage 3 (still offline by default; sandbox-only)
m2s config set pipeline.stages '[mine, abstract, rlvr, curate]'
m2s config set verifier.enabled true
m2s verify --rlvr

# Step 3 — turn on Stage 4 (this is the first stage that costs API calls)
m2s config set pipeline.stages '[mine, abstract, rlvr, game, curate]'
# Configure judge providers (see getting_started.md §3)
m2s verify --game --max-rounds 10        # start small
```

You can stop at any step and have a working library.

---

## 6. Rollback

If anything goes wrong, the rollback path is a single command:

```bash
# Restore the v0.1.1 install
rm -rf ~/.mem2skills
mv ~/.mem2skills.v011-backup ~/.mem2skills

# Switch the code back
git checkout v0.1.1
uv sync --dev
m2s --version                    # → mem2skills 0.1.1
m2s status                       # back to v0.1.1 surface
```

Or, if you want to keep the v0.4 code but undo the schema migration:

```bash
sqlite3 ~/.mem2skills/mem2skills.db < src/mem2skills/db/migrations/0002_skill_ir.down.sql
sqlite3 ~/.mem2skills/mem2skills.db 'pragma user_version=1;'
m2s --legacy --version
```

---

## 7. Compatibility notes

### 7.1 Templates
v0.1.1 ships four Jinja2 templates (`command_reference`, `error_recovery`, `file_association`, `tool_sequence`). These are kept and used by the **legacy synthesizer path** for any rows still flowing through the old code path. The new pipeline emits IR, then the Claude Code compiler renders SKILL.md from the IR — which renders to the same on-disk shape, just from a different source of truth.

### 7.2 MCP server
- Old tools (`extract`, `analyze`, `synthesize`, `update`, `status`) remain registered.
- New tools register on top.
- Per-skill dynamic tools (one per `admitted` skill) come online after the first `m2s curate` run on the new pipeline.

Restart the server after upgrade:

```bash
m2s mcp serve --http :7345
```

### 7.3 Privacy
v0.1.1's redactor is preserved; v0.4 wraps it with the A-MemGuard consensus check. The default `privacy_mode: strict` keeps v0.1.1 behaviour; setting `privacy_mode: permissive` matches the older default.

### 7.4 CI / scripts
If you have CI scripts calling `m2s synthesize`, they continue to work. To migrate them to the new pipeline:

```bash
# Old:
m2s extract && m2s analyze && m2s synthesize && m2s update

# New (functionally equivalent, offline):
m2s extract && m2s abstract && m2s curate

# New (full pipeline with verification, opt-in):
m2s run                          # respects pipeline.stages
```

---

## 8. Known migration edge cases

| Symptom | Cause | Fix |
|---|---|---|
| `m2s init --upgrade` says "no v1 schema detected" | `pragma user_version` unset | run `sqlite3 ~/.mem2skills/mem2skills.db 'pragma user_version=1;'` then retry |
| Legacy skills don't appear under `m2s skill list` | They're in `skills_legacy`, not yet imported | run `m2s init --upgrade --reimport-legacy` |
| Old `staging/*.md` files orphaned | v0.4 staging is IR YAML, not SKILL.md | the files are still on disk for reference; they are not parsed by v0.4 |
| Config keys missing after upgrade | `m2s init --upgrade` is conservative — only inserts missing required keys | manually `m2s config set <key> <value>` for any new defaults you want |
| MCP clients see duplicate tools post-upgrade | Old + new tool sets both registered | this is intentional during migration; remove old ones in v0.4 |

---

## 9. After-migration recommended setup

```bash
# 1. Re-extract sessions (legacy extracted episodes don't have intent tags)
m2s extract --reextract

# 2. Run the full offline pipeline
m2s abstract
m2s curate

# 3. Compile to your active framework
m2s compile claude_code

# 4. Inspect what you got
m2s skill list --status admitted
m2s drift report

# 5. (Optional) Enable verification when you're ready
m2s config set verifier.enabled true
m2s verify --rlvr
```

You should have at least the offline-equivalent of your v0.1.1 library, plus typed IR, MMR-deduplicated curation, and a drift monitor. Verification is a single config flip away.
