# Obsidian Integration: Rationale, Feasibility, and Design

**Status**: Implemented (v0.4.0-dev) — `src/mem2skills/adapters/obsidian.py`, `m2s obsidian sync|open`,
`m2s compile --framework obsidian`.

This document records the investigation behind storing mem2skills **memories** and **skill
extracts** in an [Obsidian](https://obsidian.md/) vault as a wikilinked knowledge graph, and the
adapter that interacts with a local Obsidian instance. For setup and day-to-day usage, see the
[Obsidian User Guide](obsidian_user_guide.md).

---

## 1. Rationale

mem2skills already produces exactly the artefacts a personal knowledge graph is made of:

| mem2skills object | Table | Natural vault representation |
|---|---|---|
| Memory entry (rule / pattern / preference / reference) | `memory_entries` | One Markdown note with typed frontmatter |
| Discovered pattern | `patterns` | Note linking back to the memories/sessions that evidenced it |
| Skill (v0.1 registry) | `skills` | Note linking to its source pattern, with lifecycle state |
| Skill IR (v0.4) | `skill_ir` | Note rendering the typed IR (procedure, provenance, verification) |
| Project | `sessions.project_name` | Hub note aggregating everything learned per project |

Today this derivation chain (**memory → pattern → skill → project**) is only visible through SQL.
Obsidian's graph view derives a knowledge graph *for free* from `[[wikilinks]]` between plain
Markdown files, which gives us:

1. **Inspectability** — a human can audit *why* a skill exists by walking backlinks from the
   skill note to the patterns and memory entries that produced it. This complements the
   provenance story of the AAAI paper (episodes → IR) with a browsable artifact.
2. **Curation UX** — reviewing staged skills (`m2s review`) becomes reading a note; annotating,
   tagging or linking notes is native Obsidian workflow. Local graph view shows each skill's
   evidence neighborhood.
3. **Longevity & portability** — the vault is plain Markdown on disk. No lock-in: the export is
   useful even without Obsidian (any Markdown tool, grep, git).
4. **Alignment with local-first privacy** — Obsidian is a local application operating on local
   files; nothing leaves the machine. This matches mem2skills' "entirely local" contract
   (README §Privacy). The optional Obsidian Sync service is end-to-end encrypted, but because a
   vault *may* be synced to other devices, the adapter treats the vault as a persistence
   boundary and **redacts everything it writes** (see §5).
5. **Closing the loop (future)** — `MemoryDiscovery` already scans `*/memory/*.md` files
   (`core/memory.py`). A vault folder can later become a *source* of memories, making Obsidian
   both the store and the editor of the memory corpus.

## 2. Feasibility — integration surfaces investigated

### 2.1 What github.com/obsidianmd actually offers

The Obsidian **application is proprietary** (free for personal *and* commercial use per
[obsidian.md/license](https://obsidian.md/license)); its source is not on GitHub. The org hosts
the ecosystem instead (survey of the 14 public repos, 2026-07):

- **`obsidian-api`** — TypeScript type definitions for the *in-app plugin API*. Plugins run
  inside Obsidian's Electron process and are written in TS/JS. A Python process cannot use this
  API directly; it is not a remote-control surface.
- **`obsidian-sample-plugin`**, **`eslint-plugin`**, **`obsidian-sample-theme`**,
  **`obsidian-developer-docs` / `obsidian-plugin-docs`** — plugin/theme development scaffolding.
- **`jsoncanvas`** — the open (MIT) [JSON Canvas](https://jsoncanvas.org) format for `.canvas`
  files. Relevant future option for rendering a skill-derivation diagram as a canvas.
- **`obsidian-importer`**, **`obsidian-clipper`**, **`obsidian-releases`**,
  **`obsidian-help`**, **`obsidian-translations`**, **`obsidian-headless`** (CLI Sync client),
  **`obsidian-maps`** — not integration surfaces for us.

**Consequence**: there is no official REST API or Python SDK. The viable surfaces for an
external tool are the ones below.

### 2.2 Surface A — direct vault file I/O (chosen as default)

An Obsidian vault is a plain folder of Markdown files; `.obsidian/` holds app config. Obsidian
watches the filesystem and live-reloads externally-changed notes. The knowledge-graph semantics
are entirely file-level:

- **Wikilinks** `[[path/to/note|alias]]` create graph edges (rendered in graph view + backlinks).
- **YAML frontmatter** ("properties") carries structured metadata; `tags` and `aliases` are
  recognized keys.
- Folders have no semantic meaning; names must avoid `\ / :` (and `# ^ [ ] |` break link text).

Feasibility: **trivial and robust** — stdlib-only, works whether or not Obsidian is running,
testable with a temp directory, zero new dependencies (repo policy: `click`, `pyyaml`, `jinja2`
only). This is why prior art such as `obsidiantools` and the direct-file MCP servers use it.

### 2.3 Surface B — Local REST API community plugin (chosen as optional live mode)

[`coddingtonbear/obsidian-local-rest-api`](https://github.com/coddingtonbear/obsidian-local-rest-api)
(MIT) is the de-facto standard for driving a **running** Obsidian instance; it is the backbone
of most Obsidian MCP servers (e.g. `MarkusPfundstein/mcp-obsidian`). Verified surface:

- **Ports**: HTTPS `127.0.0.1:27124` (self-signed cert), optional HTTP `127.0.0.1:27123`.
- **Auth**: `Authorization: Bearer <api key>` (key shown in plugin settings); `GET /` is an
  unauthenticated health/status probe.
- **Endpoints used by our adapter**: `PUT /vault/{path}` (create/update note),
  `POST /open/{path}` (focus a note in the UI). Also available: `PATCH` (heading/block/
  frontmatter targeting), `POST /search/simple/`, `/commands/`, periodic notes, and an MCP
  endpoint at `/mcp/`.

Feasibility: **good, with caveats** — requires the user to install/enable the plugin and paste
an API key; the HTTPS port uses a self-signed certificate (client must trust it or skip
verification for 127.0.0.1). Value over file I/O: works when the vault path is unknown or not
directly writable, triggers immediate indexing, and can drive the UI (`open`). The adapter
treats it as an *optional transport*, selected via `--via rest`, with the API key taken from an
environment variable (never the config file).

### 2.4 Surface C — `obsidian://` URI scheme (used for `open` fallback)

Obsidian registers a custom URI protocol
([help.obsidian.md → Obsidian URI](https://obsidian.md/help/Extending+Obsidian/Obsidian+URI)):
`obsidian://open?vault=<name>&file=<path>`, `obsidian://new?...&content=...&append`,
`obsidian://search?...`. One-way, requires the app installed and the protocol registered (on
Linux this needs a `.desktop` handler — "a much more involved process" per the docs), values
must be URL-encoded.

Feasibility: **fine for "open this note", wrong for bulk writes** (payload-in-URL, no result
channel). The adapter prints/launches an `obsidian://open` URI when REST is unavailable.

### 2.5 Surface D — writing our own Obsidian plugin (rejected for now)

A TypeScript plugin (via `obsidian-api`) could render richer views inside the app, but would be
a second codebase in another language, distributed through `obsidian-releases` review. Nothing
in the current requirement (store memories/skills as a graph; interact with a local instance)
needs in-app code. Revisit only if we want live dashboards beyond what notes provide.

### 2.6 Licensing

No constraint on any chosen surface: vault files are the user's own data; the Local REST API
plugin and JSON Canvas are MIT; Obsidian itself is free for personal and commercial use (the
app's proprietary license governs the app binary, not files we write into a vault).

## 3. Advantages (why this beats the status quo)

1. **Graph-native provenance** — backlinks + graph view turn `memory_entry_ids` /
   `pattern_id` / `skill_ir` joins into something a human actually explores. Broken-link count
   is even a checkable graph-integrity metric (we assert 0 in tests).
2. **Zero-dependency, deterministic export** — same stdlib + PyYAML stack as the rest of the
   repo; notes are content-hashed so re-syncs are idempotent (no churn in Obsidian, no noisy
   git diffs for vault-under-git users).
3. **Better skill review** — staged vs active vs retired skills are visible as note properties;
   Obsidian search/filters (`tag:#mem2skills/skill`) become curation queries.
4. **A second life for memories** — memory entries stop being invisible DB rows and rejoin the
   user's actual note-taking environment, linked to the projects they came from.
5. **Interoperability** — the vault works with the whole Obsidian plugin ecosystem (Dataview
   queries over our frontmatter, Canvas boards, publish/sync) with no extra work from us.

## 4. Design implemented

```
m2s obsidian sync            m2s compile --framework obsidian
        │                                │
        ▼                                ▼
ObsidianVaultExporter          compile(SkillIR) → CompiledArtefact (one note)
  (queries mem2skills.db)
        │  VaultNote objects (frontmatter + body + wikilinks)
        │  every string → Redactor (anonymize_path + redact)
        ▼
 ┌─ files mode (default): write under <vault>/<folder>/…, skip unchanged
 └─ rest mode (--via rest): PUT /vault/<path> on a running instance
```

Vault layout (all under one configurable subfolder, default `mem2skills/`, so we never touch
user notes):

```
mem2skills/
├── Home.md                  # index note: counts + links to every section
├── Projects/<project>.md    # hub per project
├── Memories/<slug>-<hash8>.md   # one per memory entry  → [[Patterns/…]] [[Projects/…]]
├── Patterns/<slug>.md           # one per pattern       → [[Memories/…]] [[Projects/…]]
└── Skills/<name>.md             # one per skill / skill IR → [[Patterns/…]]
```

- **Frontmatter** carries `kind` (`memory|pattern|skill|skill-ir|project|index`), typed fields
  (entry_type, state, tier, score, status…), and `tags:` (`mem2skills/<kind>`, entry type).
- **Edges** are vault-absolute wikilinks with aliases (`[[mem2skills/Patterns/x|x]]`), immune
  to the user's link-resolution settings and basename collisions.
- **Naming** is deterministic: slugified titles; memory notes get a `-<hash8>` suffix from
  `content_hash` so re-extraction keeps identities stable.
- **Lineage** — skill notes carry a `## Lineage` section rendering the skill's
  `skill_transitions` history (timestamp, `from_state → to_state`, reason). When a retirement
  reason names a successor (`merged into 'x'`), the entry wikilinks to the surviving skill's
  note and the frontmatter gains a `successor:` field, so retired → survivor edges are
  navigable in the graph.
- **Config** (`config.yaml`):

  ```yaml
  obsidian:
    vault: ~/Documents/ObsidianVault   # vault root (required for files mode)
    folder: mem2skills                 # subfolder we own inside the vault
    rest_api:
      base_url: http://127.0.0.1:27123 # or https://127.0.0.1:27124
      api_key_env: OBSIDIAN_API_KEY    # key read from env, never stored
      verify_tls: false                # self-signed localhost cert
  ```

### 4.1 The graph as an assurance factor (`m2s graph audit`)

The export is also consumed as a **structural validator** of the skill-acquisition loop. Five
checks run over the graph the exporter builds *in memory* (`ObsidianVaultExporter.build_graph()`
→ `VaultGraph`); no vault file is read, so the audit works with or without a configured vault.

| id | asserts | mode |
|----|---------|------|
| KG1 | the skill has a pattern edge, and that pattern reaches a memory (or the skill reaches a project) | blocking |
| KG2 | every wikilink the skill's note emits resolves to a note that exists | blocking |
| KG3 | no `rule`-type memory within 2 hops prohibits a token in the skill's `tool_sequence` | blocking |
| KG4 | how many distinct projects corroborate the skill | advisory |
| KG5 | no `active` skill note links to a `retired` one (corpus-level) | advisory |

- **Where it bites.** `learner.promote_by_evidence()` consults the audit *after* the Wilson bound
  and distinct-session checks and *before* the state change, so a blocking failure vetoes an
  autonomous promotion the statistics alone would have allowed. It is a filter on Promote, not a
  new operator — it can only drop a candidate, so the loop's capacity, single-writer and
  monotone-retirement invariants are untouched. Manual `m2s promote` deliberately bypasses it;
  `/m2s-review` runs the audit so a human sees the same verdicts.
- **Where it does not bite.** The audit runs in `m2s learn` (Stop hook), never on the prompt path,
  so the recall latency budget is unaffected. It lives under `learning.graph_gate` inside
  `learning.enabled`, which ships `false`.
- **Traversal excludes `kind: index`.** `Home.md` links to every note; counting it would put every
  node two hops from every other and every reachability check would pass trivially.
- **Verdicts are recomputed, not accumulated.** `graph_audits` (schema v7) is keyed
  `(skill_id, check_id)`; `skill_id = ''` marks a corpus-level row.
- **Known limitation.** Redaction runs *before* the checks see the graph, so KG3 can miss a
  contradiction whose token was scrubbed. It can never invent one.

Measured on a read-only copy of a live registry (1,640 skills / 2,195 patterns / 48 memories →
3,902 notes, 9,537 wikilinks): 96 staged/active skills audited; KG1 70 pass / 26 fail (every
failure a skill whose `pattern_id` no longer resolves — 1,640 rows carry one, 1,564 resolve);
KG2 96/0; KG3 96/0; KG4 advisory on all 96; KG5 clean. Cost: 0.74 s to render the graph, 0.0043 s
for the five checks, 0.85 s for the whole `m2s graph audit` process; `--record` wrote 385 verdict
rows and a second run left 385.

## 5. Privacy at the vault boundary

Per `tasks/lessons.md` ("redaction must run at every persistence boundary"), the vault is a new
persistence boundary — one that Obsidian Sync may even replicate off-machine. The exporter
therefore pipes **every** note body and every string frontmatter value through the configured
`Redactor` (`anonymize_path` first so usernames are learned, then `redact` for secrets +
learned-username scrubbing), mirroring `episode_writer._redact_value`. Tests assert that a
seeded secret and a `/home/<user>` path do not survive into the vault in either transport mode.

## 6. Risks / limitations

- **Local REST API is a community plugin** — pinned to its documented v3 surface
  (`PUT /vault/*`, `POST /open/*`, `GET /`); if it breaks, files mode still works.
- **One-way sync** — edits made in Obsidian are not read back into the DB (adapter overwrites
  managed notes on content change). Mitigation: notes carry a "managed by mem2skills" marker;
  round-tripping via `MemoryDiscovery` is future work. Note that §4.1 does *not* change this: the
  audit reads the graph the exporter builds in memory, never a file the user may have edited.
- **The gate can only see what the export renders.** A provenance fact that the exporter does not
  emit as a wikilink is invisible to KG1–KG3, so export-layer regressions surface as audit
  failures. That is deliberate (one artifact, one truth) but it means a change to note rendering
  is a change to the gate.
- **Vault availability** — files mode requires a reachable vault path; `sync` fails fast with a
  clear message when unset.

## 7. Future work

- Ingest a vault folder as a first-class memory *source* (read user edits back). The *validation*
  half of "closing the loop" now ships as §4.1; this remaining half is still open.
- Emit a `mem2skills.canvas` (JSON Canvas, MIT) visualizing the episode → IR → skill lineage.
- Obsidian **Bases** views over our frontmatter for tabular skill dashboards.
- `PATCH /vault/*` heading-targeted updates instead of whole-note rewrites.
