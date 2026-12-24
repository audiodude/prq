# Sandbox for reviewing one wp1 pull request with omp.
#
# Build context (assembled by `prq image`): this directory plus deps/, which
# holds main's Pipfile, Pipfile.lock, .pre-commit-config.yaml and the
# frontend's package.json / pnpm-lock.yaml / pnpm-workspace.yaml. Baking
# main's dependencies here keeps per-PR prep to the lockfile delta.
FROM python:3.14-slim-trixie

ARG UID=1000
ARG GID=1000
ARG NODE_MAJOR=22
ARG PNPM_VERSION

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      git curl ca-certificates unzip xz-utils ripgrep jq mariadb-client less procps \
      build-essential pkg-config libmariadb-dev \
 && rm -rf /var/lib/apt/lists/*

# Node (frontend build, prettier) and pnpm.
RUN arch=x64 \
 && ver=$(curl -fsSL https://nodejs.org/dist/index.json | jq -r "[.[] | select(.version | startswith(\"v${NODE_MAJOR}.\"))][0].version") \
 && curl -fsSL "https://nodejs.org/dist/${ver}/node-${ver}-linux-${arch}.tar.xz" | tar -xJ -C /opt \
 && ln -s "/opt/node-${ver}-linux-${arch}" /opt/node
ENV PATH=/opt/node/bin:$PATH

# omp itself is not installed: prq bind-mounts the host's binary read-only
# at /usr/local/bin/omp, so the sandbox always runs the host's version.

RUN groupadd -g "$GID" prq && useradd -m -u "$UID" -g "$GID" -s /bin/bash prq \
 && mkdir -p /opt/venv /opt/pre-commit /opt/prq /work /out \
 && chown prq:prq /opt/venv /opt/pre-commit /opt/prq /work /out

USER prq
ENV VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:/opt/node/bin:/usr/local/bin:/usr/bin:/bin \
    PIPENV_VERBOSITY=-1 \
    PRE_COMMIT_HOME=/opt/pre-commit \
    CYPRESS_INSTALL_BINARY=0 \
    PNPM_HOME=/home/prq/.local/share/pnpm \
    COREPACK_ENABLE_DOWNLOAD_PROMPT=0

RUN npm config set prefix /home/prq/.npm-global \
 && npm install -g "pnpm@${PNPM_VERSION}" >/dev/null
ENV PATH=/home/prq/.npm-global/bin:$PATH

COPY --chown=prq:prq deps/ /opt/prq/deps/

# Python deps from main's lockfile into /opt/venv. `pipenv` inside the venv
# reuses it (VIRTUAL_ENV is set), so `pipenv run …` works too.
RUN python -m venv /opt/venv \
 && pip install --no-cache-dir pipenv \
 && cd /opt/prq/deps \
 && pipenv requirements --dev > /tmp/req.txt \
 && pip install --no-cache-dir -r /tmp/req.txt \
 && sha256sum Pipfile.lock | cut -d' ' -f1 > /opt/prq/pipfile-lock.sha

# Frontend store for main's lockfile; prep links node_modules from it.
RUN cd /opt/prq/deps/frontend \
 && pnpm fetch --frozen-lockfile

# pre-commit hook environments for main's config.
RUN cd /tmp && git init -q pc && cd pc \
 && cp /opt/prq/deps/.pre-commit-config.yaml . \
 && pre-commit install-hooks \
 && cd / && rm -rf /tmp/pc \
 && sha256sum /opt/prq/deps/.pre-commit-config.yaml | cut -d' ' -f1 > /opt/prq/pre-commit.sha

# prq mounts models.yml (the gateway provider) into this directory at run time.
RUN mkdir -p /home/prq/.omp/agent
COPY --chown=prq:prq prep.sh /opt/prq/prep.sh

RUN git config --global init.defaultBranch main \
 && git config --global advice.detachedHead false

WORKDIR /work
