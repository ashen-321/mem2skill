---
description: Review staged skills — promote or reject them
allowed-tools:
  - Bash
  - Read
  - Glob
---

# /m2s-review

1. Run `m2s status` to see current skill counts.
2. Query the database for staged skills:

```bash
sqlite3 ~/.claude/mem2skills/mem2skills.db "SELECT skill_id, skill_name, score, created_at FROM skills WHERE state='staged' ORDER BY score DESC"
```

3. Run `m2s graph audit` and note which skill_ids it blocks, and why. `m2s promote` is
   the manual path, so it does not consult the graph gate that autonomous promotion
   goes through — a blocked skill has to be surfaced here instead.
4. For each staged skill, show its name, score, creation date, and any audit verdict
   against it.
5. Ask the user which skills to promote or reject.
6. For promoted skills, run `m2s promote <skill_name>`.

If no skills are staged, inform the user and suggest running `m2s run` to generate new skills.
