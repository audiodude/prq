#!/bin/bash
# Runs inside the prep container: network on, no credentials, PR checkout
# at /work. Brings the image's baked (main) dependencies up to the PR's
# lockfiles. Failures are logged, not fatal: the reviewer reads this log.
set -uo pipefail
cd /work

step() { echo "== $*"; }

if [ -f Pipfile.lock ] && [ "$(sha256sum Pipfile.lock | cut -d' ' -f1)" != "$(cat /opt/prq/pipfile-lock.sha)" ]; then
  step "Pipfile.lock differs from main: installing the PR's Python deps"
  pipenv requirements --dev > /tmp/req.txt && pip install --no-cache-dir -q -r /tmp/req.txt \
    || echo "!! Python dependency install failed"
else
  step "Pipfile.lock matches main"
fi

if [ -f .pre-commit-config.yaml ] && [ "$(sha256sum .pre-commit-config.yaml | cut -d' ' -f1)" != "$(cat /opt/prq/pre-commit.sha)" ]; then
  step ".pre-commit-config.yaml differs from main: installing hooks"
  pre-commit install-hooks || echo "!! pre-commit install-hooks failed"
fi

if [ -f wp1-frontend/package.json ]; then
  step "pnpm install (wp1-frontend)"
  (cd wp1-frontend && pnpm install --frozen-lockfile --prefer-offline --reporter=append-only) \
    || echo "!! pnpm install failed"
fi
step "prep done"
