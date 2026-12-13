---
type: Decision
title: CLI command plugins
description: Installed Python packages can add top-level aap-demo subcommands through an entry-point group, with a versioned interface that cannot replace built-in commands.
---

# ADR-051: CLI Command Plugins

**Status**: Proposed

**Date**: 2026-12-11

**Authors**: Adam Knochowski

## Context

Some tools belong next to aap-demo without belonging in it. A team's internal workflow tooling,
an experiment, or a site-specific helper is useful to the people who run aap-demo, but it has
its own release cadence, its own dependencies and, sometimes, a private home. Today such a tool
has to ship as a separate command, `aap-demo-foo`. That brings problems:

- The commands drift apart in style: help output, global options, error format.
- Shell completion treats `aap-demo-foo` as a different program, and tab completion on
  `aap-demo` offers nothing for it.
- Users have to learn which hyphenated command does what.

The Python command builds its whole interface as one argparse tree (`build_parser` in
`src/aap_demo/cli/main.py`). Every subcommand registers a handler with
`set_defaults(func=handler)`, and handlers share one form, `handler(ctx, args) -> int`. Adding
a subcommand from outside the package therefore needs only a way to find it and a contract for
`register` and the handler. aap-demo already depends on `argcomplete` for completion, which is
not implemented yet (`aap-demo completion`). Plugins that join the argparse tree get completion
when it lands.

Constraints:

- A broken or incompatible plugin must never stop `aap-demo` itself from working.
- A plugin must not be able to change or shadow a built-in command.
- The interface becomes a public contract, so it has to be versioned from the start.
- No new runtime dependency. `importlib.metadata` is in the standard library on every supported
  Python.

## Decision

aap-demo loads command plugins from the Python entry-point group `aap_demo.commands`.

1. **Discovery.** `build_parser` reads `importlib.metadata.entry_points(group="aap_demo.commands")`
   after it adds the built-in commands. Each entry point names a module or object, and the
   entry-point name is the subcommand name, for example `hello = "aap_demo_hello.plugin"`.
   Names are lowercase letters, digits and dashes.
2. **Interface, version 1.** The loaded object provides:
   - `AAP_DEMO_PLUGIN_API = 1`, the interface version it implements;
   - `register(add)`. `add(help)` creates the plugin's own subcommand, named by its entry point,
     through the same helper the built-in commands use. It returns an `argparse.ArgumentParser`
     that already has aap-demo's global options and formatter. The plugin adds its arguments and
     nested subcommands to that parser and calls `set_defaults(func=handler)`. A plugin can add
     only its own command, once;
   - handlers of the form `handler(ctx: AppContext, args: argparse.Namespace) -> int`, the same
     form the built-ins use. They get the resolved configuration, runner, console and output
     mode.
3. **Safety.**
   - A plugin whose `AAP_DEMO_PLUGIN_API` aap-demo does not support is skipped.
   - A name that matches a built-in command or alias is skipped.
   - A plugin that raises while loading or registering is skipped, and anything it had already
     added to the parser is removed. So is a plugin that never calls `add`.
   - Each skip prints one warning line to stderr, naming the plugin and the reason. Nothing is
     printed with `--quiet` or structured output (`--output json|yaml`). Every other command
     keeps working. Even a failure to list installed packages only skips plugins.
   - `AAP_DEMO_NO_PLUGINS=1` turns discovery off for a run, for debugging and for CI that must
     not pick up plugins installed on the machine.
4. **Visibility.**
   - `aap-demo --help` lists plugin commands with the built-ins, marked `(plugin)`.
   - `aap-demo version` lists each loaded plugin with its distribution name and version, and
     `--output json` adds a `plugins` list.
   - A plugin's errors and exit codes go through the same handling as built-in commands, so
     error output stays consistent, including the version footer from #406.
5. **Installation.** A plugin is an ordinary Python distribution with an entry point in the
   `aap_demo.commands` group. With a pipx install of aap-demo it is added with
   `pipx inject aap-demo <plugin>`. With a virtualenv it is installed into the same
   environment. aap-demo ships no plugins and has no plugin index.
6. **Bash and PowerShell commands.** Not covered. Plugins apply to the Python command only.

A plugin may also ship its own standalone command for places where aap-demo is not installed,
such as a CI job. The entry point is an additional way in, not a requirement.

## Consequences

### Positive

- Tools that belong beside aap-demo show up under one command, with the same global options,
  help style, error handling, and later shell completion.
- Internal or experimental tools can live outside this repository, in private repositories if
  needed, without forking aap-demo.
- The interface reuses what built-in commands already do (`add`, `set_defaults(func=...)`, the
  `ctx, args` handler), so the loader is small.

### Negative

- `AAP_DEMO_PLUGIN_API` version 1 becomes a public contract. Changing `add`, `AppContext` or the
  handler form in an incompatible way needs version 2, and a period where aap-demo accepts both.
- A plugin runs in aap-demo's process with the user's permissions, like any installed package.
  Installing one is a trust decision, the same as `pipx inject` of any package. aap-demo does not
  sandbox or sign plugins.
- Startup reads installed entry points on every run. With a handful of distributions that costs
  milliseconds. Discovery is lazy: plugin modules are only imported when `build_parser` runs.
- Support reports can involve plugins. `aap-demo version` and the skip warnings help tell them
  apart from aap-demo bugs.

### Neutral

- Built-in commands, addons (`enable`/`disable`) and their registry are unchanged. Plugins add
  top-level commands, not addons.
- Without plugins installed, aap-demo behaves exactly as before.

## Alternatives Considered

### 1. Separate commands only (`aap-demo-foo`)

The status quo. It needs no work, but each tool reinvents global options and help, completion
does not connect, and users juggle several commands. Rejected as the only option, though a
plugin can still ship a standalone command next to its entry point.

### 2. Git-style external executables (`aap-demo foo` runs `aap-demo-foo` on PATH)

It's language-agnostic and familiar from `git` and `kubectl`. It was rejected because the
external program would not share aap-demo's parsed configuration, runner, console or output
modes, and argparse completion cannot see into it. It would also make any matching executable
on `PATH` part of aap-demo's command surface without the user installing it into aap-demo
deliberately.

### 3. Plugins as addons

Extend the addon registry so tools appear under `aap-demo enable`. It was rejected because
addons install things into the cluster, and these tools are commands about the user's
workflow. Mixing the two would blur `enable`/`disable` semantics.

### 4. Loading plugins from a configured directory

A `plugins:` setting that lists file paths or modules. It was rejected because entry points
already give discovery, versioned distributions, dependency resolution and clean uninstalls
through pip and pipx, without a second mechanism to maintain.

## References

- [ADR-001: Project CLI Architecture](001-project-cli-architecture.md)
- [ADR-008: Addon System](008-addon-system.md)
- `src/aap_demo/cli/plugins.py`: the loader
- [Writing a command plugin](../guides/plugins.md): the developer guide
- `src/aap_demo/cli/main.py`: `build_parser`, the `add` helper and `set_defaults(func=...)`
- `src/aap_demo/cli/completion.py`: argcomplete-based completion, not implemented yet
- [Python entry points specification](https://packaging.python.org/en/latest/specifications/entry-points/)
- [`pipx inject`](https://pipx.pypa.io/stable/docs/#pipx-inject)
- #406: version footer on errors
