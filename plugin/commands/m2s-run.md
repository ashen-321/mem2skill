---
description: Run the memory-aware mem2skills pipeline — extract, analyze, synthesize
allowed-tools:
  - Bash
  - Read
---

# /m2s-run

Run the memory-aware mem2skills pipeline and report results.

```bash
m2s extract --include-memory
m2s analyze --include-memory
m2s synthesize
m2s update
```

After completion, run `m2s status` to show updated counts. Summarize what changed: new sessions extracted, patterns discovered, skills created.
