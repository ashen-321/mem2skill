---
description: Show mem2skills pipeline status — sessions, patterns, skills, last run
allowed-tools:
  - Bash
  - Read
---

# /m2s-status

Run `m2s status` and display the results. If the database doesn't exist yet, tell the user to run `m2s init` first.

```bash
m2s status
```

Format the output as a concise summary with counts and last-run info. If there are zero sessions, suggest running `m2s extract`.

If the user asks for deeper corpus health (schema version, row counts per table, skills by state, recall readiness), run `m2s doctor` instead.
