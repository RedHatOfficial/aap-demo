# Writing a command plugin

A command plugin is a Python package that adds a top-level command to `aap-demo`. Once it is
installed next to aap-demo, `aap-demo hello` runs it with the same global options, help style
and error handling as the built-in commands. Use a plugin for tooling that belongs beside
aap-demo but not in it, such as team workflow helpers, experiments or site-specific commands.
The design is in [ADR-051](../adr/051-cli-command-plugins.md).

Plugins work with the Python `aap-demo` command, not the older Bash or PowerShell command.

## A minimal plugin

```text
aap-demo-hello/
  pyproject.toml
  src/aap_demo_hello/plugin.py
```

`pyproject.toml` declares an entry point in the `aap_demo.commands` group. The entry point's
name becomes the command name:

```toml
[project]
name = "aap-demo-hello"
version = "0.1.0"
requires-python = ">=3.10"

[project.entry-points."aap_demo.commands"]
hello = "aap_demo_hello.plugin"
```

`plugin.py` declares the interface version and a `register` function:

```python
"""aap-demo hello: an example command plugin."""

import argparse

AAP_DEMO_PLUGIN_API = 1


def register(add):
    parser = add("Say hello to the cluster")
    parser.add_argument("--name", default="world", help="who to greet")
    parser.set_defaults(func=hello)


def hello(ctx, args: argparse.Namespace) -> int:
    result = ctx.runner.run(["kubectl", "get", "nodes", "-o", "name"])
    nodes = len(result.stdout.split()) if result.ok else 0
    ctx.console.success(f"Hello {args.name}, the cluster has {nodes} node(s)")
    return 0
```

Install it into the same environment as aap-demo. With pipx:

```bash
pipx inject aap-demo ./aap-demo-hello        # or a package name or git URL
aap-demo hello --name team
aap-demo version                             # lists loaded plugins
```

## The interface (version 1)

| Piece | What aap-demo expects |
| --- | --- |
| Entry point | A name in the `aap_demo.commands` group, made of lowercase letters, digits and dashes. It cannot match a built-in command or alias. |
| `AAP_DEMO_PLUGIN_API` | `1`. aap-demo skips plugins that declare a version it does not support. |
| `register(add)` | Called while aap-demo builds its parser. Call `add(help)` once. It returns your command's `argparse.ArgumentParser`, which already has the global options (`--quiet`, `--output`, `--kubeconfig` and the rest). Add arguments or subcommands to it, then `set_defaults(func=handler)`. |
| `handler(ctx, args)` | Returns an exit code. `ctx` is the same `AppContext` the built-in commands get. |

What a handler can use from `ctx`:

- `ctx.console`: `out`, `info`, `success`, `warn` and `detail` print in aap-demo's style and
  respect `--quiet`.
- `ctx.runner.run(argv)` runs a command with the aap-demo kubeconfig and environment. Check
  `.ok`, `.stdout` and `.stderr` on the result. If the program is not installed, it raises a
  clean aap-demo error that names the missing tool.
- `ctx.output`: the `--output` mode. `aap_demo.core.output.render(ctx.console, data,
  output=ctx.output, text=...)` prints `data` as JSON or YAML, or your text otherwise.
- `ctx.config`, `ctx.paths` and `ctx.env`: the resolved settings, aap-demo's directories, and
  the environment for this run.

To fail with a clean message, raise `aap_demo.core.errors.AapDemoError(message, hint=...)`.
aap-demo prints it like its own errors and exits with status 1.

## When a plugin can't load

aap-demo never stops working because of a plugin. It skips a plugin, and prints one warning
naming it, when the plugin:

- fails to import;
- declares an API version this release does not support;
- uses a taken name;
- has no `register`;
- raises inside `register`, or never calls `add`.

The rest of aap-demo keeps working. Warnings are not printed with `--quiet` or
`--output json|yaml`.

Set `AAP_DEMO_NO_PLUGINS=1` to run without any plugins, for example to check whether a problem
comes from aap-demo or from a plugin.

## Notes for plugin authors

- A plugin runs inside aap-demo with your permissions, like any installed package. Only install
  plugins you trust.
- Keep imports in `register` light. aap-demo builds its parser on every run, so import heavy
  libraries inside the handler instead.
- If the tool also needs to run where aap-demo is not installed, such as a CI job, ship a
  standalone console script in the same package as well. The plugin entry point is an extra way
  in, not a replacement.
- A future interface version will be announced in the changelog. aap-demo will accept the old
  and new versions side by side for a while.
