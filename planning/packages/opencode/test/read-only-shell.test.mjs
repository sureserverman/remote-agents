// read-only-shell.ts: the reviewer and the researcher run commands that only read. The hook
// narrows what an agent's own permission list allowed, and refuses what it cannot read.
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { call, fire, loadIndex, makePackage, pluginOf, recordingCtx, scratch, SRC } from "./helpers.mjs";

const { onlyReads, commands } = await import(join(SRC, "read-only-shell.ts"));
const words = (t) => commands(t)?.map((c) => c.words);
const review = (c) => onlyReads("code-reviewer", c);
const research = (c) => onlyReads("architecture-researcher", c);

test("a call is split into commands and words as a shell splits it", () => {
  assert.deepEqual(words(`git  -C "my app" log --format='%h > %s' a\\ b ""`),
    [["git", "-C", "my app", "log", "--format=%h > %s", "a b", ""]]);
  assert.deepEqual(words("git diff 2>/dev/null HEAD@{1} 2>&1 >/dev/null"), [["git", "diff", "HEAD@{1}"]]);
  assert.deepEqual(words("a 1; b||c && d | e 2>&1|f\n\n g;"), [["a", "1"], ["b"], ["c"], ["d"], ["e"], ["f"], ["g"]]);
  assert.deepEqual(words("a @{u}..HEAD x HEAD@{1}..HEAD^{tree}"), [["a", "@{u}..HEAD", "x", "HEAD@{1}..HEAD^{tree}"]]);
  for (const c of ["a 'b", 'a "b', "a \\", "a &", "a & b", "a $B", 'a "$B"', "a `b`", "a $(b)", "a <(b)", "a < b",
                   "(a)", "a # b", "a {b,c}", "a {1..3}", "a {b,{c}}", "a {}", "a \"\"{},b}", "a @{1},b}", "a {X}>/dev/null", "a 12>/dev/null",
                   "a =ls", "! a", 'a "!b"', 'a "\\\\"', "a \u00a0b", 'a "b\\\nc"', "a b\\\nc", "a >f", "; a", "", "\n"]) {
    assert.equal(commands(c), null, JSON.stringify(c));
  }
});

// The reference is bash itself: every command name is a function that records its words, PATH
// is empty, `~` stands for itself, and the folder is a new one, so a text it reads another way shows as other words, a
// changed PATH or HOME, or a file. Each text runs twice, every command succeeding and then every
// one failing, so both sides of `&&` and `||` are seen. Not compared: a text with an unquoted
// wildcard, whose words depend on the folder, and any other shell, zsh included.
test("bash reads an accepted text as the same commands, and writes nothing", { skip: !existsSync("/bin/bash") }, () => {
  const bits = ["git", "cat", "a", "b1", "-x", "--o=p", "0", "1", "2", "9", "PATH", "HOME", "é", " ", " ", " ", "  ", "\t", "\n", ";",
                "&&", "||", "|", "&", "'", "'", '"', '"', '""', "''", "\\", "\\\n", "{", "}", "{}", "{1}", "{u}", "@{u}", "^{t}",
                "@", "^", ",", "..", ".", "~", "~+", "=", "+=", "!", "#", "%", ":", "-", "+", "/", "*", "?", "[", "]", ">", ">>", ">|",
                "<", "<<", "<<<", ">&", "&>", "2>&1", ">/dev/null", "2>/dev/null", " >/dev/null", "/dev/null", "$", "$'", "$((", "`",
                "(", ")", "()", "[[", "\r", "\u00a0", "\u2028"];
  let seed = 20261222;
  const rnd = (n) => { seed = (Math.imul(seed, 1103515245) + 12345) >>> 0; return (seed >>> 8) % n; };
  const accepted = [];
  for (let n = 0; n < 400000 && accepted.length < 6000; n++) {
    let t = "git";
    for (let k = 1 + rnd(9); k > 0; k--) t += bits[rnd(bits.length)];
    const got = commands(t);
    // Only names that are functions below; a wildcard's words depend on the folder.
    if (got && got.every((c) => ["git", "cat"].includes(c.words[0]) && !c.wild.includes(true))) accepted.push([t, got]);
  }
  assert.ok(accepted.length >= 3000, `${accepted.length} texts to compare`);
  const dir = scratch("bash");
  const script = `PATH=; HOME='~'; readonly OUT=$2; shopt -u expand_aliases
rec() { printf '%s\\0' "$@" $'\\1' >> "$OUT"; builtin return $RC; }
git() { rec git "$@"; }; cat() { rec cat "$@"; }
` + accepted.flatMap(([t]) => [0, 1].map((rc) => `RC=${rc}; eval ${"'" + t.replaceAll("'", "'\\''") + "'"} 1>/dev/null 2>/dev/null
[[ $PATH == '' && $HOME == '~' ]] || printf 'VAR\\0' >> "$OUT"; printf '\\2\\0' >> "$OUT"`)).join("\n");
  writeFileSync(join(dir, "s.sh"), script);
  const work = scratch("bashwork");
  execFileSync("/bin/bash", ["--norc", "--noprofile", "-c", `cd "$1" && . "$3"`, "x", work, join(dir, "out"), join(dir, "s.sh")],
    { stdio: "ignore", timeout: 60000 });
  const runs = readFileSync(join(dir, "out"), "utf8").split("\x02\0");
  assert.equal(runs.length, 2 * accepted.length + 1, "bash read every text to its end");
  const ranIn = (n) => runs[n].split("\x01\0").filter(Boolean).map((c) => JSON.stringify(c.split("\0").slice(0, -1)));
  accepted.forEach(([t, got], n) => {
    const want = got.map((c) => JSON.stringify(c.words));
    const [pass, fail] = [ranIn(2 * n), ranIn(2 * n + 1)];
    assert.deepEqual([...new Set([...pass, ...fail])].sort(), [...new Set(want)].sort(), JSON.stringify(t));
    if (!t.includes("||")) assert.deepEqual(pass.sort(), want.sort(), JSON.stringify(t));
  });
  assert.deepEqual(readdirSync(work), [], "no file was written");
});

test("the reviewer's reads pass", () => {
  for (const c of ["git diff", "git diff HEAD~1 -- src/a.rs", "git -C /w/app show HEAD", 'git -C "/w/my app" diff',
                   "git --no-pager log -3", "git -C /w --no-pager diff", "git log --format='%h <%ae> > %s'",
                   "git log --grep 'fix diff'", "git -C /w log -- show", "git diff 2>/dev/null", "git status 2>&1",
                   "git diff &>/dev/null", "git show HEAD:a.rs", "git log --diff-merges=first-parent", "git log -S'verify(signature)'", "git rev-parse HEAD^{tree}", "git ls-files '*.md'",
                   "git diff -- '*.md'", "git log @{u}..HEAD", "git status; git diff && git log -1", "cd /w/app && git diff",
                   "git --no-pager -C /w diff",
                   "git diff --output-indicator-new=+", "git branch --show-current",
                   "git -C /w branch --show-current"]) {
    assert.equal(review(c), true, c);
  }
});

test("a file written by a redirect or by git is refused, however it is spaced or quoted", () => {
  for (const c of ["git diff HEAD>src/main.rs", "git log -1>notes.md", "git diff > f", "git diff >>f", "git diff >|f",
                   "git status 2>f", "git status &>f", "git diff >& f", "git diff > /dev/nullx", "git diff >/dev/null>f",
                   "git diff --output=f", "git diff --output f", 'git diff --"output"=f', "git diff --out\\put=f",
                   "git diff --ext-diff", 'git diff "--out\\\nput=f"', "git diff *", "git -C * diff",
                   "git diff -- *", 'git log --grep ""{},--output=f}', "git log --help", "git log --show-signature",
                   "git log -1 --format=%G?", "git log -1 --format=%-GS", 'git log -1 "--format=% GK"', "git show --format=%+GF",
                   "git show --remerge-diff HEAD", "git log --diff-merges=remerge",
                   "git show --diff-merges remerge HEAD", "git log -p --diff-merges r"]) {
    assert.equal(review(c), false, c);
  }
});

test("only a read verb, in the verb's place", () => {
  for (const c of ["git push", "git -C /w push diff", "git -C /w commit -m diff", "git -C {/w,push} diff", "git",
                   "git -C /w -c diff.external=rm diff", "git -c alias.x=!rm diff", "git difftool -x rm", "git -C",
                   "git --git-dir=/x diff", "git branch -D main", "git branch x", "git branch --show-current x",
                   "ls", "cat a", "env git diff", "",
                   "export GIT_EXTERNAL_DIFF=x; git diff", "git status; [[ -n x ]]", "git diff | sh", "cd -", "cd",
                   "git diff; : >f", "cd {PATH}>/dev/null; cd /w; git status", 7, undefined]) {
    assert.equal(review(c), false, String(c));
  }
});

test("the researcher lists and reads, and writes nothing", () => {
  for (const c of ["ls -la src", "cat a 2>/dev/null", "find . -name '*.rs'", "cargo tree --locked", "git log -3",
                   "npm ls --depth=0", "pip list -o", "go list -m -json all", "cat */Cargo.toml", "ls | cat",
                   "git branch -av", "git branch --sort=-committerdate",
                   "git branch -a", "git branch --list 'x*'", "git branch --contains HEAD"]) {
    assert.equal(research(c), true, c);
  }
  for (const c of ["cat a>b", "ls > b", "find . -delete", "find . -exec rm {} +", "find . -fprint x",
                   "git branch x", "git branch -D main", "git branch --list -D x", "git branch --sort=signature", "git branch --sort=-signature:key",
                   "git branch --list '--format=%(signature)'", "git branch '--format=%(*signature)'", "git push", "cat $X",
                   'find . "-del\\\nete"', "find *", "cargo tree", "cargo tree --locked --config x", "pip list --log f",
                   "pip list --python x", "go list -toolexec=x ./...", "go list -export", "npm ls --logs-dir=x", "catkin_make",
                   "lsof", "npm install"]) {
    assert.equal(research(c), false, c);
  }
});

const AGENT = (perm) => `---
description: Reads.
mode: subagent
permissions: [${perm}]
---

You read.
`;
const ALLOW = '{"action":"shell","resource":"git diff *","effect":"allow"}';
const pkg = () => makePackage({ files: { "agents/code-reviewer.md": AGENT(ALLOW), "agents/writer.md": AGENT(ALLOW) } });
let calls = 0;
/** One shell call as OpenCode 2.6.4 makes it: the tool hook, then a request per command it asks about. */
async function shell(rec, agent, command, { tool = "shell", effect = "allow", skipBefore = false, id = `call_${++calls}` } = {}) {
  if (!skipBefore) {
    const r = await fire(rec, "tool.execute.before", { tool, agent, sessionID: "s", id, input: { command } });
    if (r !== "ok") return r;
  }
  const e = { sessionID: "s", agent, action: "shell", resources: [command], effect, source: { type: "tool", id } };
  assert.equal(await fire(rec, "permission.evaluate", e), "ok");
  return e.effect;
}
const START = async () => {
  const { ctx, rec } = recordingCtx({ directory: "/w" });
  assert.equal(await call(pluginOf(await loadIndex(pkg())).setup, ctx), "ok");
  return { ctx, rec };
};

test("a guarded agent's call is refused whole, with the reason, and no other agent's is", async () => {
  const { rec } = await START();
  assert.equal(await shell(rec, "code-reviewer", "git diff HEAD"), "allow");
  assert.match(await shell(rec, "code-reviewer", "export A=1; git diff HEAD"), /^threw: .*only reads: git diff/);
  assert.match(await shell(rec, "code-reviewer", "git diff>f", { tool: "bash" }), /^threw/);
  assert.match(await shell(rec, "code-reviewer", undefined), /^threw/);
  assert.equal(await shell(rec, "writer", "git diff HEAD>f"), "allow");
  assert.equal(await shell(rec, undefined, "git push", { effect: "ask" }), "ask");
});

test("a request whose call the tool hook did not pass is refused, a reused id too", async () => {
  const { rec } = await START();
  assert.equal(await shell(rec, "code-reviewer", "git diff", { skipBefore: true }), "deny");
  assert.equal(await shell(rec, "code-reviewer", "git diff", { id: "0" }), "allow");
  assert.match(await shell(rec, "code-reviewer", "git diff>f", { id: "0" }), /^threw/);
  assert.equal(await shell(rec, "code-reviewer", "git diff>f", { id: "0", skipBefore: true }), "deny");
});

test("a user's own agent of that name keeps its own rules", async () => {
  const { ctx, rec } = await START();
  ctx.agent.list = async () => [{ id: "code-reviewer", system: "the user's own" }];
  assert.equal(await shell(rec, "code-reviewer", "git push"), "allow");
  const mine = rec.agents["code-reviewer"].permissions;
  const rule = (resource, effect) => ({ action: "shell", resource, effect });
  const listing = (permissions) => async () => [{ id: "code-reviewer", system: "changed", permissions }];
  ctx.agent.list = listing([rule("*", "deny"), rule("git *", "allow")]);
  assert.equal(await shell(rec, "code-reviewer", "git push"), "allow", "their prompt and their rules: theirs");
  // A global rule of the user's stands with the agent's own, before or after them.
  for (const p of [mine, [...mine, rule("rm *", "deny")], [rule("rm *", "deny"), ...mine], [...mine, rule("git push", "allow")]]) {
    ctx.agent.list = listing(p);
    assert.match(await shell(rec, "code-reviewer", "git push"), /^threw/, "our rules are in it: held");
  }
  for (const list of [async () => { throw new Error("gone"); }, async () => [{ id: "code-reviewer" }], async () => []]) {
    ctx.agent.list = list;
    assert.match(await shell(rec, "code-reviewer", "git push"), /^threw/, "not known to be the user's: held");
  }
});

test("with no permission hook to hold it, a guarded agent gets no shell", async () => {
  const { ctx, rec } = recordingCtx({ directory: "/w" });
  delete ctx.permission;
  const orig = console.error;
  console.error = () => {};
  try { assert.equal(await call(pluginOf(await loadIndex(pkg())).setup, ctx), "ok"); } finally { console.error = orig; }
  const last = (name) => rec.agents[name].permissions.at(-1);
  assert.deepEqual(last("code-reviewer"), { action: "shell", resource: "*", effect: "deny" });
  assert.equal(last("writer").effect, "allow");
});
