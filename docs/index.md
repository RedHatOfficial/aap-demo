---
type: Guide
title: AAP Demo documentation
description: Where to start, and the list of guides, references, and examples.
tags: [overview, okf]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
---

# AAP Demo documentation

The [project home page](../README.md) is the short start. These pages are the rest.

## Guides

- [Install](guides/install.md) - Put the `aap-demo` command on your computer and update it later.
- [First deploy](guides/first-deploy.md) - Create the local cluster and install Ansible Automation Platform.
- [Choose a version](guides/choose-a-version.md) - Deploy AAP 2.7 or try 2.6.
- [Choose an OpenShift version](guides/openshift-version.md) - Build the cluster on OpenShift 4, a
  specific 4.x version, or 5.
- [Subscription](guides/subscription.md) - Get a manifest and apply it, or sign in through AAP.
- [Daily use](guides/daily-use.md) - Start, stop, pause, and check the cluster.
- [Add-ons](guides/addons.md) - Python CLI add-ons, plus extras that still use the older command.
- [Galaxy authentication](collection-authentication.md) - Store and refresh the token used by Product Demos.
- [Monitoring](monitoring.md) - Optional AAP-focused Prometheus and Grafana dashboards.
- [OPA Policy as Code](../addons/opa/README.md) - Install Open Policy Agent and configure AAP policy job templates.
- [The older command](guides/older-command.md) - Keep using the bash command for work that has not moved over.
- [Command plugins](guides/plugins.md) - Add your own commands to `aap-demo` with a Python package.

## Concepts

- [What aap-demo is](concepts/what-aap-demo-is.md) - A local demo tool, and what the 2.0.0 release candidate is.
- [Two ways to run it](concepts/two-ways-to-run.md) - The new command and the older one, and why both still matter.

## Architecture decisions

- [Architecture Decision Records](adr/README.md) - Accepted and proposed architecture decisions for the project.

## Reference

- [Changelog](CHANGELOG.md) - Notable changes to add-ons and documentation.
- [Commands](reference/commands.md) - What each command does.
- [Maintainers](reference/maintainers.md) - Who maintains aap-demo, and where to reach them.
- [Settings](reference/settings.md) - Memory, disk, channels, and file locations.
- [Windows Python migration](reference/windows-python-migration.md) - Current transition and the Python-only Windows target.

## Examples

- [First cluster](examples/first-cluster.md) - From an empty machine to a page you can open.
- [AAP 2.6](examples/aap-2-6.md) - One deploy that asks for the 2.6 channel.
