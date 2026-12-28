#!/usr/bin/env python3
"""Live-probe trace gate and bounded preflight suite for Pi.

    python3 hosts/pi/tests/test-live-probe.py

Every invalid trace is rejected before any paid call callback can run.
"""
import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve()
REPO = next(d for d in HERE.parents if (d / "build" / "build.py").is_file())
OUT = REPO / "packages" / "pi"
PROBE = REPO / "scripts" / "probes" / "pi-probe.py"
VERSION = (REPO / "VERSION").read_text(encoding="utf-8").strip()
FAILS = []


def check(name, ok, detail=""):
    print(f"{'PASS  ' if ok else 'FAIL  '}{name}" + ("" if ok else f" — {detail}"))
    if not ok:
        FAILS.append(name)


def load_probe():
    spec = importlib.util.spec_from_file_location("pi_probe_live", PROBE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def valid_trace(sha):
    return {
        "schema": "pi-live-trace.v1",
        "artifact": {"version": VERSION, "sha256": sha},
        "origin": {"host": "pi", "version": VERSION,
                   "workspace": "<disposable>/project"},
        "events": [
            {"event": "planning", "source": "plan written"},
            {"event": "pending_owner", "question": "pick scope", "answered": True},
            {"event": "red", "id": "red-1", "test": "suite", "result": "failed", "exit": 1},
            {"event": "green", "test": "suite", "result": "passed", "after_red": "red-1",
             "commit": "abc1234"},
            {"event": "tick", "task": "1.1", "bar_before": "0/2", "bar_after": "1/2"},
            {"event": "tick", "task": "1.2", "bar_before": "1/2", "bar_after": "2/2"},
            {"event": "early_stop", "decision": "continue",
             "hook": "agent_before_settle", "count": 1},
            {"event": "reviewer_finding", "role": "code-reviewer",
             "tools": ["read", "grep", "find", "ls"], "independent": True,
             "finding": {"file": "a.py", "defect": "off-by-one"}},
            {"event": "repair", "finding_id": "f-1", "reviewer_recheck": "passed"},
            {"event": "overlap", "workers": ["w1", "w2"], "disjoint": True,
             "joined": True, "cancelled": True},
            {"event": "compaction", "boundary": "summary-1", "next_request_card": True,
             "trigger": "automatic"},
            {"event": "handoff", "envelope": "h-0123456789abcdef0123", "checkpoint": True,
             "verified": True, "accepted": True},
            {"event": "finish", "state": "complete", "plan_closed": True},
            {"event": "control", "extension_enabled": False, "bar_present": False,
             "hook_auto_continue": False},
        ],
    }


def drop(trace, kind):
    t = copy.deepcopy(trace)
    if kind == "tick":
        removed = False
        kept = []
        for e in t["events"]:
            if e.get("event") == "tick" and not removed:
                removed = True
                continue
            kept.append(e)
        t["events"] = kept
    else:
        t["events"] = [e for e in t["events"] if e.get("event") != kind]
    return t


def main():
    check("the Pi probe exists", PROBE.is_file(), str(PROBE))
    if not PROBE.is_file():
        return 1
    probe = load_probe()
    sha = probe.tree_digest(OUT)
    expected = {"version": VERSION, "sha256": sha}
    good = valid_trace(sha)
    ok, problems, missing = probe.validate_trace(good, expected)
    check("a complete two-stage trace with an automatic compaction is accepted",
          ok and not problems and not missing, (problems, missing))

    for kind in probe.MANDATORY:
        ok, problems, missing = probe.validate_trace(drop(good, kind), expected)
        check(f"missing mandatory event is rejected: {kind}",
              not ok and any(kind in str(x) for x in missing + problems),
              (problems, missing))
    one_tick = copy.deepcopy(good)
    one_tick["events"] = [e for e in one_tick["events"] if e.get("event") != "tick"]
    one_tick["events"].append({"event": "tick", "task": "1.1",
                               "bar_before": "0/2", "bar_after": "1/2"})
    ok, problems, missing = probe.validate_trace(one_tick, expected)
    check("a trace with only one tick is rejected naming the second tick",
          not ok and any("tick" in str(x) for x in missing + problems),
          (problems, missing))
    malformed = copy.deepcopy(good)
    malformed["events"][9]["workers"] = [["unhashable"]]
    ok, problems, _ = probe.validate_trace(malformed, expected)
    check("malformed unhashable trace fields are rejected without crashing",
          not ok and problems, problems)

    mutations = [
        ("forged success (GREEN without RED)",
         lambda t: t["events"][3].update(after_red="other")),
        ("forged success flag", lambda t: t["events"][3].update(forged=True)),
        ("stale origin version", lambda t: t["origin"].update(version="0.0.0")),
        ("stale artifact sha", lambda t: t["artifact"].update(sha256="0" * 64)),
        ("failed reviewer (not isolated)",
         lambda t: t["events"][7].update(tools=["read", "bash"])),
        ("failed reviewer (not independent)",
         lambda t: t["events"][7].update(independent=False)),
        ("failed reviewer (no finding)",
         lambda t: t["events"][7].pop("finding", None)),
        ("unchanged bar",
         lambda t: t["events"][5].update(bar_before="1/2", bar_after="1/2")),
        ("non-contiguous bar", lambda t: t["events"][5].update(bar_before="0/2")),
        ("leaked worker", lambda t: t["events"][9].update(leaked=True)),
        ("worker not cancelled", lambda t: t["events"][9].update(cancelled=False)),
        ("duplicate compaction card",
         lambda t: t["events"][10].update(injected_twice=True)),
        ("manual compaction cannot prove automatic threshold",
         lambda t: t["events"][10].update(trigger="manual")),
        ("duplicate automatic compaction event",
         lambda t: t["events"].append(copy.deepcopy(t["events"][10]))),
        ("duplicate finish event",
         lambda t: t["events"].append(copy.deepcopy(t["events"][12]))),
        ("control still showed the bar",
         lambda t: t["events"][13].update(bar_present=True)),
    ]
    for label, mutate in mutations:
        t = copy.deepcopy(good)
        mutate(t)
        ok, problems, _ = probe.validate_trace(t, expected)
        check(f"rejected before a paid call: {label}", not ok and problems, problems)

    # The gate doesn't invoke the paid path for invalid traces.
    called = []
    bad = drop(good, "reviewer_finding")
    res = probe.live_gate(bad, expected, lambda: called.append("paid") or "ran")
    check("an invalid trace never invokes the paid callback",
          res.get("invoked") is False and not called, res)
    res = probe.live_gate(good, expected, lambda: called.append("paid") or "ran")
    check("only a valid trace reaches the paid callback",
          res.get("invoked") is True and called == ["paid"], res)

    # The live CLI produces a sanitized report quickly and never touches credentials.
    r = subprocess.run([sys.executable, "-B", str(PROBE), "--case", "live", "--json"],
                       capture_output=True, text=True, timeout=30)
    try:
        report = json.loads(r.stdout)
    except ValueError:
        report = {}
    text = json.dumps(report)
    home = str(Path.home())
    check("live case emits a sanitized JSON report and blocks honestly (non-zero)",
          r.returncode != 0 and report.get("schema") == "pi-live-trace.v1"
          and report.get("artifact", {}).get("version") == VERSION
          and len(report.get("artifact", {}).get("sha256", "")) == 64
          and report.get("status") == "blocked"
          and report.get("attempted_live") is False
          and report.get("live_exercise") == "not-run",
          (r.returncode, r.stdout[:500], r.stderr))
    check("live report never prints the real home path or credential contents",
          home not in text and "oauth-token" not in text.lower()
          and "authorization" not in text.lower(), text[:500])
    if report.get("status") == "blocked":
        check("a blocked live report explains the missing signed-in route",
              bool(report.get("reasons")), report.get("reasons"))

    # trace CLI acceptance and rejection without a paid call.
    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / "good.json"
        p.write_text(json.dumps(good))
        rr = subprocess.run([sys.executable, "-B", str(PROBE), "--case", "live",
                             "--trace", str(p), "--json"], capture_output=True, text=True,
                            timeout=30)
        doc = json.loads(rr.stdout) if rr.returncode == 0 else {}
        check("--trace validates a complete trace without a paid call",
              rr.returncode == 0 and doc.get("ok") is True, rr.stdout[:300])
        p.write_text(json.dumps(drop(good, "overlap")))
        rr = subprocess.run([sys.executable, "-B", str(PROBE), "--case", "live",
                             "--trace", str(p), "--json"], capture_output=True, text=True,
                            timeout=30)
        doc = json.loads(rr.stdout) if rr.stdout.strip() else {}
        check("--trace rejects an incomplete trace",
              rr.returncode == 1 and doc.get("ok") is False, rr.stdout[:300])
        p.write_text(json.dumps(good))
        bad_src = subprocess.run([sys.executable, "-B", str(PROBE), "--case", "live",
                                  "--trace", str(p), "--source", str(Path(t) / "missing")],
                                 capture_output=True, text=True, timeout=30)
        check("--trace with a bad --source fails cleanly without a traceback",
              bad_src.returncode == 1 and "pi-probe:" in bad_src.stderr
              and "Traceback" not in bad_src.stderr,
              (bad_src.returncode, bad_src.stderr))
        bad_built = Path(t) / "bad-built"
        bad_built.mkdir()
        (bad_built / "package.json").write_text("{not json")
        bad_live = subprocess.run([sys.executable, "-B", str(PROBE), "--case", "live",
                                   "--source", str(bad_built)], capture_output=True, text=True,
                                  timeout=30)
        no_pi = subprocess.run([sys.executable, "-B", str(PROBE), "--case", "pane",
                                "--bin", str(Path(t) / "no-pi")], capture_output=True, text=True, timeout=30)
        check("--case pane without Pi says NOT CHECKED and exits 3",
              no_pi.returncode == 3 and "NOT CHECKED" in no_pi.stdout, (no_pi.returncode, no_pi.stderr))
        unknown = subprocess.run([sys.executable, "-B", str(PROBE), "--case", "other"],
                                 capture_output=True, text=True, timeout=30)
        check("an unknown case is refused with the three cases named",
              unknown.returncode == 2 and "loader, live or pane" in unknown.stderr, unknown.stderr)
        check("--case live with a malformed package.json fails cleanly without a traceback",
              bad_live.returncode == 1 and "pi-probe:" in bad_live.stderr
              and "Traceback" not in bad_live.stderr,
              (bad_live.returncode, bad_live.stderr))

    print(f"\n{len(FAILS)} failure(s)" if FAILS else "\nall checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
