# Obsidian User Guide

`m2s obsidian sync` exports everything mem2skills has learned — memories, patterns,
skills, Skill IRs, and projects — into an [Obsidian](https://obsidian.md/) vault as
wikilinked Markdown notes. Obsidian's graph view then shows the derivation chain
(**memory → pattern → skill → project**) as a browsable knowledge graph.

This guide covers day-to-day usage. For the design rationale, integration surfaces
investigated, and privacy architecture, see
[obsidian_integration.md](obsidian_integration.md).

## Prerequisites

- mem2skills initialized with data: `m2s init && m2s extract` (and ideally `m2s run`)
- [Obsidian](https://obsidian.md/download) installed, with a vault created
  (Obsidian → *Create new vault*, or use an existing one)
- For live mode only: the **Local REST API** community plugin (see
  [Live mode](#live-mode-sync-into-a-running-obsidian-instance))

Obsidian does not need to be running for the default files-mode sync.

## Quick start

```bash
# 1. Tell mem2skills where your vault is (one-time)
#    Edit ~/.claude/mem2skills/config.yaml:
#      obsidian:
#        vault: ~/Documents/MyVault

# 2. Export the knowledge graph
m2s obsidian sync

# 3. Open the index note in Obsidian
m2s obsidian open
```

Then open the graph view in Obsidian (Ctrl/Cmd+G) — the `mem2skills/` neighborhood
shows every memory, pattern, and skill linked to its evidence.

You can also skip the config edit and pass the vault directly:

```bash
m2s obsidian sync --vault ~/Documents/MyVault
```

## What gets created

All notes live under one subfolder inside your vault (default `mem2skills/`), so your
own notes are never touched:

```
<vault>/mem2skills/
├── Home.md                        # index: counts + links to every note
├── Projects/<project>.md          # one hub per project, linking its memories
├── Memories/<slug>-<hash8>.md     # one per memory entry
├── Patterns/<slug>-<id8>.md       # one per discovered pattern
└── Skills/<name>.md               # one per skill (v0.1) and Skill IR (v0.4)
```

Names are deterministic — memory notes are suffixed with 8 chars of their content
hash, pattern notes with 8 chars of their pattern ID — so re-syncs keep note
identities (and your backlinks to them) stable.

Every note has typed YAML frontmatter and outgoing wikilinks. A memory note looks
like:

```markdown
---
kind: memory
entry_type: rule
project: my-api
first_seen: '2026-01-05'
last_seen: '2026-07-02'
tags:
- mem2skills/memory
- mem2skills/rule
---
<!-- managed by mem2skills; edits will be overwritten on sync -->

## Never commit generated fixtures
...

## Links
- [[mem2skills/Projects/my-api|my-api]]
- [[mem2skills/Patterns/fixture-hygiene-a1b2c3d4|fixture-hygiene-a1b2c3d4]]
```

Frontmatter by note kind:

| `kind` | Extra fields | Tags |
|--------|-------------|------|
| `memory` | `entry_type` (rule/pattern/preference/reference), `project`, `topic`, `first_seen`, `last_seen` | `mem2skills/memory`, `mem2skills/<entry_type>` |
| `pattern` | `pattern_type`, `status`, `source_type`, `frequency`, `score`, `first_seen`, `last_seen` | `mem2skills/pattern`, `mem2skills/<pattern_type>` |
| `skill` | `state` (staged/active/retired), `tier`, `score`, `frequency`, `successor` (when merged into another skill) | `mem2skills/skill`, `mem2skills/<state>` |
| `skill-ir` | `description`, `intent_cluster`, `status`, `version`, `requires_network` | `mem2skills/skill-ir` |
| `project` | — | `mem2skills/project` |
| `index` | — | `mem2skills/index` |

Skill notes also include a `## Lineage` section listing every lifecycle
transition (timestamp, `from_state → to_state`, reason). When a skill was merged
into a survivor, the lineage entry wikilinks to the successor's note and the
frontmatter carries `successor:` — so retired → survivor edges show up in the
graph view.

## Browsing and querying

- **Start at `mem2skills/Home`** — it links to every synced note.
- **Graph view** (Ctrl/Cmd+G): use *Groups* with a search like `path:mem2skills/Skills`
  to color skills differently from memories. On any skill note, the **local graph**
  (Ctrl/Cmd+G on the note, or the side panel) shows its evidence neighborhood.
- **Backlinks**: open a pattern note and its backlinks pane lists every memory that
  evidenced it and every skill derived from it.
- **Search** with tags or properties:
  - `tag:#mem2skills/skill` — all skills
  - `tag:#mem2skills/rule` — all rule-type memories
  - `["state":staged]` — skills awaiting review (property search)
  - `["kind":pattern] ["pattern_type":error_recovery]` — error-recovery patterns
- **Dataview** (community plugin, optional) turns frontmatter into dashboards:

  ```
  TABLE state, tier, score
  FROM #mem2skills/skill
  SORT score DESC
  ```

Reviewing staged skills this way pairs naturally with `m2s promote <name>` back in
the terminal.

## Auditing the graph (`m2s graph audit`)

The same graph is also read as a validator. Five structural checks (KG1–KG5) run over
it and report which staged skills a *blocking* check would stop from being promoted:

```bash
m2s graph audit            # per-check counts, blocked skills with reasons
m2s graph audit --json     # machine-readable summary
m2s graph audit --record   # also persist the verdicts to the graph_audits table
```

It needs **no vault**: the audit walks the note graph the exporter builds in memory,
so it never reads (or is confused by) a file you edited in Obsidian. What it walks is
exactly what you walk in the graph view, which makes the two views cross-checkable —
if KG2 reports an unresolvable link for a skill, following that skill's links in
Obsidian lands you on the same missing note.

| id | asserts | mode |
|----|---------|------|
| KG1 | the skill has a pattern edge, and that pattern reaches a memory (or the skill reaches a project) | blocking |
| KG2 | every wikilink the skill's note emits resolves to a note that exists | blocking |
| KG3 | no `rule`-type memory within 2 hops prohibits a token in the skill's tool sequence | blocking |
| KG4 | how many distinct projects corroborate the skill | advisory |
| KG5 | no `active` skill note links to a `retired` one (corpus-level) | advisory |

Run it before a manual `m2s promote` — that path deliberately bypasses the gate, so
the audit is how you see what the autonomous path would have refused (`/m2s-review`
runs it for you). When `learning.enabled` is `true`, the blocking checks veto
evidence-based promotion inside `m2s learn`; see
[Obsidian integration §4.1](obsidian_integration.md#41-the-graph-as-an-assurance-factor-m2s-graph-audit).

## Syncing

### Files mode (default)

```bash
m2s obsidian sync                 # uses obsidian.vault from config
m2s obsidian sync --vault PATH    # or override on the command line
```

Files mode writes Markdown directly into the vault folder. Obsidian (if running)
picks the changes up immediately via its file watcher; if it isn't running, the notes
are there next time you open it.

- **Idempotent** — unchanged notes are skipped (`✓ Synced 0 notes (3902 unchanged) via files`),
  so repeated syncs cause no churn in Obsidian or in a vault under git.
- **One-way** — the vault is a rendered view of the database. Manual edits to a
  managed note (they all carry the `managed by mem2skills` marker) are overwritten on
  the next sync. Keep annotations in *your own* notes and link to the managed ones;
  backlinks survive re-syncs because note names are stable.
- **Never deletes** — notes for retired or renamed items are not removed. For a clean
  rebuild: `rm -rf <vault>/mem2skills && m2s obsidian sync`.

Re-run `m2s obsidian sync` after each pipeline run (`m2s run`) to keep the graph
current.

### Live mode (sync into a running Obsidian instance)

Live mode drives a **running** Obsidian app through the
[Local REST API](https://github.com/coddingtonbear/obsidian-local-rest-api) community
plugin — useful when the vault path isn't directly writable from where m2s runs, and
it lets `m2s obsidian open` focus notes in the UI.

One-time setup:

1. In Obsidian: *Settings → Community plugins → Browse* → install and enable
   **Local REST API**.
2. Copy the API key from the plugin's settings page.
3. Export it in your shell (the key is read from the environment, never stored in
   config): `export OBSIDIAN_API_KEY=<your key>`
4. Pick a transport — either enable the plugin's **non-encrypted (HTTP) server**
   (matches the default `base_url: http://127.0.0.1:27123`), or point config at the
   always-on HTTPS port:

   ```yaml
   obsidian:
     rest_api:
       base_url: https://127.0.0.1:27124
       verify_tls: false   # the plugin ships a self-signed localhost certificate
   ```

Then:

```bash
m2s obsidian sync --via rest
```

Note: REST mode PUTs every note on each sync (no unchanged-skip); prefer files mode
for large corpora.

## Opening notes from the CLI

```bash
m2s obsidian open                       # opens mem2skills/Home
m2s obsidian open Skills/docker-debug-flow
```

If `OBSIDIAN_API_KEY` is set and Obsidian is running, the note is focused via the
REST API. Otherwise the command prints an `obsidian://open?...` URI you can launch
(e.g. `xdg-open '<uri>'` on Linux — requires the Obsidian URI handler to be
registered, which the desktop package normally does at install time).

## Compiling Skill IRs to notes

Independent of the full vault sync, the v0.4 compile stage can emit individual Skill
IRs as vault-ready notes:

```bash
m2s compile --ir-dir ir/active --out dist/ --framework obsidian
# → dist/obsidian/<skill-name>.md
```

`--framework all` includes obsidian alongside claude_code, mcp, langgraph, crewai,
and letta. Drop the emitted files into any vault folder; `m2s obsidian sync` already
covers IRs stored in the database, so `compile` is mainly for exporting curated IR
directories.

## Configuration reference

All keys live under `obsidian:` in `~/.claude/mem2skills/config.yaml`:

| Key | Default | Description |
|-----|---------|-------------|
| `obsidian.vault` | `null` | Vault root directory. Required for files mode (or pass `--vault`). |
| `obsidian.folder` | `mem2skills` | Subfolder inside the vault owned by mem2skills. |
| `obsidian.rest_api.base_url` | `http://127.0.0.1:27123` | Local REST API endpoint (HTTPS variant: `https://127.0.0.1:27124`). |
| `obsidian.rest_api.api_key_env` | `OBSIDIAN_API_KEY` | Name of the environment variable holding the API key. The key itself is never written to config. |
| `obsidian.rest_api.verify_tls` | `false` | Set `false` to accept the plugin's self-signed localhost certificate. |

## Privacy

The vault is treated as a persistence boundary (Obsidian Sync could replicate it to
other devices), so **every** note body and frontmatter value passes through the same
redaction pipeline as the database: secret redaction (48 patterns + entropy filter)
and path/username anonymization, honoring your `privacy.*` config. Note *filenames*
are sanitized the same way.

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `⚠ Database not initialized` | Run `m2s init` (then `m2s extract`) first. |
| `✗ No vault path` | Set `obsidian.vault` in config or pass `--vault PATH`. |
| `✗ Vault directory not found` | The path must already exist — create the vault in Obsidian first. |
| `✗ No API key in $OBSIDIAN_API_KEY` | Enable the Local REST API plugin and `export OBSIDIAN_API_KEY=<key>`. |
| `Cannot reach Obsidian Local REST API` | Obsidian isn't running, the plugin is disabled, or `base_url` points at the wrong port/scheme. |
| Certificate errors in REST mode | Use `verify_tls: false` (self-signed localhost cert) or switch to the HTTP port. |
| Notes don't appear in Obsidian | The configured vault path isn't the vault Obsidian has open — check `obsidian.vault`. |
| My edits to a note disappeared | Notes with the `managed by mem2skills` marker are regenerated; keep annotations in separate linked notes. |
