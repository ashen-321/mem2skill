# Annotation Guidelines: Pattern Transferability

You are judging patterns mined from a software agent's session logs.

**Question per item:** would this pattern, packaged as an agent skill, help the
same agent on *future tasks in other projects*? Answer `yes` or `no` in the
`transferable` column of `patterns_blind.csv`. Use `notes` for uncertainty.

Mark **yes** when the pattern captures:
- a build / test / deploy / debugging procedure (e.g., a test invocation with
  its typical repair loop);
- a classified error-recovery routine (a recognizable error type with a
  recovery sequence);
- a multi-tool orchestration or research workflow that recurs across projects.

Mark **no** when the pattern is:
- routine shell navigation or file viewing;
- a generic read-edit loop with no distinguishing procedure;
- a file co-edit that is specific to one repository's layout;
- a user preference about style or workflow (belongs in memory, not skills).

Rules: work independently; do not discuss items with other annotators until
all sheets are submitted; judge only from the descriptor shown. There are 150
items; expect 60-90 minutes.

Analysis protocol (pre-registered): with 2-3 completed sheets we compute
inter-annotator agreement (Cohen's or Fleiss' kappa) and the gate's precision
and recall against the annotator majority (`answer_key_gate.json` holds the
gate's decisions; annotators must not see it).
