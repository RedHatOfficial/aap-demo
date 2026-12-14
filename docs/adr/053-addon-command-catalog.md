---
type: Decision
title: Add-on command catalog
description: Discover the installer and lifecycle commands for each aap-demo add-on from the Python CLI.
---

# ADR-053: Add-on Command Catalog

**Status**: Proposed

**Date**: 2026-12-11

## Context

The Python CLI can install add-ons through native handlers or bundled Bash scripts.
Other add-ons still use the legacy CLI or a standalone script. The generic fallback
previously suggested `aap-demo-v1 enable NAME` for every unregistered name, including
typos and removal requests. Users need the actual command before they set up or
connect to a cluster.

## Decision

- Provide `aap-demo addon list` to discover installers and `aap-demo addon info NAME`
  to find setup, removal, and status commands. Both work without a cluster and
  support the CLI's JSON and YAML output formats.
- Build the Python and bundled Bash entries from the same registry, aliases, and
  status handlers used for dispatch. Include directly callable product-demo
  domains and describe the old in-cluster Ollama cleanup separately from host setup.
- Keep an explicit list of entry points outside the registry. Portal, Portal
  Operator, AO PR Testing, and Private Automation Hub remote setup use
  `aap-demo-v1`. The standalone registry uses its checkout script. OLM and
  developer subscription attachment are part of deployment.
- Use the same catalog to show the relevant command or instructions for an
  unsupported enable, disable, or status request. An unknown name points to
  `aap-demo addon list`. Legacy-only commands such as `wire` point to the
  corresponding `aap-demo-v1` command.
- When an add-on moves to the Python command, remove its legacy catalog entry
  and register its handler. Tests check that registry entries and aliases appear
  in the catalog and that checkout installers have a catalog entry or alias.

## Consequences

### Positive

- Users can find the right command before changing a cluster. A removal request
  for a legacy add-on points to removal or to where the resource is managed.
- Python and bundled Bash entries follow changes to the registry automatically.

### Negative

- Maintainers need to update the explicit entry points when a legacy operation
  moves or its interface changes.

### Neutral

- Existing handlers still own installation and removal. The catalog identifies
  bundled Bash installers as macOS and Linux only while the Python ports are in progress.

## Alternatives Considered

- **Document the mapping only in the guides.** Users would still see generic CLI
  errors, and maintainers would need to keep a separate list of Python handlers.
- **Discover installers by scanning checkout directories.** A directory does not
  say which CLI accepts its name, and Python installations can lack a checkout.

## References

- [ADR-040](040-addon-framework-and-bash-fallback.md)
- [ADR-042](042-eda-playground-on-python-command.md)
- [ADR-045](045-ao-on-python-command.md)
- [Add-on command guidance issue #432](https://github.com/RedHatOfficial/aap-demo/issues/432)
- [Python-owned Windows setup PR #380](https://github.com/RedHatOfficial/aap-demo/pull/380)
- [Native Python ports for Bash add-ons #441](https://github.com/RedHatOfficial/aap-demo/issues/441)
