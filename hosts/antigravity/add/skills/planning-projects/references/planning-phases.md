# Clarification, triage and research

> Read by `../SKILL.md` § Phase -1 to § Phase 0. Paths in this file are relative to this
> references folder.

## Phase -1 — Clarification

Before researching or planning anything, make sure you understand what the user actually wants.
Read the repo first.
Then ask only what would change the plan and the repo cannot answer: scope, target environment, constraints, success criteria.
State an inferred answer as an assumption, and do not ask it.
Batch the questions in the host's question tool, each multiple choice with the recommended option first.
The option marked Recommended is the smallest one that meets the request as the owner wrote it.
An option that adds scope says what it adds, in tasks or stages, and carries the mark only when the request asks for it.
Stop once you know enough not to build the wrong thing.
If the prompt is specific enough to plan against, skip straight to Phase -0.5.
The questions execution would stop for wait for § Ask execution's questions now.

### Ask execution's questions now

Execution stops to ask the owner at named points: the branch, a destructive command, a
secret, the merge. Most of those answers are known before Stage 1, so ask them here, not
mid-run. **Once the draft exists and before it is presented**, sweep it against the catalog
in `owner-decisions.md`: every point the draft reaches is a question. Ask them
in **one batched round** — up to four per prompt, each multiple choice with the recommended
option first — and a follow-up round only for what the answers raise. Record each answer in
the plan's `## Owner decisions` as `OD-N`: the owner's words quoted and dated, naming the
case it covers. A declined question is recorded `ask at execution`; a plan that reaches no
point records `none`. An entry covers only the case it names; execution still stops on
anything else (`../../executing-plans/SKILL.md` § Stop conditions).

---

## Phase -0.5 — Format triage

Once the request is clear enough to size, pick the **format** before you plan.

| Format | Trigger | What you produce |
|--------|---------|------------------|
| **Direct** | ≤ ~2 tasks, one session, no staging value | **No plan file.** Recommend direct execution with a test and a commit, then stop — do not run Phases 0–5. |
| **Light** | Single stage, 2–5 tasks, one session, one stack, low risk | A Light plan per `light-plan-format.md` (`*-light-plan.md`) |
| **Standard** | Everything between Light and Master | The full staged plan (Phases 0–5) |
| **Master** | > ~6 stages / ~25 tasks, or ≥2 independently shippable workstreams | A master plan + sub-plans (Phase 2.5, `master-plan-format.md`) |

**Size each request, not the batch.** A prompt often carries several independent asks, and
the ladder applies to **each item on its own**: the tweaks are not larger for having arrived
in the same sentence as something that is. So triage may return a **split verdict** — some
items executed Direct, the remainder planned at whatever format the *remainder alone* warrants
(`Format: Split — items 1, 4, 5 Direct; items 2, 3 Light`). Escalation to Master requires the
**plannable remainder** to cross Phase 2.5's thresholds by itself, never the raw item count.
**Split only where the items are genuinely independent:** items sharing a file, a migration,
or a behavior contract are one item for triage purposes however separately they were phrased.

**How to triage:**

- **Direct is the off-ramp.** If the job is a couple of tested edits in one sitting, say so
  and execute it directly — the skill is allowed to decline to plan. Still write a test and
  commit, and still do a quick backlog-title check before you start (the one Phase 0 step
  Direct keeps — silently redoing a tracked item is the same planning bug at any size).
- **Light** is real-but-small work: one coherent stage, no fan-out, no cross-session handoff
  (`light-plan-format.md`).
- **Standard** is the default staged plan authored by Phases 0–5 of this skill.
- **Master** is the existing decomposition path; **Phase 2.5 is the sole authority on the
  Standard→Master decision** — this table only points at it, it does not restate the rule.

**Record the call.** State the chosen format and the trigger that selected it in one line at
the top of the plan you produce (`Format: Light — single stage, 4 tasks, one session`). A
Standard or Master plan may omit the line (they are the unmarked default); a Light plan should
carry it. **A split verdict always carries the line** — it names which items left the plan
entirely, and that is the half a reader cannot reconstruct from the plan file.

**When in doubt, round up — per item, never per batch.** A *single job* on the Light/Standard
or Standard/Master boundary takes the heavier format; a batch does not, because rounding up
there charges every small item for the largest item's container. The user can always override
in either direction.

Why each boundary sits where it does, and a worked example of the per-item rule: `format-triage.md`.

---

## Light plans

If Phase -0.5 selected **Light**, do not run the full Phase 0–5 apparatus. Author a
single-stage plan per `light-plan-format.md` — the authoritative spec — through
this compressed path. The deltas from the Standard flow:

- **Research is proportionate, not a mandated section.** A 1–3 sentence **Context** line
  replaces the Research Summary. **The backlog scan still runs** — a Light plan that silently
  duplicates an open backlog item is the same planning bug at any size;
  fold in matches with `Closes BL-NNN`. Likewise, if `docs/workflows/` exists and the change
  touches a documented flow, still declare `Changes/Removes WF-NNN` on the task — behavior
  contracts don't get a size exemption.
- **Preflight collapses into the gate.** There is no Preflight section; "baseline tests pass"
  lives as a bullet inside the single `### Stage 1 Gate`.
- **No Risk / Rollback / Blocks / Dispatch fields.** Keep `Depends on` only where a task
  genuinely consumes a prior task's output.
- **Output location is unchanged.** Same records-home resolution as any plan
  (`../SKILL.md` § Output location). Filename ends in `-light-plan.md` (and its first heading is
  `# Light Plan:` — either one lets `executing-plans` detect the format).
- **Use the Light checklist**, not the full one (`../SKILL.md` § Checklist — Light plans).

If while authoring you find the job needs a second stage or a 6th task, stop treating it as
Light: re-issue it as a Standard plan (the upgrade rule in `light-plan-format.md`).
Don't stretch the Light format past its bounds.

---

## Phase 0 — Research

Before writing a single task, gather the technical facts. Plans built on assumptions fall apart mid-build when the API doesn't work the way you imagined or the library dropped that feature two versions ago.

### Online sources

Use search_web to pull documentation for every technology in scope: API formats, SDK
methods and config schemas; version-specific behavior — don't assume, check, since a method
that exists in v3 may not exist in v2; known limitations, gotchas, deprecations and breaking
changes; community patterns.

If the project uses a library or framework, use `search_web` to fetch current documentation rather than relying on training data that may be months old.

### Linked notes

If the project has linked notes (a notes folder or tool it already uses), search them for prior
decisions on this topic (ADRs, design docs), architecture notes that constrain the approach, and
related past work — what was tried, what worked, what didn't.

Check the project's existing plans for prior design decisions: `<records home>/plans/` (`../SKILL.md` § Output location; by default `<repo>/docs/plans/`).

### Decisions scan

Call the `decisions` skill's `relevant` operation — it digests the project's register and any further register the configured records resolver lists, in one step.

- A task that would contradict an accepted decision is a planning bug. Either the plan supersedes the decision deliberately — say so on the task with a `Supersedes` citation, and the executor records the supersede at close-out — or the task is re-scoped.
- A plan that *creates* a binding constraint should add a task to record it (`decisions add`), so the next plan inherits the reason rather than rediscovering it.
- **Superseded entries in the digest are still informative.** They record an approach already tried and abandoned; re-proposing it is the failure they exist to prevent.

**On a brand-new project** there is no `decisions.md` yet — that is expected, not a reason to skip the scan. Any register the records resolver lists still binds the project. Record the state in the plan (`project register: absent — new project`) and carry the listed registers forward.

**Write the findings into the plan.** The scan's output goes in a `## Decisions in force` section directly below the Research Summary — a constraint discovered at planning time that isn't recorded there is a constraint the executor will never see. Use non-checkbox bullets (a raw `- [ ]` outside Preflight/Gate blocks becomes a false backlog candidate in backlog unify). Record what was consulted, so a reader can tell **"nothing binds this scope"** from **"nobody looked"**. When nothing applies, say so explicitly; the literal form of that section, and why these entries beat a plan's own summary, are in `research-scans.md`.

### Backlog scan

Call the `backlog` skill (`read` or `list`) and check the backlog (`<records home>/backlog.md`) for open entries that touch the new plan's scope — same component, same tags, or named in `Source`. For each match:

- If the new plan naturally subsumes the item, fold it in and reference the ID on the relevant task (`Closes BL-NNN`) so `executing-plans` can remove it on Close-out.
- If not, leave it deferred and note in the Research Summary why it stays out.

A new plan that silently duplicates an open backlog item is a planning bug — the scan is how you catch it.

### Workflow-spec scan

If `docs/workflows/` exists, read the files whose scope touches the plan. They are the project's behavior contracts and dictate what the plan must preserve, change, or extend:

- A task that intentionally alters a documented behavior must declare it on the task line: `Changes WF-AUTH-003 — passwordless replaces bcrypt branch`.
- A task that removes a documented behavior must declare it: `Removes WF-AUTH-007`.
- A task that adds a new user-visible flow must add a corresponding capture/extend step to the plan so the spec doesn't fall behind code.

Plans that touch the codebase without referencing any in-scope WF-ID either (a) genuinely don't change documented behavior, or (b) are missing a declaration. Be explicit about which.

**Redesign-from-handoff plans** (via `applying-design-handoff`) make behavior changes *the
rule, not the exception*: the design wins, but every behavior change is still declared on its
task, each new design screen adds a capture step, and the stage carries a
**reconciliation/sign-off task** that gets the user's explicit approval before any destructive
behavior change is applied (`research-scans.md`).

### Architecture doc scan

If the `architecting-projects` skill produced an architecture doc for this topic
(`<records home>/plans/YYYY-MM-DD-<topic>-architecture.md`), it is the authoritative structure the plan builds — read it before
writing any task:

- **Structure-creating tasks MUST cite the ARCH-ID they implement** on the task line
  (`Creates ARCH-01 tree`, `Implements ARCH-03 RemoteStore boundary`). A task that
  invents structure not present in the doc is either missing a citation or
  contradicting an approved decision — resolve which before presenting the plan.
- **Emit the conformance gate:** the plan's final stage gate includes the check
  `- [ ] **(judgment)** Built structure conforms to the architecture doc (ARCH-NN tree
  matches, ARCH-NN boundaries respected — list the IDs actually in scope)`. The marker is
  required, not optional — it marks a reading the **executor** performs.
- **Decomposed projects (Phase 2.5):** each *sub-plan* that creates structure carries its own
  ARCH-ID citations and its own conformance check in its own final stage gate
  (`research-scans.md`).
- The plan must not silently deviate from the doc. A deviation discovered during
  planning goes back to the user (the architecture was explicitly approved); the doc
  is then revised — ARCH-IDs are stable, revisions append rather than renumber.

No architecture doc for a plan with obvious structural surface? State it explicitly in
the Research Summary ("no architecture doc — structure decided inline") rather than
leaving the reader to wonder whether one was consulted.

### Citing decisions on tasks

Decisions use the **same citation mechanism as `ARCH-NN`** — deliberately, so
`executing-plans` needs no special handling for either:

- **A task constrained by a decision cites it:** `Honors DEC-NNN` on the task line. This
  is what carries the constraint from the register to the person (or agent) implementing
  the task, who may never read the register itself.
- **A task that deliberately overrides one cites it with a reason:**
  `Supersedes DEC-NNN — the library dropped streaming in 4.0`. The citation is what
  makes the override *auditable* rather than silent, and it is the executor's instruction
  to record the supersede at close-out.
- **Emit the conformance gate:** the plan's final stage gate carries
  `- [ ] **(judgment)** No change contradicts a decision in force (DEC-NNN — list
  the IDs actually in scope); any Supersedes citation has been recorded via decisions
  supersede`. The marker is **required**, not optional — and, like the architecture
  conformance line, read by the executor.
- **A citation restates the constraint** in the entry's own words. A decision
  sourced from an audit never brings the report body into the plan.

An uncited change that contradicts an accepted decision is a **gate failure** in
`executing-plans`, not an advisory — silently violating a recorded decision is the exact
failure the register exists to prevent.

### Project context

Read the codebase before planning against it:

- Existing patterns, conventions, file structure — the plan should fit, not fight
- Dependencies already in use — don't introduce a second HTTP client when one is already there
- Test patterns already established — match the existing test framework and style
- CI/CD pipeline — understand what runs on push so you can write tests that work in CI

### Research summary

Compile findings into a **Research Summary** at the top of the plan document. Every task below should trace back to something learned here. If a task can't be grounded in research, that's a signal you need to research more before planning it.

---

