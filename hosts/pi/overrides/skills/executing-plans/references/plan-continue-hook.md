# Plan continuation — not shipped in this build

Pi has no native Stop hook. This Stage 1 package build does not implement the optional
continuation guard; the run-to-completion guidance and the explicit stop conditions are
the only controls. Do not expect an early stop to be resumed automatically: the run
waits for the owner or a fresh session.

A later build will watch Pi's `agent_before_settle` actionable boundary and request one
bounded continuation only for an eligible owned run, driven by the core classifier
(`hooks/plan_continue_classify.py`) and a durable per-run counter. Cancellations, aborts,
owner decisions, `ACTION NEEDED`, blocked, held, handoff, finished runs, malformed state,
timeouts and counter-write failures will always allow the stop, and injected text stays
sanitized and bounded.
