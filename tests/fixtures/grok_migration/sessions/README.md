# Grok session records

One folder per session, each with the `meta.json` Grok Build 2.0.25 writes under
`~/.grok/agent-host/sessions/<id>/`. The fields and their types are those of the 18 records read
on the development host on 2026-12-22; every value here is invented.

| id ends in | record |
|---|---|
| 1, 2 | a finished turn in `alpha`; 2 is newer and its title spans two lines |
| 3 | a finished turn in `beta` |
| 4 | no finished turn: Grok writes neither `title` nor `updatedAtMs` |
| 5 | two folders |
| 6 | archived |
| 7 | a finished turn and no title |

Linked, oversized and malformed records are made by the test that needs them.
