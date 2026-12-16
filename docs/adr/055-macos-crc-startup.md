---
type: Decision
title: Keep CRC running after a noninteractive macOS launch
description: On macOS, use the published CRC executable for setup and isolate noninteractive starts from the launcher's session.
---

# ADR-055: Keep CRC Running After a Noninteractive macOS Launch

**Status**: Proposed

**Date**: 2026-12-16

## Context

A script can finish `aap-demo create` successfully and still leave no running VM
for the next command. On macOS, the VM process (`vfkit`) can exit with the
session that launched CRC. A second problem appears on restart. CRC records the
executable path during setup and can reject a later invocation from a different
path. The package installer extracts CRC into a versioned cache, while a new
shell normally finds `~/.local/bin/crc`.

## Decision

After publishing CRC from the macOS package, put `~/.local/bin` first on the
command's search path so setup and later starts use the same executable.
This extends the installation decision in [ADR-052](052-crc-install-needs-admin-prompt.md).

On macOS, when standard input is not a terminal, run `crc start` in a new
session with standard input disconnected. Use the same helper for creation,
retries and explicit starts. Keep the temporary kubeconfig for each invocation.

## Consequences

The VM can outlive a noninteractive launcher. The CLI still waits for CRC,
streams its output and reports failures and timeouts. Interactive macOS starts
stay attached so users can answer prompts. Linux and Windows behavior is unchanged.
