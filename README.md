# pr-reviewer-recommender

Recommend and request PR reviewers based on **which modules a PR touches**, who has
committed to those modules and who has reviewed them before. No LLM, no
per-repository configuration, and every score can be read off the repository's
history.

Leak-free backtest (only data available *before* each PR was used), 2026-11-25:

| Repository | Merged PRs scored | Top-1 | Top-3 | MRR |
|---|---|---|---|---|
| apache/iotdb | 99 | 23% (16–32%) | 77% (68–84%) | 0.487 |
| apache/tsfile | 51 | 57% (43–69%) | 82% (70–90%) | 0.670 |

A PR counts as a hit when someone the action recommended did review it; the
parentheses hold 95% Wilson intervals. Protocol and caveats: `DESIGN.md` §5 and §7.

## How it scores

For each candidate `u` and the set `M` of modules the PR touches:

```
score(u) = [ Σ_m λc·C(u,m) + λr·R(u,m) + coupling(u, M) + seams(u, M) ] · workload(u)
```

- `C(u,m)` — commits of `u` in module `m`, time-decayed (180-day half-life)
- `R(u,m)` — reviews by `u` of merged PRs that touched `m`, time-decayed; λr = 2.5,
  since reviewing is the closer signal to the task at hand
- `coupling` — the PR spans several modules and `u` has committed to all of them
- `seams` — `u` has history on both sides of a Maven dependency boundary (`m↔n`)
- `workload` — ×0.75 per review request waiting for `u`; six or more: not a candidate

A PR that touches nothing but files outside every module (the root README, say)
is scored on that remainder with weight 0.2. The PR author, bots and accounts
with six or more reviews waiting are left out of the ranking.

Also ships `scripts/gen_codeowners.py`, which writes a suggested CODEOWNERS from
module history.

Modules are discovered from the repository: Maven `<module>` entries (recursive) →
directories with build markers (`go.mod`, `CMakeLists.txt`, `pyproject.toml`, …) →
top-level directories. A file belongs to the module with the longest matching prefix.

## Usage as a GitHub Action

The workflow files have to be on the **default branch**: `pull_request_target` and
`workflow_run` run in the context of the default branch and are not triggered by a
workflow that lives elsewhere (checked on 2026-11-25 for `pull_request_target` — on a
branch that is not the default one, nothing ran). The PR that adds the workflow
therefore gets no run itself; the next ones do.

Which of the two triggers you can use is decided by the owner of the repository:

| | `pull_request_target` | `workflow_run` |
|---|---|---|
| Workflow files | one | two |
| Apache Software Foundation repositories | not allowed | the prescribed form |
| PR from a fork whose workflows wait for an approval | recommended at once | recommended when the approval is given |
| PR from a fork whose workflows never run | recommended | nothing |
| PR against a branch other than the default one | that branch's history | the default branch's history |

The third and fourth row follow from how GitHub holds back the workflows of
first-time contributors. Neither has been observed in a run (see "What has been
run on GitHub"), so the size of the gap was measured on apache/iotdb: of its 120
newest open pull requests on 2026-11-26, 46 came from a fork and were not opened
by a member of the project. For 29 the workflows started at once, for 8 they
started 10 minutes to 14 hours later, and 9 had no workflow run listed for their
head commit at all.

### Remote action

On `pull_request_target`. The shortest setup, and the one that covers PRs against
every branch — release branches included:

```yaml
# .github/workflows/reviewer-recommend.yml, on the default branch
name: reviewer-recommend
on:
  pull_request_target:
    types: [opened, ready_for_review]
permissions:
  contents: read
  pull-requests: write
jobs:
  recommend:
    if: github.event.pull_request.draft == false   # a draft waits until it is ready
    runs-on: ubuntu-latest
    steps:
      - uses: OWNER/pr-reviewer-recommender@FULL_COMMIT_SHA
        with:
          github-token: ${{ secrets.GITHUB_TOKEN }}
```

Pin the action to a full commit SHA. The job runs on `pull_request_target` with a
token that can write, so the code it runs must not be able to change underneath it.

The action checks out the **base commit** of the PR itself (full history, and no
credentials left in the workspace) and reads everything about the PR through the
API. Code from the PR is never checked out or run.

### Vendored action

On `pull_request_target` as well. Everything the workflow runs then lives in your
own repository and is reviewed with it. Copy `action.yml`, `reviewer_recommender/`
and `LICENSE` to `.github/actions/reviewer-recommender/` and replace the `uses:`
step by:

```yaml
    steps:
      - uses: actions/checkout@v4          # a local action needs a checkout first
        with:
          ref: ${{ github.event.pull_request.base.sha }}
          fetch-depth: 0
          persist-credentials: false
      - uses: ./.github/actions/reviewer-recommender
        with:
          github-token: ${{ secrets.GITHUB_TOKEN }}
```

The local action is read from the PR's base commit, so the directory has to exist
on every branch whose PRs you want covered. A release branch cut before the action
was added does not have it — use the remote form for those. This matters more than
it sounds: 4,778 of the 18,075 pull requests of apache/iotdb target a branch other
than the default one. Pin `actions/checkout` to a commit SHA here as well: the
step runs in a job that holds a write token.

### Repositories that do not allow `pull_request_target`

The Apache Software Foundation is one: its [GitHub Actions policy](https://infra.apache.org/github-actions-policy.html)
forbids the trigger for anything that holds a token, prescribes the two workflows
below instead, and disables the trigger from November 2026.

The first workflow is started by every pull request, as it is opened or marked
ready for review, and does nothing. Its definition is taken from the PR, so the PR
that triggers it may have changed the file. It therefore gets nothing to work with
— no permission, no checkout — and its only purpose is to complete.

```yaml
name: reviewer-signal

on:
  pull_request:
    types: [opened, ready_for_review]
    # To run again when the PR gets new commits, add synchronize: the comment is edited in
    # place, and reviewers who were already requested stay requested.

# The definition that runs is taken from the pull request, so the PR that
# triggers it may have changed this file. It therefore gets nothing: no token,
# no checkout, and one echo. Its only purpose is to complete.
permissions: {}

jobs:
  signal:
    runs-on: ubuntu-latest
    steps:
      - run: echo "reviewer-recommend runs when this workflow completes"
```

The second is started when the first one completes. GitHub always runs it from
the default branch, with the token its `permissions` block asks for, even though
the first workflow had none. This is the file that holds the write token, and the
one to read with care:

```yaml
name: reviewer-recommend

on:
  workflow_run:
    workflows: ["reviewer-signal"]
    types: [completed]

# Nothing at the top level: the job below asks for what it needs.
permissions: {}

jobs:
  recommend:
    # Only a run of the signal workflow that a pull request started, and that
    # finished normally, gets a recommendation.
    if: >-
      github.event.workflow_run.event == 'pull_request' &&
      github.event.workflow_run.conclusion == 'success'
    runs-on: ubuntu-latest
    timeout-minutes: 15
    permissions:
      contents: read
      pull-requests: write
    steps:
      # This workflow always runs from the default branch, with a token that can
      # write, and the pull request may come from anybody: nothing from the pull
      # request may be checked out or run here. The event contributes one value,
      # the head commit, which GitHub sets and a pull request cannot forge. It
      # reaches the shell through env: and is checked before it is used; the
      # pull request itself is looked up through the API.
      - name: Find the pull request
        id: pr
        env:
          GH_TOKEN: ${{ github.token }}
          REPO: ${{ github.repository }}
          HEAD_SHA: ${{ github.event.workflow_run.head_sha }}
        run: |
          [[ "$HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::head sha is not a commit SHA"; exit 1; }
          # Also finds a pull request from a fork. An empty result is normal: the
          # author pushed again, so the head of the pull request has moved on.
          # The search index can take a moment to list a pull request that was
          # just opened, so ask three times before concluding that. A query that
          # fails fails this step: it must not read as "no pull request".
          PR=
          for attempt in 1 2 3; do
            [ "$attempt" = 1 ] || sleep 10
            PR=$(gh pr list -R "$REPO" --state open --search "$HEAD_SHA" \
              --json number,headRefOid \
              --jq "[.[] | select(.headRefOid == \"$HEAD_SHA\")][0].number // empty")
            [ -n "$PR" ] && break
          done
          [ -n "$PR" ] || echo "no open pull request with head $HEAD_SHA: nothing to recommend"
          echo "number=$PR" >> "$GITHUB_OUTPUT"

      # Remote action: replace OWNER with the repository owner and pin the full
      # commit SHA, which the project has to review. The action checks out the
      # default branch itself and reads the pull request through the API.
      - if: steps.pr.outputs.number != ''
        uses: OWNER/pr-reviewer-recommender@FULL_COMMIT_SHA
        with:
          github-token: ${{ secrets.GITHUB_TOKEN }}
          pull-request-number: ${{ steps.pr.outputs.number }}
          # top-n: '3'                  # how many reviewers to recommend and request (at least 2)
          # request-reviewers: 'false'  # post the comment only
          # dry-run: 'true'             # print to the log only; write nothing
```

Both files are in this repository, ready to copy: `workflow-example-signal.yml`
and `workflow-example-workflow-run.yml`. What keeps the second one safe:

- Nothing from the PR is checked out or run. The workflow checks out nothing
  itself, and the action checks out the default branch only.
- Of the event it takes one value, the head commit of the run. It reaches the
  shell through `env:` and is checked to be a commit SHA before it is used. No
  other value from the event is read into a script: not a branch name, not a
  title, not a comment.
- The PR is looked up through the API, by that commit. That works for a PR from a
  fork too, for which the event carries no pull request. No PR found is the normal
  case of the author having pushed again in the meantime; nothing happens then.
  GitHub's search can take a moment to list a PR that was just opened, so the
  lookup asks three times, ten seconds apart. A query that fails fails the job
  instead of passing as "not found".
- Drafts are left alone by the action, which reads the flag from the PR. A signal
  workflow has no trustworthy flag to offer.

The tests check these properties on the two files, run the lookup step under
`bash -e` with a stand-in for `gh`, and check that this page shows the files as
they are. The vendored form described above has not been run with `workflow_run`.

### Inputs

| Input | Default | Meaning |
|---|---|---|
| `github-token` | — (required) | Token with `pull-requests: write`; the checkout needs `contents: read` as well. `secrets.GITHUB_TOKEN` is enough on `pull_request_target` and on `workflow_run`. |
| `pull-request-number` | — | Number of the pull request. Taken from the event when left out, as on `pull_request_target`. A `workflow_run` event has no pull request, so that workflow passes the number. |
| `top-n` | `3` | How many reviewers to recommend and request. At least 2. |
| `window-days` | `365` | How far back the history goes. |
| `request-reviewers` | `true` | Also request the recommended reviewers. `false` posts the comment only. |
| `dry-run` | `false` | Print the comment and the requests to the log. Writes nothing. |

### Behaviour

- One comment per PR, edited in place on later runs. A comment left by an earlier
  version of the action is replaced as well.
- Reviewers are requested **before** the comment is written, and the comment reports
  what actually happened. GitHub refuses a request for someone who is not a
  collaborator of the repository (HTTP 422); the comment then says who could not be
  requested.
- A comment that cannot be posted fails the job (exit 1) rather than letting a run
  pass that posted nothing.
- Bots are recognised by their GitHub account type; the account name is only a
  fallback.
- Drafts get nothing. The action reads the flag from the PR itself, so it does not
  depend on the trigger; on `pull_request_target` the example workflow also skips
  them earlier, which saves a job.
- `pull_request` instead of `pull_request_target` works only for PRs from branches
  of the same repository. For PRs from forks `GITHUB_TOKEN` is read-only there, and
  the action stops with a message that says so.
- To run again when the PR gets new commits, add `synchronize` to `types`. Review
  requests are only ever added, never removed.

### What the comment looks like

```markdown
## 🤖 Suggested reviewers

This PR touches `java/common` and `java/tsfile`.

| Reviewer | Score | Why |
|---|---|---|
| @alice | 15.8 | `java/tsfile` 12 commits, 4 reviews · `java/common` 6 commits · **history in every touched module** |
| @bob | 7.4 | `java/tsfile` 16 commits · `java/common` 1 commit · **history in every touched module** |

No review was requested (`request-reviewers: false`).

<details><summary>How the score is computed</summary>

Commits and reviews in the modules this PR touches, each weighted by a 180-day half-life. A PR that touches several modules adds a bonus for people with history in every one of them, and for people with history on both sides of a dependency between a touched module and its neighbours. People with several reviews waiting rank lower.
</details>
```

The line outside the fold reports on the review requests, so it varies: who
was requested (`Reviews requested from @alice and @bob.`), who was already on the
list (`Already requested: @carol.`), who could not be (`Could not request a review
from @dave (…); add @dave in the Reviewers box.`). When the top candidate has
fewer than five commits and reviews in the touched modules, the table is preceded
by a "Low confidence" note.

### What has been run on GitHub

On 2026-11-26, on a fork of apache/tsfile, with this version referenced by its
commit SHA from a workflow on the default branch: `pull_request_target` triggered by
`opened`, by `ready_for_review` (a draft marked ready) and by `edited` (on a closed
PR); the checkout of the PR's base commit where it differs from the default
branch's tip; review requests refused by GitHub (HTTP 422, the fork has no
collaborators) and reported as such in the comment; a comment left by the earlier,
Chinese version replaced in place; the comment-only mode; and the dry-run mode,
which wrote nothing.

Not run on GitHub so far: a review request that succeeds — the fork has no
collaborators; a PR from another repository on `pull_request` — the read-only token
case; and, in English, the creating of a new comment. The last one was left out on
purpose: on that fork a new comment would have pinged the people it names, so the
runs above wrote through the edit path and the dry run. A day earlier, on
2026-11-25, the same code as it stood then also ran in the vendored form on
`pull_request` (a same-repository PR) and created a new comment. All three open
cases are covered by tests that drive the real `gh` CLI against a fake API.

Needs a GitHub-hosted runner (for the preinstalled `gh`), Python 3.10+ and no
third-party Python package.

## Local usage

```bash
# recommend for a file list against a local clone (commit signals only)
python3 -m reviewer_recommender.cli --repo /path/to/clone \
    --files "java/tsfile/src/main/java/org/apache/tsfile/X.java,java/common/Y.java"

# leak-free backtest against merged PRs (needs gh auth; the clone must be up to date)
python3 scripts/backtest.py --owner apache --name iotdb --repo /path/to/iotdb \
    --before 2026-11-25T00:00:00Z --scan-prs 200 --max-prs 100

# tests
python3 -m pytest
```

## Layout

- `action.yml`, `reviewer_recommender/action_main.py` — the action: what a workflow calls
- `reviewer_recommender/action.py` — the action's steps: PR data, review requests, comment
- `reviewer_recommender/modules.py` — module discovery and file → module mapping
- `reviewer_recommender/deps.py` — Maven dependency graph between modules
- `reviewer_recommender/history.py` — git-log authorship signals (time-decayed)
- `reviewer_recommender/reviewlog.py` — GitHub review history, pending reviews, identity
- `reviewer_recommender/score.py` — scoring and filtering
- `reviewer_recommender/config.py`, `reviewer_recommender/cli.py` — defaults and the local CLI
- `scripts/backtest.py`, `scripts/tune.py`, `scripts/gen_codeowners.py` — evaluation and tooling
- `tests/` — unit tests, and tests that run the real `gh` against a fake GitHub
- `workflow-example.yml` — the workflow file for `pull_request_target`, ready to copy
- `workflow-example-signal.yml`, `workflow-example-workflow-run.yml` — the same for `workflow_run`

See `DESIGN.md` for the design rationale, the backtest and its limits.
