/**
 * read-only-shell — holds this package's two reading agents to commands that only read.
 *
 * An agent's `permissions` list matches a command as text, and `*` matches anything, so a
 * list wide enough for `git -C "/my app" diff` is also wide enough for
 * `git -C /app push diff` and for `git diff HEAD>src/main.rs`. And OpenCode never asks about
 * `export` or `cd`, so `export GIT_EXTERNAL_DIFF=…; git diff` passes a list that allows only
 * the diff (all seen on OpenCode 2.6.4). So this reads the whole command, and refuses a
 * call with any part that is not plainly a read. Two hooks:
 *   execute.before   refuses the call, with the reason, before anything of it runs;
 *   evaluate         refuses a guarded agent's shell request whose call the first hook did
 *                    not pass, so a call that got round it does not run on the list alone.
 * It only narrows: the agent's list still applies to a call that passes.
 *
 * It fails closed: a command it cannot read with certainty is refused, and so is any error of
 * its own. A user's own agent of the same name is left alone, unless it still has this
 * package's shell rules: with those, a changed prompt or an added rule keeps the hook.
 *
 * Not decided here: what the user's or the project's own config makes a read run (git's pager
 * or textconv filter, cargo's rustc wrapper).
 *
 * Erasable TypeScript only, as index.ts.
 */

/** One command of a call. `wild[i]`: words[i] holds an unquoted wildcard. */
export type Command = { words: string[]; wild: boolean[] };

// Outside quotes, only characters a shell takes as they are. Everything else it might expand,
// now or in another shell, so it is refused unless named below; a path or a pattern that
// needs one is quoted.
const PLAIN = /[\p{L}\p{N}_.\/:@%+,=~^!#-]/u;
// git's `HEAD@{1}`, `@{u}`, `HEAD^{tree}`: braces with one plain word inside.
const REF_BRACES = /^[@^]\{[A-Za-z0-9]+\}/;

/**
 * The commands of a shell text, or null when it is more than plain and quoted words joined by
 * `;`, `&&`, `||`, `|` or a line end, with output sent nowhere but `/dev/null` or another
 * descriptor. test/read-only-shell.test.mjs compares it with bash on random texts.
 */
export function commands(text: string): Command[] | null {
  const all: Command[] = [];
  let cur: Command = { words: [], wild: [] };
  let word = "";
  let open = false;      // a word has begun
  let quoted = false;    // some of it was quoted
  let wild = false;
  let braced = false;    // it holds a REF_BRACES
  let joins = false;     // the last command ended in `&&`, `||` or `|`
  let i = 0;
  const end = (): void => {
    if (open) { cur.words.push(word); cur.wild.push(wild); }
    word = "";
    open = quoted = wild = braced = false;
  };
  while (i < text.length) {
    const c = String.fromCodePoint(text.codePointAt(i)!);
    const ref = REF_BRACES.exec(text.slice(i, i + 64));
    if (c === "'") {
      const close = text.indexOf("'", i + 1);
      if (close < 0) return null;
      word += text.slice(i + 1, close);
      open = quoted = true;
      i = close + 1;
    } else if (c === '"') {
      const close = /^"([^"\\$`!]*)"/.exec(text.slice(i));      // nothing in it that a shell reads
      if (!close) return null;
      word += close[1];
      open = quoted = true;
      i += close[0].length;
    } else if (c === "\\") {
      if (!/^[\x20-\x7e]$/.test(text[i + 1] ?? "")) return null;
      word += text[i + 1];
      open = quoted = true;
      i += 2;
    } else if (c === " " || c === "\t") {
      end();
      i++;
    } else if (c === ">" || (c === "&" && text[i + 1] === ">")) {
      // A number right before `>` is the descriptor, not a word.
      if (c === ">" && open && !quoted && /^\d+$/.test(word)) {
        if (word.length > 1) return null;
        word = "";
        open = false;
      }
      end();
      const to = /^(?:(?:&>>?|>>?)[ \t]*\/dev\/null|>&[12])(?=[ \t\n;|&>]|$)/.exec(text.slice(i));
      if (!to) return null;
      i += to[0].length;
    } else if (c === ";" || c === "\n" || c === "|" || text.startsWith("&&", i)) {
      if (/^(?:;[;&]|\|&)/.test(text.slice(i, i + 2))) return null;      // operators of their own
      end();
      const two = c === "&" || text.startsWith("||", i);
      // An empty command is a syntax error, or a blank line.
      if (cur.words.length) all.push(cur);
      else if (c !== "\n") return null;
      if (cur.words.length) joins = two || c === "|";
      cur = { words: [], wild: [] };
      i += two ? 2 : 1;
    } else if (ref) {
      word += ref[0];
      open = braced = true;
      i += ref[0].length;
    } else if (/[*?[\]]/.test(c)) {
      word += c;
      open = wild = true;
      i++;
    } else {
      // At the start of a word: a comment, zsh's `=name`, a negation.
      if (!PLAIN.test(c) || (!open && /[#=!]/.test(c))) return null;
      // `~/x` and git's `HEAD~2`, not `~+`, `~name` or `x=~`.
      if (c === "~" && (open ? /[=:]$/.test(word) : !/^~(?:[\/ \t\n;|&]|$)/.test(text.slice(i)))) return null;
      // `{1},x}` is two words to bash, and a brace elsewhere in the word could close it.
      if (braced && c === ",") return null;
      word += c;
      open = true;
      i += c.length;
    }
  }
  end();
  if (cur.words.length) all.push(cur);
  else if (joins) return null;      // `a &&` waits for a command
  return all.length ? all : null;
}

const GIT_READS = new Set(["diff", "log", "show", "blame", "status", "rev-parse", "ls-files"]);
// With one of these `git branch` lists; without, a name makes a branch.
const BRANCH_LISTS = /^(?:--list|-l|--(?:no-)?contains|--(?:no-)?merged)(?:=|$)/;
const BRANCH_READS = /^(?:--show-current$|--all$|--remotes$|--verbose$|-[arv]+$|--(?:sort|format)=)/;

// Options that start another program: a diff or merge driver, man, gpg. git takes a `-`, `+`
// or space between a format's % and its letter.
const GIT_RUNS = /^--ext|^--help$|^-h$|^--remerge-diff|^--diff-merges(?:$|=r)|^--show-signature|%[-+ ]?G|%\(\*?signature/;

function gitReads(args: string[], wild: boolean[], branchLists: boolean): boolean {
  let i = 0;
  for (; i < args.length; i++) {
    if (args[i] === "-C") i++;
    else if (args[i] !== "--no-pager") break;
  }
  // A wildcard can become a file named like an option. Quoted, git reads it as a pattern.
  if (wild.includes(true)) return false;
  const [verb, ...rest] = args.slice(i);
  if (verb === "branch") {
    if (!branchLists) return rest.length === 1 && rest[0] === "--show-current";
    const flags = rest.filter((a) => a.startsWith("-"));
    if (rest.some((a) => GIT_RUNS.test(a) || /^--(?:sort|format)=.*signature/s.test(a))) return false;
    return flags.every((a) => BRANCH_READS.test(a) || BRANCH_LISTS.test(a))
      && (flags.length === rest.length || flags.some((a) => BRANCH_LISTS.test(a)));
  }
  return GIT_READS.has(verb)
    && !rest.some((a) => GIT_RUNS.test(a) || (a.startsWith("--output") && !a.startsWith("--output-indicator-")));
}

/** Tools whose other options write a file or run a program: only these options pass. */
const LISTINGS: { start: string[]; needs?: RegExp; options: RegExp }[] = [
  // Without --locked, cargo may write Cargo.lock.
  { start: ["cargo", "tree"], needs: /^--(?:locked|frozen)$/,
    options: /^(?:-[iedpvqfF]|--(?:locked|frozen|offline|invert|package|edges|duplicates|depth|prefix|no-dedupe|format|all-features|features|no-default-features|workspace|all|exclude|target|manifest-path|charset|verbose|quiet)(?:=.*)?)$/s },
  { start: ["npm", "ls"],
    options: /^(?:-[aglp]|--(?:all|depth|json|long|parseable|global|omit|include|link|package-lock-only|workspaces?)(?:=.*)?)$/s },
  { start: ["pip", "list"],
    options: /^(?:-[oule]|--(?:outdated|uptodate|local|editable|exclude-editable|include-editable|user|not-required|pre|format|exclude)(?:=.*)?)$/s },
  { start: ["go", "list"],
    options: /^--?(?:m|json|f|deps|e|test|versions|u|find|retracted)(?:=.*)?$/s },
];
const FIND_WRITES = /^-(?:delete|exec|execdir|ok|okdir|fprint|fprint0|fprintf|fls)$/;

function reads(agent: string, { words, wild }: Command): boolean {
  if (words[0] === "cd") return words.length === 2 && !words[1].startsWith("-") && !wild[1];
  if (words[0] === "git") return gitReads(words.slice(1), wild.slice(1), agent !== "code-reviewer");
  if (agent === "code-reviewer") return false;
  if (words[0] === "ls" || words[0] === "cat") return true;
  if (wild.includes(true)) return false;
  if (words[0] === "find") return !words.some((a) => FIND_WRITES.test(a));
  const tool = LISTINGS.find((t) => t.start.every((w, n) => words[n] === w));
  if (!tool) return false;
  const flags = words.slice(tool.start.length).filter((a) => a.startsWith("-"));
  return flags.every((a) => tool.options.test(a)) && (!tool.needs || flags.some((a) => tool.needs!.test(a)));
}

/** Whether every command of `text` only reads. `agent` is one of GUARDED. */
export function onlyReads(agent: string, text: unknown): boolean {
  const all = typeof text === "string" ? commands(text) : null;
  return all !== null && all.every((c) => reads(agent, c));
}

/** The agents held to it. The others this package ships may write. */
export const GUARDED = new Set(["code-reviewer", "architecture-researcher"]);

const HINT: Record<string, string> = {
  "code-reviewer": "git diff, log, show, blame, status, rev-parse, ls-files, and branch --show-current",
  "architecture-researcher": "git log, show and branch lists, ls, cat, find, cargo tree --locked, npm ls, pip list, go list",
};
const refusal = (agent: string): string =>
  `${agent} only reads: ${HINT[agent]}. No other command, no $ or backquote, no redirect to a file; put a pattern or a format in single quotes.`;

const PASSED_MAX = 256;

/** `isOurs(name)`: whether the agent of that name is this package's copy. */
export function createReadOnlyShell(isOurs: (agent: string) => Promise<boolean>) {
  return async (ctx: any): Promise<void> => {
    const passed = new Set<string>();
    const held = async (agent: string): Promise<boolean> => {
      if (!GUARDED.has(agent)) return false;
      try { return await isOurs(agent); } catch { return true; }
    };
    await ctx.tool.hook("execute.before", async (event: any): Promise<void> => {
      // `bash` is a name OpenCode takes for `shell`.
      if (!/^(?:shell|bash)$/i.test(String(event?.tool)) || !(await held(event.agent))) return;
      // Some providers number their calls, so an id can come back.
      const call = `${event.sessionID} ${event.id}`;
      passed.delete(call);
      if (!onlyReads(event.agent, event.input?.command)) throw new Error(refusal(event.agent));
      passed.add(call);
      while (passed.size > PASSED_MAX) passed.delete(passed.values().next().value as string);
    });
    await ctx.tool.hook("execute.after", (event: any): void => {
      passed.delete(`${event?.sessionID} ${event?.id}`);
    });
    await ctx.permission.hook("evaluate", async (event: any): Promise<void> => {
      if (event?.action !== "shell" || event.effect === "deny" || !(await held(event.agent))) return;
      if (passed.has(`${event.sessionID} ${event.source?.id}`)) return;
      event.effect = "deny";
      event.message = refusal(event.agent);
    });
  };
}
