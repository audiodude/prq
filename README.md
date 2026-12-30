# prq

An AI review queue for pull requests from outside contributors. prq polls a GitHub repo, reviews every new PR head with [omp](https://github.com/can1357/oh-my-pi) in an offline sandbox, and gives you a triage list sorted by what to do next: push the reviewer's fixes, send the findings back to the author, approve, or merge.

Nothing reaches GitHub until you press a key and confirm.

> **wp1-specific for now.** The core (polling, state, triage UI, push/send/approve, merge queue) works for any repo, but the review sandbox is built for [openzim/wp1](https://github.com/openzim/wp1): its Python/pipenv and pnpm dependencies, MariaDB and Redis test services, and the environment section of the reviewer prompt. See [Using it on another repo](#using-it-on-another-repo).

## How it works

```mermaid
flowchart LR
  T[systemd timer, every 5 min] --> P[prq poll]
  P -->|new head SHA| S[sandbox: omp reviews the PR]
  S --> O[REVIEW.md, fix patches, draft comment]
  O --> U[prq: triage list]
  U -->|p| G1[push fixes to the contributor's branch]
  U -->|s| G2[request changes with the draft comment]
  U -->|a / m| G3[approve / add to the merge queue]
```

- **Which PRs:** every open PR except those by repo collaborators, bots, you, and authors in `ignore_authors`. Drafts are skipped by default.
- **When:** each new head SHA is reviewed once. A push from the author triggers a re-review against the previous one (`git diff prev-review pr`), and the previous findings are checked off. Fixes you push with prq don't trigger a re-review.
- **What the reviewer does:** reviews adversarially, runs the tests (including checking that new tests fail on the base branch), and sorts each finding into one of two buckets:
  - **me:** small, unambiguous fixes. It commits them, and they're exported as patches for `prq push`.
  - **author:** anything that needs a decision. These go into a draft review comment for `prq send`.

### Sandbox

PR code and PR text are untrusted input to an agent with a shell, so each review runs in containers with no internet and no GitHub credentials:

- **Dependency install:** a prep container with network access but no credentials installs the PR's dependencies, only when its lockfiles differ from main's.
- **Review:** the reviewer container sits on an internal Docker network. It shares localhost with its own MariaDB and Redis, so the full test suite runs.
- **Model access:** the only way out is a relay container to the host's `omp auth-gateway`. The gateway hands the sandbox a client token scoped to one model on your account; your provider credentials never enter the container.
- **Git isolation:** the checkout is a separate repository that reads your clone's objects read-only, so a PR can't plant hooks or config in your real `.git`.
- **Network requests:** when the reviewer needs the internet (a registry, an API, an install), it lists commands in its result instead of guessing. Nothing runs until you approve it with `n`. Approved commands run in a networked copy of its sandbox with no credentials, never on the host. That copy can still reach your local network, so read each command before approving it.
- **Pushing:** only prq itself, outside the sandbox, touches `gh` or `git push`, and only after you confirm.

The reviewer's fix commits are authored with the name and email from your clone's git config, because they're pushed to the contributor's branch as you.

## Requirements

- Linux with systemd user services and Docker
- [omp](https://github.com/can1357/oh-my-pi), logged in to the model's provider (`omp usage accounts` should list an account)
- `gh`, authenticated, with push access to the repo
- A local clone of the repo
- Optional: `fzf` for the triage UI, `glow` for rendered markdown, `notify-send` for desktop notifications

## Setup

```sh
git clone https://github.com/audiodude/prq ~/code/prq
mkdir -p ~/.config/prq
cat > ~/.config/prq/config.toml <<'EOF'
repo = "openzim/wp1"
checkout = "~/code/wp1"
EOF
~/code/prq/prq setup
```

`prq setup`:
- symlinks `prq` into `~/.local/bin`;
- creates the gateway client token and its model scope in `~/.config/prq/`;
- installs and starts the systemd units (`prq-broker`, `prq-gateway`, and the `prq-poll` timer);
- builds the sandbox image.

Use `prq setup --no-timer` to set everything up without starting the poller.

State and review outputs live in `~/.local/state/prq/`.

## Usage

Run `prq` with no arguments for the triage UI: PRs grouped by next step on one side, the selected PR's review on the other. It updates live while reviews run.

| Key | Action |
|---|---|
| `enter` / `d` / `c` | full review / fix patches / draft author comment |
| `o` / `l` | open the PR in the browser / run log |
| `p` | push the fix commits to the contributor's branch |
| `s` / `e` | send the draft as a "request changes" review / edit it first |
| `b` | bingo: get the reviewed commit merged without you (see below) |
| `a` / `m` | approve / approve and merge (or enqueue, if the branch has a merge queue). If required checks are still running, the poller merges once they pass |
| `r` | re-review at the current head |
| `R` | resolve conflicts: the reviewer merges main into the PR in its sandbox, resolves the conflicts and re-runs the affected checks. The merge (plus any earlier fixes) comes back as a git bundle, pushed as a fast-forward by `p` or `b`. `prq resolve N "extra instructions"` adds guidance |
| `f` | fix failing CI: the reviewer gets the failed jobs' logs, finds the cause and commits a fix (pushed with `p` or `b`), or says in its reply that the failure is flaky or not the PR's fault. `prq fixci N "extra instructions"` adds guidance |
| `t` | tell or ask the reviewer about its review: "fix the second nit too", "why is the lock safe here?". It runs a follow-up on the same head that keeps its earlier fixes, answers at the top of the review (and in a notification), and updates the review, patches and draft comment if the message changes them. The whole conversation on that head is shown and carried into later follow-ups |
| `n` | decide the reviewer's network requests: approve, edit or deny each command (with an optional note). Approved ones run on its branch in a networked, credential-free copy of the sandbox; a follow-up review then gets their output, exit codes and any file changes (as patches), and decides what to do with them. PRs waiting on you are listed under REVIEWER NEEDS NETWORK ACCESS, and bingo stops there |
| `ctrl-r` | sync with GitHub now |
| `?` | switch the preview layout |

Every action that touches GitHub asks for confirmation. The same actions are subcommands: `prq ls`, `show`, `push`, `send`, `approve [--merge]`, `bingo`, `resolve`, `fixci`, `net`, `review`, `tell N "message"`, `sync`, `log`, `open`, `status`. Run `prq <command> --help` for details.

**Bingo (`b`, `prq bingo N`):** one confirmation, then prq works the reviewed commit through to merged on its own: it pushes unpushed fixes, has the reviewer resolve conflicts with main, has it fix failing CI (then re-runs the failed jobs once, in case of a flake), approves, and merges or adds it to the merge queue, re-queuing it if it drops out. The poller carries it on between steps, and the PR is listed under BINGO with what it's doing. Corrective steps and errors count as attempts (`bingo_max_attempts`, with exponential backoff after errors). It stops, lists the PR under BINGO STOPPED and notifies you when it needs you: the author pushed, the PR got held or closed, the reviewer couldn't resolve or fix something, or the attempts or `bingo_max_hours` ran out. `b` again restarts it; `prq bingo N --cancel` stops it.

**Holding a PR:** label it `on-hold` on GitHub. It's listed under ON HOLD (even if it also conflicts with main; the conflict is noted on its line and doesn't notify) and `prq approve --merge` refuses it. Remove the label to release it.

**Remote use:** `ssh -t <host> prq`. Over SSH, `o` copies the PR URL to your local clipboard (OSC 52) instead of opening a browser on the host.

## Configuration

`~/.config/prq/config.toml`. All keys are optional:

| Key | Default | |
|---|---|---|
| `repo` | `openzim/wp1` | GitHub repo to poll |
| `checkout` | `~/code/starred/wp1` | local clone used for fetching and pushing |
| `model` | `anthropic/claude-opus-5-5` | review model (provider/model, as omp names it) |
| `thinking` | `high` | reasoning effort |
| `concurrency` | `2` | reviews at once |
| `max_minutes` | `60` | per-review timeout |
| `net_minutes` | `10` | time limit for each approved network request |
| `max_attempts` | `2` | retries for a failed review |
| `skip_drafts` | `true` | don't review draft PRs |
| `ignore_authors` | `[]` | extra logins to skip |
| `memory` / `cpus` | `8g` / `4` | sandbox limits |
| `notify` | `true` | desktop notification when a review finishes |
| `hold_label` | `on-hold` | label that marks a PR as on hold |
| `bingo_max_attempts` | `5` | corrective steps and errors a bingo tolerates before it stops |
| `bingo_max_hours` | `24` | how long a bingo keeps trying |

## Using it on another repo

These are the wp1-specific parts to change ([generalizing them is tracked here](https://github.com/audiodude/prq/issues/1)):

- `image/Dockerfile` and `image/prep.sh`: the toolchain and dependency install
- `image_tag` in `prq`: which lockfiles are copied from main into the image's build context
- the MariaDB/Redis services and `image/db/`: test databases
- `review-prompt.md`: the "Environment" section that tells the reviewer what's installed
- `IMAGE_REPO` in `prq`, and the systemd unit descriptions

## Tests

```sh
uv run pytest
```

The tests load `prq` as a module, keep state in a temp dir, and stub GitHub, so they never touch your real queue or any PR. They cover triage, bingo, syncing and the merge queue, follow-up inputs, pushing (against local git repos), and network requests. The test that runs commands in a container needs Docker and is skipped without it. CI runs the suite on every push and PR.

---

Written with AI assistance (Claude, via omp).
