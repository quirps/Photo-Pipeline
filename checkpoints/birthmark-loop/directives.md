# Directives for the gold evaluation loop

The loop reads this file and includes it in each checkpoint.

Current direction:

- Iterate on marked failures until the gold quality pass rate is >= 95%.
- Priority order: product damage / removed features -> background objects remaining -> cookware/cables backdrop patches -> close-up washout -> hanger/outline.
- Do not enable GPU, dynamic warming, or production default changes until the full gold guard passes.
- Keep checkpoints updated after every iteration; missing images must never stall a run.

Add new priorities, constraints, or case-specific notes below this line.

- Target sets stay small: the marked feedback cases plus a few controls, never
  more than 50 tags; use fewer (5-15) when testing one specific failure mode.
- Keep a variety of failure modes in the set; rotate strategy hypotheses every
  iteration and log them in `strategies.md` (kept / rejected / evidence).
- Never count a score win that deletes a product part the rembg mask missed;
  check `product_delta_mean` blind spots visually on changed cases.
- Run the full 441-case gold guard only when keeping a strategy, not per probe.
