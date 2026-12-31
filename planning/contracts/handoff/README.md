# Handoff envelope fixtures

A plan run hands its work to a fresh session through small JSON files, called envelopes.
The plugin's `handoff-envelope.py` writes them. The remote-agents service reads them.
Neither can import the other, so the rules they share are written here once, and the tests
of both sides run these files. [The protocol page](../../core/references/handoff-protocol.md)
says what each field means.

**To change the envelope, start here.** Change the fixture, then make both tests pass.

| File | Holds |
|---|---|
| `valid/<event>-<version>.json` | one good body per event and version |
| `requests/request-<version>.json` | the request a supervisor writes, per version |
| `rejected/<base>-<rule>.json` | bad bodies, one fault each; `check.py` lists the rules |
| `failure-codes.json` | every code a `failed` envelope may carry |
| `names.json` | the folder, the file names, the size limit and the `.gitignore` |
| `check.py` | checks the set against itself |

A rejected fixture differs from its `base` in the one `field` it names. The base is read, so
that field is what gets the body refused. A body that cannot be written as JSON is in `raw`.

`refused_by` says which side refuses it. The reader refuses them all. The writer reads back
only what a writer left, and is less strict: at version 1 it checks the protocol, the version,
the ids, the size and, for a `ready`, the event. A test fails when its side starts or stops
refusing a body, so a change of either is an edit here.

`{ROOT}` and `{PLAN}` stand for real paths each test fills in. `{READY_SHA256}` is the digest
of the filled `valid/ready-2.json`. All ids and times are made up.

Links, special files and planted folders are not bodies: each side's own tests hold those.

Run the two tests, then check that both passed over everything as it stands now:

```
python3 planning/core/skills/executing-plans/tests/test-handoff-fixtures.py
uv run --locked pytest -q tests/contract/test_handoff_fixtures.py
python3 planning/contracts/handoff/check.py --consumers
```

The build copies none of this into a plugin package.
