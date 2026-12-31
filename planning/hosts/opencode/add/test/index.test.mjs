// index.ts: the one plugin entry, an OpenCode 2 definition {id, setup}. setup() registers
// the package's skills, agents and commands through the context's transforms, allows reads
// across the package folder, and never throws; a file it cannot read is named and skipped,
// and a name that already exists is the user's and is kept.
import { test } from "node:test";
import assert from "node:assert/strict";
import { cpSync, existsSync, readdirSync, readFileSync, realpathSync } from "node:fs";
import { join } from "node:path";
import { call, fire, loadIndex, makePackage, pluginOf, recordingCtx, SHIPPED } from "./helpers.mjs";

const PERMS = '[{"action":"edit","resource":"*","effect":"deny"},{"action":"shell","resource":"*","effect":"deny"},'
  + '{"action":"shell","resource":"git diff *","effect":"allow"}]';
const AGENT = `---
description: >
  Reviews a finished task against its plan.
  Read-only: it reports findings.

  Cites sources.
mode: subagent
# a comment line is skipped
permissions: ${PERMS}
---

You are the reviewer. Read <planning-plugin>/references/x.md.
`;
const COMMAND = `---
description: "Deferred-work register: add | list | remove"
---
Load the backlog skill. Operation: $1. Full line: $ARGUMENTS
`;
const SKILL = "---\nname: demo\ndescription: >\n  Demo skill.\n  Invoke it by name.\n---\n\nDo the demo in <planning-plugin>/lib.\n";

const fixture = () => makePackage({ files: {
  "skills/demo/SKILL.md": SKILL,
  "agents/reviewer.md": AGENT,
  "commands/backlog.md": COMMAND,
} });

async function loaded(root, seed = {}) {
  const def = pluginOf(await loadIndex(root));
  const { ctx, rec } = recordingCtx({ directory: root, ...seed });
  assert.equal(await call(def.setup, ctx), "ok");
  return rec;
}

function quiet(fn) {
  const errors = [];
  const orig = console.error;
  console.error = (...a) => errors.push(a.join(" "));
  return Promise.resolve().then(fn).finally(() => { console.error = orig; }).then((v) => ({ v, errors }));
}

test("the module's default export is a version 2 definition, and nothing else is exported", async () => {
  const mod = await loadIndex(fixture());
  assert.equal(pluginOf(mod).id, "staged-planning");
  assert.deepEqual(Object.keys(mod), ["default"]);
  const src = readFileSync(join(fixture(), "src", "index.ts"), "utf8");
  assert.doesNotMatch(src, /from\s+["']@opencode/, "the entry imports from @opencode/*; it must load with no dependencies");
});

test("setup registers the skill, the agent and the command", async () => {
  const root = fixture();
  const pkg = realpathSync(root);
  const rec = await loaded(root);
  const s = rec.skills.demo;
  assert.equal(s.id, "demo");
  assert.equal(s.name, "demo");
  assert.equal(s.description, "Demo skill. Invoke it by name.\n");
  assert.equal(s.path, join(pkg, "skills", "demo", "SKILL.md"));
  assert.equal(s.content, `Do the demo in ${pkg}/lib.`);
  const a = rec.agents.reviewer;
  assert.equal(a.description, "Reviews a finished task against its plan. Read-only: it reports findings.\nCites sources.\n");
  assert.equal(a.mode, "subagent");
  assert.equal(a.system, `You are the reviewer. Read ${pkg}/references/x.md.`);
  assert.deepEqual(a.permissions, JSON.parse(PERMS));
  assert.equal(a.model, undefined);
  const c = rec.commands.backlog;
  assert.equal(c.description, "Deferred-work register: add | list | remove");
  assert.equal(typeof c.execute, "function");
});

test("a command prompts its session with the template, its arguments written in", async () => {
  const rec = await loaded(fixture());
  await rec.commands.backlog.execute({ sessionID: "ses_1", prompt: { text: "add  the thing" }, delivery: "queue" });
  assert.deepEqual(rec.prompts, [{
    sessionID: "ses_1", delivery: "queue",
    text: "Load the backlog skill. Operation: add. Full line: add  the thing",
  }]);
});

test("an agent's permissions follow the ones it already has; a model in its file is never set", async () => {
  const root = makePackage({ files: {
    "agents/pinned.md": "---\ndescription: d\nmode: subagent\nmodel: anthropic/claude-sonnet-4-6\neffort: high\n"
      + 'permissions: [{"action":"edit","resource":"*","effect":"deny"}]\n---\nbody\n',
  } });
  const base = [{ action: "*", resource: "*", effect: "allow" }];
  const rec = await loaded(root, { agents: {} });
  assert.equal(rec.agents.pinned.model, undefined);
  assert.equal(rec.agents.pinned.effort, undefined);
  const seeded = recordingCtx({ directory: root });
  const def = pluginOf(await loadIndex(root));
  // An agent created by the editor starts from its defaults; ours are appended after them.
  seeded.ctx.agent.transform = async (cb) => {
    cb({ list: () => [], get: () => undefined, default: () => {}, remove: () => {},
         update: (id, fn) => { seeded.rec.agents[id] = { id, permissions: [...base] }; fn(seeded.rec.agents[id]); } });
    return { dispose: async () => {} };
  };
  assert.equal(await call(def.setup, seeded.ctx), "ok");
  assert.deepEqual(seeded.rec.agents.pinned.permissions, [...base, { action: "edit", resource: "*", effect: "deny" }]);
});

test("an agent, skill or command that already exists is the user's: kept, and stderr names it", async () => {
  const root = fixture();
  const mine = { id: "reviewer", name: "reviewer", mode: "subagent", system: "mine", permissions: [] };
  const skill = { id: "demo", name: "demo", path: "/mine/SKILL.md", content: "mine" };
  const { errors, v: rec } = await quiet(() => loaded(root, {
    agents: { reviewer: structuredClone(mine) }, skills: { demo: structuredClone(skill) }, commands: ["backlog"],
  }));
  assert.deepEqual(rec.agents.reviewer, mine);
  assert.deepEqual(rec.skills.demo, skill);
  assert.equal(rec.commands.backlog.execute, undefined);
  for (const what of ["agents/reviewer.md", "skills/demo", "commands/backlog.md"]) {
    assert.equal(errors.filter((e) => e.includes(what) && /kept/.test(e)).length, 1, `${what}: ${errors.join(" | ")}`);
  }
});

// OpenCode applies a user's config and file agents (and skills, commands) on every rebuild,
// after every plugin transform, so the editor never sees them: theirs replaces ours. The
// plugin notices when the lists change and names each file of its own that was replaced.
test("a user's copy applied after the plugin's: stderr names each file replaced, once", async () => {
  const root = fixture();
  const errors = [];
  const orig = console.error;
  console.error = (...a) => errors.push(a.join(" "));
  try {
    const rec = await loaded(root);
    rec.agents.reviewer = { id: "reviewer", name: "reviewer", mode: "subagent", system: "mine", permissions: [] };
    rec.skills.demo = { id: "demo", name: "demo", path: "/elsewhere/skills/demo/SKILL.md", content: "mine" };
    rec.commands.backlog = { name: "backlog", description: "my own backlog" };
    for (const type of ["agent.updated", "skill.updated", "command.updated", "agent.updated"]) rec.emit({ type, data: {} });
    await new Promise((r) => setTimeout(r, 200));
  } finally {
    console.error = orig;
  }
  for (const what of ["agents/reviewer.md", "skills/demo", "commands/backlog.md"]) {
    assert.equal(errors.filter((e) => e.includes(what) && /kept/.test(e)).length, 1, `${what}: ${errors.join(" | ")}`);
  }
});

test("lists that still hold the plugin's own copies report nothing", async () => {
  const root = fixture();
  const errors = [];
  const orig = console.error;
  console.error = (...a) => errors.push(a.join(" "));
  try {
    const rec = await loaded(root);
    for (const type of ["agent.updated", "skill.updated", "command.updated"]) rec.emit({ type, data: {} });
    await new Promise((r) => setTimeout(r, 200));
  } finally {
    console.error = orig;
  }
  assert.deepEqual(errors, []);
});

test("each setup keeps its own record: a second location's user copy is named once, not twice", async () => {
  const root = fixture();
  const def = pluginOf(await loadIndex(root));
  const { errors } = await quiet(async () => {
    const a = recordingCtx({ directory: root });
    assert.equal(await call(def.setup, a.ctx), "ok");
    const mine = { id: "reviewer", name: "reviewer", mode: "subagent", system: "mine", permissions: [] };
    const b = recordingCtx({ directory: root, agents: { reviewer: mine } });
    assert.equal(await call(def.setup, b.ctx), "ok");
    b.rec.emit({ type: "agent.updated", data: {} });
    a.rec.emit({ type: "agent.updated", data: {} });
    await new Promise((r) => setTimeout(r, 200));
  });
  assert.equal(errors.filter((e) => e.includes("agents/reviewer.md")).length, 1, errors.join(" | "));
});

test("a rebuild replays the transform: a skipped file is still named once", async () => {
  const root = fixture();
  const def = pluginOf(await loadIndex(root));
  const { ctx } = recordingCtx({ directory: root });
  const mine = { id: "reviewer", system: "mine", permissions: [] };
  ctx.agent.transform = async (cb) => {
    for (let i = 0; i < 3; i++) {
      cb({ list: () => [mine], get: (id) => (id === "reviewer" ? mine : undefined), default: () => {},
           remove: () => {}, update: () => {} });
    }
    return { dispose: async () => {} };
  };
  const { errors } = await quiet(() => call(def.setup, ctx));
  assert.equal(errors.filter((e) => e.includes("agents/reviewer.md")).length, 1, errors.join(" | "));
});

test("argument text holding $1 or $ARGUMENTS is written in as it is", async () => {
  const rec = await loaded(fixture());
  await rec.commands.backlog.execute({ sessionID: "s", prompt: { text: "add cost $1 $ARGUMENTS" }, delivery: "steer" });
  assert.equal(rec.prompts[0].text, "Load the backlog skill. Operation: add. Full line: add cost $1 $ARGUMENTS");
});

test("a description written as a bare number is kept as its text", async () => {
  const root = makePackage({ files: {
    "agents/n.md": "---\ndescription: 1.0\nmode: subagent\n---\nbody\n",
    "commands/c.md": "---\ndescription: 2\n---\nbody\n",
    "skills/s/SKILL.md": "---\nname: s\ndescription: true\n---\nbody\n",
  } });
  const rec = await loaded(root);
  assert.equal(rec.agents.n.description, "1");
  assert.equal(rec.commands.c.description, "2");
  assert.equal(rec.skills.s.description, "true");
});

test("reads inside the package folder are allowed; elsewhere, and a deny, are left as they are", async () => {
  const root = fixture();
  const pkg = realpathSync(root);
  const rec = await loaded(root);
  const ev = (resources, effect = "ask", action = "external_directory") => ({ sessionID: "s", action, resources, effect });
  const inside = ev([`${pkg}/references/*`, `${pkg}/*`]);
  assert.equal(await fire(rec, "permission.evaluate", inside), "ok");
  assert.equal(inside.effect, "allow");
  for (const e of [ev([`${pkg}/references/*`, "/etc/*"]), ev([`${pkg}-other/*`]), ev([]),
                   ev([`${pkg}/../outside/*`]), ev(["references/*"]),
                   ev([`${pkg}/x/*`], "ask", "shell")]) {
    assert.equal(await fire(rec, "permission.evaluate", e), "ok");
    assert.equal(e.effect, "ask", JSON.stringify(e.resources));
  }
  const denied = ev([`${pkg}/*`], "deny");
  await fire(rec, "permission.evaluate", denied);
  assert.equal(denied.effect, "deny");
});

test("a file in a shape the reader refuses is named on stderr and skipped; the rest register", async () => {
  const root = makePackage({ files: {
    "agents/listy.md": "---\ndescription: d\ntools:\n  - read\n---\nbody\n",
    "agents/anchor.md": "---\ndescription: &a d\n---\nbody\n",
    "agents/unclosed.md": "---\ndescription: d\nbody\n",
    "agents/empty.md": "---\ndescription: d\n---\n",
    "agents/badperm.md": '---\ndescription: d\npermissions: [{"action":"edit","effect":"deny"}]\n---\nbody\n',
    "agents/v1perm.md": "---\ndescription: d\npermission:\n  edit: deny\n---\nbody\n",
    "agents/good.md": "---\ndescription: d\nmode: subagent\n---\nbody\n",
    "commands/tabbed.md": "---\ndescription:\n\tx\n---\nbody\n",
  } });
  const { errors, v: rec } = await quiet(() => loaded(root));
  assert.deepEqual(Object.keys(rec.agents), ["good"]);
  assert.deepEqual(rec.commands, {});
  for (const f of ["agents/listy.md", "agents/anchor.md", "agents/unclosed.md", "agents/empty.md",
                   "agents/badperm.md", "agents/v1perm.md", "commands/tabbed.md"]) {
    assert.ok(errors.some((e) => e.includes(f)), `no stderr line names ${f}: ${errors.join(" | ")}`);
  }
});

test("setup never throws, whatever the context lacks", async () => {
  const def = pluginOf(await loadIndex(fixture()));
  for (const ctx of [{}, { location: {} }, { skill: {}, agent: { transform: () => { throw new Error("x"); } } }]) {
    const { v } = await quiet(() => call(def.setup, ctx));
    assert.equal(v, "ok", JSON.stringify(Object.keys(ctx)));
  }
});

// The skills, agents and commands the built package ships, read by the real module.
test("every skill, agent and command this package ships registers, no agent has a model, and no rule says bash", async () => {
  for (const d of ["skills", "agents", "commands"]) assert.ok(existsSync(join(SHIPPED, d)), `the package ships no ${d}/`);
  const root = makePackage();
  for (const d of ["skills", "agents", "commands"]) cpSync(join(SHIPPED, d), join(root, d), { recursive: true });
  const { errors, v: rec } = await quiet(() => loaded(root));
  assert.deepEqual(errors, []);
  const skills = readdirSync(join(SHIPPED, "skills"), { withFileTypes: true }).filter((d) => d.isDirectory()).map((d) => d.name).sort();
  assert.ok(skills.length > 0);
  assert.deepEqual(Object.keys(rec.skills).sort(), skills);
  for (const [d, store] of [["agents", rec.agents], ["commands", rec.commands]]) {
    const names = readdirSync(join(SHIPPED, d)).filter((n) => n.endsWith(".md")).map((n) => n.slice(0, -3)).sort();
    assert.ok(names.length > 0, `${d}/ holds no .md file`);
    assert.deepEqual(Object.keys(store).sort(), names);
  }
  for (const a of Object.values(rec.agents)) {
    assert.equal(a.model, undefined, `${a.id} carries a model`);
    assert.ok(Array.isArray(a.permissions) && a.permissions.length > 0, `${a.id} has no permissions`);
    for (const r of a.permissions) {
      assert.ok(!["bash", "task"].includes(r.action), `${a.id} has a version 1 action ${r.action}`);
    }
    assert.ok(a.permissions.some((r) => r.action === "shell"), `${a.id} names no shell rule`);
  }
});
