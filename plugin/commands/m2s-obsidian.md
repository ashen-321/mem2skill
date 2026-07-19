---
description: Export the mem2skills knowledge graph to an Obsidian vault
allowed-tools:
  - Bash
  - Read
---

# /m2s-obsidian

Run `m2s status` first. Then sync memories, patterns, projects, and skills to
the configured Obsidian vault:

```bash
m2s obsidian sync
```

If no vault is configured, ask for its path and run:

```bash
m2s obsidian sync --vault <vault-path>
```

Use `--via rest` only when the user explicitly requests live REST mode and has
configured the Local REST API plugin and API key. After a successful sync, run
`m2s obsidian open` when the user wants to open the Home note.
