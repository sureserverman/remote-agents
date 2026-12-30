// The npm manifest: name opencode-staged-planning, MIT, the plugin entry, a version the
// build fills from VERSION, and `files` naming exactly the built output (never the suite
// or the template). Checked on the built package (a fresh build when run from the
// sources), and from the sources on the template too.
import { test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { BUILT, PKG, REPO, SHIPPED } from "./helpers.mjs";

const manifest = JSON.parse(readFileSync(join(SHIPPED, "package.json"), "utf8"));
const norm = (f) => f.replace(/\/+$/, "");

test("name, licence, module type, and the two parts a version 2 plugin exports", () => {
  assert.equal(manifest.name, "opencode-staged-planning");
  assert.equal(manifest.license, "MIT");
  assert.equal(manifest.type, "module");
  assert.deepEqual(manifest.exports, { ".": "./src/index.ts", "./tui": "./src/tui.tsx" });
  for (const target of Object.values(manifest.exports)) {
    assert.ok(existsSync(join(SHIPPED, target)), `export ${target} is not shipped`);
  }
  // `main` was the version 1 entry; a version 2 host reads `exports`.
  assert.equal(manifest.main, undefined);
  assert.match(manifest.engines?.opencode ?? "", /^>=2\./);
});

test("npm can show who made it and where its source is", () => {
  assert.ok(manifest.author);
  assert.match(manifest.repository?.url ?? "", /^git\+https:\/\/github\.com\/.+\.git$/);
  assert.equal(manifest.repository.directory, "planning/packages/opencode");
});

test("no shipped source returns a version 1 hook", () => {
  const dir = join(SHIPPED, "src");
  const sources = readdirSync(dir).filter((n) => /\.tsx?$/.test(n));
  assert.ok(sources.length > 0);
  for (const n of sources) {
    const text = readFileSync(join(dir, n), "utf8");
    for (const v1 of [/["']tool\.execute\.(before|after)["']\s*:/, /\bconfig\s*:\s*async\b/, /\bserver\s*\(\s*\)/]) {
      assert.doesNotMatch(text, v1, `${n} still returns a version 1 hook (${v1})`);
    }
  }
});

test("the version is the build's to fill, from VERSION", () => {
  assert.match(manifest.version, /^\d+\.\d+\.\d+$/);
  if (!BUILT) {
    assert.equal(JSON.parse(readFileSync(join(PKG, "package.json.tmpl"), "utf8")).version, "{{VERSION}}");
    assert.equal(manifest.version, readFileSync(join(REPO, "VERSION"), "utf8").trim());
  }
});

test("files never ships the suite or the template", () => {
  assert.ok(Array.isArray(manifest.files) && manifest.files.length > 0);
  for (const f of manifest.files.map(norm)) {
    assert.ok(!["test", "package.json.tmpl"].includes(f), `files ships ${f}`);
    assert.ok(!f.includes("*") && !f.startsWith("."), `files entry ${f} is a glob or hidden path`);
  }
  assert.equal(existsSync(join(SHIPPED, "package.json.tmpl")), false, "the template was shipped");
});

test("files names exactly the package's own top-level entries", () => {
  const files = new Set(manifest.files.map(norm));
  const tops = readdirSync(SHIPPED).filter((n) => n !== "test" && n !== "package.json");
  for (const n of tops) assert.ok(files.has(n), `${n} is built but not in files`);
  for (const f of files) assert.ok(existsSync(join(SHIPPED, f)), `files names ${f}, which the build did not produce`);
});
