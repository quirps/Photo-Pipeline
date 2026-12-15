# Directives for the gold evaluation loop

The loop reads this file and includes it in each checkpoint.

Current direction:

- Iterate on marked failures until the gold quality pass rate is >= 95%.
- Priority order: product damage / removed features -> background objects remaining -> cookware/cables backdrop patches -> close-up washout -> hanger/outline.
- Do not enable GPU, dynamic warming, or production default changes until the full gold guard passes.
- Keep checkpoints updated after every iteration; missing images must never stall a run.

Add new priorities, constraints, or case-specific notes below this line.
