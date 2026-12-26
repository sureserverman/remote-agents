# Staged Planning for Pi

An eleven-skill pipeline that turns a vague idea into executed work and keeps each
project's contracts and records honest: brainstorm a design, write a plan whose stages
end in runnable checks, execute it Red-Green with honest gates and code review, and keep
a backlog, decisions and a maturity checklist. This is the Pi build of the plugin.

## Install

Pi 1.11.0 or later is the tested target. Install the built package directory locally:

```bash
pi install <clone>/packages/pi
```

Check what loaded with:

```bash
pi list
```

Personal packages are written to `~/.pi/agent/settings.json`. To install into one
project's `.pi/settings.json`, add `--local` and trust the project when Pi asks (or pass
`--approve`). Remove the package with `pi remove <clone>/packages/pi`.

## Skills

Pi discovers every skill in the package manifest. Each skill is invoked explicitly with
`/skill:<name>` or loaded by the model from its description: `brainstorming`,
`architecting-projects`, `planning-projects`, `executing-plans`,
`applying-design-handoff`, `honest-gates`, `backlog`, `decisions`, `workflow-spec`,
`project-maturity` and `migrating-plans`.

## Agent roles

`architecture-researcher`, `code-reviewer` and `design-handoff-reproducer` ship as
unpinned role data with Pi tool names; `code-reviewer` declares only `read`, `grep`,
`find` and `ls`. They run as isolated Pi children through the package's extension once
the dispatch adapter is enabled.

## Diagnostic command

The package's extension entry exposes `/planning-diagnose`, which reports the package
path, the supported extension API and whether required helpers resolve relative to the
installed module. An incompatible Pi extension API fails loudly at load instead of
loading a partial toolset.

## Limits

The repository's `docs/host-matrix.md` records every feature's status on each host.
