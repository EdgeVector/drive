#!/usr/bin/env bash
# Setup for LastDrive product gates (app-lastdb-gates setup-command).
# M0-1: verify LastDB programs only. People fetch and reference_relay land with
# the node proof (M0-3). Expects LASTDB_BIN and LASTDB_REVISION from the shared workflow.
set -euo pipefail

test -n "${LASTDB_BIN:-}"
test -n "${LASTDB_REVISION:-}"
[[ "$LASTDB_REVISION" =~ ^[0-9a-f]{40}$ ]]
test -x "$LASTDB_BIN/lastdb"
test -x "$LASTDB_BIN/lastdbd"

# M0-1 gate does not start a node. Keep `lastdb dev` in this file so app-ci-rules
# R2 sees the preferred start path for later milestones that call lastdbd.
# Example for M0-3: lastdb dev up && lastdb dev exec owner -- ...
echo "gates_prepare: LastDB programs ready at $LASTDB_BIN (revision $LASTDB_REVISION)"
