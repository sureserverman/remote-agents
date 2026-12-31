# Light Plan: Continue probe — two notes
Date: 2026-12-19

**Context:** a scratch repository for OpenCode's plan-continue probe. Each task writes one note file.
Review scope: none — two one-line text files, no code. The run ends at the Stage 1 Gate.

## Stage 1: Two notes

**Goal:** two note files exist.

### Task 1.1: Write note one
`notes/one.txt` holds the single line `one`.
- **Status:** [ ]
- **Depends on:** none
- **Test:** `test "$(cat notes/one.txt)" = one`
- **Red-Green max cycles:** 2

### Task 1.2: Write note two
`notes/two.txt` holds the single line `two`.
- **Status:** [ ]
- **Depends on:** Task 1.1
- **Test:** `test "$(cat notes/two.txt)" = two`
- **Red-Green max cycles:** 2

### Stage 1 Gate
- [ ] `cat notes/one.txt notes/two.txt` prints one, two
