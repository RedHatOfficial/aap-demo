---
type: Reference
title: Changelog
description: Notable documentation and add-on changes in this repository.
tags: [changelog, addons]
status: draft
stale_after: 2027-01-28
resource: https://github.com/RedHatOfficial/aap-demo
---

# Changelog

## Unreleased

- Add the experimental EDA Playground addon to the legacy Bash command on
  macOS and Linux. Its image remains hosted in the maintainer's personal GHCR
  namespace and is not supported for production use.
- The Python `aap-demo enable eda-playground` path now supplies a pinned default
  image. `EDA_PLAYGROUND_IMAGE` remains available as an override; the legacy
  `aap-demo-v1` command still requires it explicitly.
