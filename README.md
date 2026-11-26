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

Two triggers can start a workflow that holds a write token: `pull_request_target`
and `workflow_run`. Both run in the context of the **default branch**, and for
neither does a file on another branch count: checked on 2026-11-25 and 2026-11-26,
nothing ran while the file was only on a branch that was not the default one. The
PR that adds the file to the default branch therefore gets no run itself; the
next ones do. (Under `workflow_run`, described below, the PR that adds the two
files does get one run of the signal workflow, which ends without a
recommendation.)

Whether `pull_request_target` is yours to use is not only for you to decide:

| | `pull_request_target` | `workflow_run` |
|---|---|---|
| Workflow files | one, on the default branch | two: the one with the token on the default branch, the other on every branch that receives PRs |
| Public repositories | blocked by GitHub from 2026-12-02, unless an Actions event policy allows the trigger | not affected |
| Private and internal repositories | allowed | allowed |
| Apache Software Foundation repositories | not allowed | the prescribed form |
| PR from a fork whose workflows wait for an approval | recommended at once | recommended when the approval is given |
| PR from a fork whose workflows never run | recommended | nothing |
| PR with a merge conflict | recommended | nothing until the conflict is resolved |
| PR against a branch other than the default one | that branch's history | the default branch's history and layout; the comment says so |

The block in the second row is GitHub's own
([announcement](https://github.blog/changelog/2026-11-02-pull_request_target-blocked-by-default-december-2/)):
it applies to public repositories on GitHub Free, GitHub Team and GitHub
Enterprise Cloud, and not to GitHub Enterprise Server.

The two rows on forks have not been observed in a run of this action (see "What
has been run on GitHub"); what there is, is a count on apache/iotdb on
2026-11-26. Of its 161 open pull requests from forks, opened by people who are
not members of the project, 101 had no workflow run on their head commit: 60
have a merge conflict, which keeps GitHub from running any `pull_request`
workflow; 40 are mergeable, 32 of them opened before 2026, and why those 40
have no run was not looked into; one has no merge state yet. (Of the 326 open
pull requests that day, 187 were in conflict, 138 were mergeable and one had
no merge state yet.) Of the 46 such
pull requests from forks among the 120 newest, 29 had their runs start at once
and 8 had them start ten minutes to fourteen hours later. That is what a run
that waits for an approval looks like, but these runs do not say why they
waited, so approval is the likely cause and not a known one.

### Remote action

On `pull_request_target`, for a repository that may use it. The shortest setup,
and the one that covers PRs against every branch — release branches included:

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
    concurrency:
      group: reviewer-recommend-${{ github.event.pull_request.number }}   # runs of one PR take turns
      cancel-in-progress: false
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

The `concurrency` block makes the runs of one PR take turns. Without it, two that
overlap — a PR opened as a draft and marked ready for review right away — can
both find no comment of theirs yet and each post one.

### Vendored action

On `pull_request_target` as well. Everything the workflow runs then lives in your
own repository and is reviewed with it. Copy `action.yml`, `reviewer_recommender/`
and `LICENSE` to `.github/actions/reviewer-recommender/` and replace the `uses:`
step by:

```yaml
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262  # v4; a local action needs a checkout first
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
than the default one. `actions/checkout` is pinned to a commit SHA as well, the
one `action.yml` uses: the step runs in a job that holds a write token. The
`concurrency` block of the remote form belongs in this job as well.

### Repositories that do not allow `pull_request_target`

The Apache Software Foundation is one: its [GitHub Actions policy](https://infra.apache.org/github-actions-policy.html)
forbids the trigger for anything that holds a token, disables it for its
repositories from November 2026, and prescribes the two workflows below instead.
After 2026-12-02 every public repository without an allowing Actions event
policy is another.

An ASF repository has two more rules, set by the organisation:

- **Actions from outside are blocked.** ASF repositories may use those of
  `apache/*`, `github/*` and `actions/*`; any other — this one included — has to
  pass a security review by Infra and be put on the allowlist that
  [`apache/infrastructure-actions`](https://github.com/apache/infrastructure-actions)
  manages before a workflow may call it. Until it is on that list, there is the
  vendored form of the second workflow, shown below: `actions/checkout` and a
  copy of this action in the repository.
- **Runs for people who are not committers wait for an approval.** By default an
  ASF repository is set to "always require approval for external contributors",
  so the signal run of a PR from such a person starts when a committer approves
  it, and the recommendation starts with it.

Two files, in two places. The second has to be on the default branch only. The
first has to be on **every branch that receives PRs**: GitHub takes the definition
of a `pull_request` workflow from the merge reference of the PR, base branch plus
PR, so a PR against a release branch that does not have the file starts no signal
— it brings the file along only if the PR itself adds it — and gets no
recommendation. The PR that adds the two files gets a run of the signal workflow
and no recommendation: the listener is not on the default branch until that PR
is merged.

The first workflow is started by every pull request that GitHub can merge, as it
is opened, marked ready for review or given a new commit — one with a merge
conflict starts no `pull_request` workflow at all — and does nothing. Its
definition is taken from the PR, so the PR that triggers it may have changed the
file. It therefore gets nothing to work with — no permission, no checkout — and
its only purpose is to complete. A PR that changes the file can only do without
a recommendation: the listener takes from the run the fact that it happened, and
the head commit.

```yaml
name: reviewer-signal

on:
  pull_request:
    types: [opened, ready_for_review, synchronize]
    # synchronize belongs here: the pull request is found again by its head
    # commit, so a new head needs a new run. Without it, a push that lands
    # before the first run looks the pull request up leaves it without a
    # recommendation.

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
the default branch, with the token each job's `permissions` block asks for, even
though the first workflow had none. This is the file that holds the write token,
and the one to read with care:

```yaml
name: reviewer-recommend

on:
  workflow_run:
    workflows: ["reviewer-signal"]
    types: [completed]

# Nothing at the top level: each job below asks for what it needs.
permissions: {}

jobs:
  # Finds the pull request and hands its number on. It comes before the job
  # that can write, so that the runs of one pull request can take turns.
  find:
    # Only a run of the signal workflow that a pull request started, and that
    # finished normally, gets a recommendation.
    if: >-
      github.event.workflow_run.event == 'pull_request' &&
      github.event.workflow_run.conclusion == 'success'
    runs-on: ubuntu-latest
    timeout-minutes: 5
    permissions:
      pull-requests: read
    outputs:
      number: ${{ steps.pr.outputs.number }}
    steps:
      # This workflow always runs from the default branch, and the pull request
      # may come from anybody: nothing from the pull request may be checked out
      # or run here. The event contributes one value, the head commit, which
      # GitHub sets and a pull request cannot forge. It reaches the shell
      # through env: and is checked before it is used; the pull request itself
      # is looked up through the API.
      - name: Find the pull request
        id: pr
        env:
          GH_TOKEN: ${{ github.token }}
          REPO: ${{ github.repository }}
          HEAD_SHA: ${{ github.event.workflow_run.head_sha }}
        run: |
          [[ "$HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::head sha is not a commit SHA"; exit 1; }
          # Also finds a pull request from a fork. What comes back names the
          # case: "number:<n>" when exactly one open pull request has this head
          # commit; "several:<n,n>" when more than one does; "none:<count>",
          # with the number of pull requests the search listed, when none does.
          # A failed query fails this step: it must not read as "no pull
          # request". The search ranks by how well a pull request matches and
          # lists 30 by default; 1000 leaves room for the one with this head
          # commit not to be among the first.
          filter='[.[] | select(.headRefOid == "'"$HEAD_SHA"'")] as $hit
            | if ($hit | length) == 1 then "number:\($hit[0].number)"
              elif ($hit | length) > 1 then "several:\($hit | map(.number) | sort | join(","))"
              else "none:\(length)" end'
          found=none:0
          for attempt in 1 2 3; do
            [ "$attempt" = 1 ] || sleep 10
            found=$(gh pr list -R "$REPO" --state open --search "$HEAD_SHA" \
              --json number,headRefOid --limit 1000 --jq "$filter")
            case "$found" in none:*) ;; *) break ;; esac
          done
          PR=
          case "$found" in
            number:*) PR=${found#number:} ;;
            several:*) echo "no single open pull request with head $HEAD_SHA: ${found#several:} share it, and nothing tells which one started this run: nothing to recommend" ;;
            # Normal when the author pushed again: the head of the pull
            # request has moved on, and the push starts a run of its own. The
            # search index can also take a moment to list a pull request that
            # was just opened, which is why it was asked three times.
            none:*) echo "no open pull request with head $HEAD_SHA among the ${found#none:} the search listed: nothing to recommend" ;;
            *) echo "::error::unexpected answer from gh: $found"; exit 1 ;;
          esac
          echo "number=$PR" >> "$GITHUB_OUTPUT"

  recommend:
    needs: find
    if: needs.find.outputs.number != ''
    runs-on: ubuntu-latest
    timeout-minutes: 15
    # Two runs of one pull request, such as a draft marked ready for review as
    # soon as it is opened, take turns: each sees the comment the other left.
    # GitHub lets one run of the group run and one wait; a run that arrives
    # while one is waiting takes its place.
    concurrency:
      group: reviewer-recommend-${{ needs.find.outputs.number }}
      cancel-in-progress: false
    permissions:
      contents: read
      pull-requests: write
    steps:
      # Remote action: replace OWNER with the repository owner and pin the full
      # commit SHA, which the project has to review. The action checks out the
      # default branch itself and reads the pull request through the API.
      - uses: OWNER/pr-reviewer-recommender@FULL_COMMIT_SHA
        with:
          github-token: ${{ secrets.GITHUB_TOKEN }}
          pull-request-number: ${{ needs.find.outputs.number }}
          # top-n: '3'                  # how many reviewers to recommend and request (at least 2)
          # request-reviewers: 'false'  # post the comment only
          # dry-run: 'true'             # print to the log only; write nothing

      # Vendored form, for repositories that allow no action from outside
      # (Apache Software Foundation repositories allow apache/*, github/* and
      # actions/* only, and any other action has to be approved by Infra first):
      # keep a copy of this repository under .github/actions/reviewer-recommender
      # on the default branch and use these two steps instead of the one above.
      # This workflow runs from the default branch, so no `ref:` is needed: the
      # checkout takes the commit of this run, not the tip the branch has when
      # the job starts. The job holds a write token, so actions/checkout is
      # pinned to a commit SHA here as well, the one action.yml uses.
      # - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262  # v4
      #   with:
      #     fetch-depth: 0
      #     persist-credentials: false
      # - uses: ./.github/actions/reviewer-recommender
      #   with:
      #     github-token: ${{ secrets.GITHUB_TOKEN }}
      #     pull-request-number: ${{ needs.find.outputs.number }}
```

**Vendored form of the second workflow**, for a repository that allows no action
from outside. The job with the write token then checks out the default branch
and runs a copy of this action that lives in the repository, reviewed with it.
Copy `action.yml`, `reviewer_recommender/` and `LICENSE` to
`.github/actions/reviewer-recommender/` on the default branch — nowhere else, as
the workflow runs from there — and replace the `uses:` step of the `recommend`
job by the two steps the file shows commented out:

```yaml
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262  # v4; a local action needs a checkout first
        with:
          fetch-depth: 0
          persist-credentials: false
      - uses: ./.github/actions/reviewer-recommender
        with:
          github-token: ${{ secrets.GITHUB_TOKEN }}
          pull-request-number: ${{ needs.find.outputs.number }}
```

No `ref:` here, unlike the vendored form under `pull_request_target`: the
workflow runs from the default branch, and a checkout without `ref:` takes the
commit of the run.

Both files are in this repository, ready to copy: `workflow-example-signal.yml`
and `workflow-example-workflow-run.yml`. What keeps the second one safe:

- Nothing from the PR is checked out or run. The workflow checks out nothing
  itself; the job that holds the write token runs one step, the action, and the
  action checks out the default branch only. In the vendored form that job runs
  `actions/checkout` on the default branch and the action from there.
- Of the event it reads three fields. Two are compared where it is decided
  whether to run at all: the run was started by a pull request, and it finished
  normally. The third is the head commit of the run, which GitHub sets and a PR
  cannot forge. It reaches the shell through `env:` and is checked to be a commit
  SHA before it is used. No other value from the event is read into a script: not
  a branch name, not a title, not a comment.
- The PR is looked up through the API, by that commit, in a job that can read PRs
  and cannot write. The event is not enough to go by: it has no `pull_request`
  field, and for a PR from a fork — the case the lookup is for — its list of
  them, `workflow_run.pull_requests`, is empty as well. So the lookup works the
  same for both kinds. A PR is taken only when it is the only open one with that
  head commit. Two can share it — a branch sent to two base branches — and
  nothing tells which of them started the run, so neither is written to.
- What the lookup hands on comes in one of three shapes, each spelled out:
  `number:<n>`, `several:<n,n>` or `none:<count>`, the count being how many open
  PRs the search listed. Anything else fails the job, so does a query that fails.
  Neither may pass as "not found", which would skip the recommendation and leave
  a green run.
- No PR found is the normal case of the author having pushed again in the
  meantime; nothing happens then, and the push starts a run of its own. GitHub's
  search can take a moment to list a PR that was just opened, so the lookup asks
  three times, ten seconds apart.
- The first job passes one thing on, the number it found, and the job with the
  write token starts only when there is one.
- Runs of one PR take turns (`concurrency`, keyed by that number), so that two
  that follow each other closely — a draft marked ready for review as soon as it
  is opened — do not both find no comment of theirs yet and each post one. Should
  two still overlap, the next run leaves one comment: it edits the newest and
  deletes the earlier ones by the same account.
- Drafts are left alone by the action, which reads the flag from the PR. A signal
  workflow has no trustworthy flag to offer. So is a PR that is no longer open
  when the action gets to it, which reads that from the PR as well.

What this form does not cover:

- A PR with a merge conflict. GitHub starts no `pull_request` workflow for it
  (seen on the fork on 2026-11-26: no signal for either of two PRs that GitHub
  reports as conflicting), so there is no signal. The recommendation comes when
  the author has resolved the conflict and pushed, which starts one. How much
  that leaves out is a property of the project: on 2026-11-26, 187 of the 326
  open pull requests of apache/iotdb were in conflict, 27 of the 104 opened in
  the previous 90 days. The `pull_request_target` form is not held back by it.
- A PR against a branch that does not have the signal file. Until the file is
  there, a push starts no signal either.
- A PR against a branch that is laid out differently from the default branch.
  The action reads the default branch — under the Apache policy the only branch
  such a workflow may check out — so it finds the modules of that branch, and a
  file that lives elsewhere on the other branch falls outside every module. The
  comment then says which branch was read. The `rel/0.12` to `rel/1.1` branches
  of apache/iotdb are laid out like that (`server/` where master has
  `iotdb-core/`): on 2026-11-26 the files of 8 of the 9 pull requests open
  against them lay entirely outside the modules of master, so the recommendation
  is "low confidence" from the start. `dev/1.3` and `rel/1.2` are laid out as
  master is.
- Two PRs with the same head commit, a branch sent to two base branches: neither
  is written to, as nothing tells which of them started the run.
- A PR whose signal run waits for an approval, as runs of PRs from forks can and,
  in an ASF repository, by default do for anyone who is not a committer: the
  recommendation waits with it.
- A PR that GitHub's search lists only after the third look, twenty seconds after
  the first: the run ends with a note and no recommendation, and the next push
  brings one. In the runs described below the PR was there at the first look.
- Anyone can open a second PR with the same head commit, and so keep both from
  being recommended until one of them is closed or pushed to. The lookup works
  with what is open when it looks.

The tests compare the two files with what they should be, line by line, so that
nothing can be added to them: no permission, no expression read from the event,
no step. They run the lookup step under `bash -e` with a stand-in for `gh` that
notes down how it was called and, where jq is installed, answers with pull
requests for the step's own jq filter to pick from: one with that head, several,
none, a failed query, and an answer of no known shape. They also check that this
page shows the files as they are, the vendored form of each as its example shows
it, and that every `uses:` in them, the commented-out vendored form included,
names a commit — the checkout of that form the one `action.yml` uses.

### Inputs

| Input | Default | Meaning |
|---|---|---|
| `github-token` | — (required) | Token with `pull-requests: write`; the checkout needs `contents: read` as well. `secrets.GITHUB_TOKEN` is enough on `pull_request_target` and on `workflow_run`. |
| `pull-request-number` | — | Number of the pull request. Taken from the event when left out, as on `pull_request_target`. A `workflow_run` event has no `pull_request` field, so that workflow passes the number. It has to be the number on its own: 1 to 12 digits and no leading zero. Anything but an empty string takes the place of the event's number, and the action stops before it asks the API when that is not a number. |
| `top-n` | `3` | How many reviewers to recommend and request. At least 2. |
| `window-days` | `365` | How far back the history goes. |
| `request-reviewers` | `true` | Also request the recommended reviewers. `false` posts the comment only. |
| `dry-run` | `false` | Print the comment and the requests to the log. Writes nothing. |

### Behaviour

- One comment per PR, edited in place on later runs. A comment left by an earlier
  version of the action is replaced as well. Should two runs have overlapped and
  each left one, the next run edits the newest and deletes the earlier ones
  written by the same account. A comment under the recommender's heading that
  another account wrote is left alone, and the action posts its own. Editing is
  what tells the action whose comment it is: the account behind the token is
  asked for first (`/user`, which `GITHUB_TOKEN` may refuse), and a comment it
  cannot edit is not deleted.
- A request to post a comment whose answer is lost is not simply sent again, as
  that would leave two: the action looks for the comment first and sends the
  request again only when it did not land.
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
- A PR that is not open any more when the action gets to it gets nothing either.
  The action reads the PR as it is then, not as it was when the run started; under
  `workflow_run` a run can wait a long time for its turn.
- Under `workflow_run` the action reads the default branch, whatever branch the PR
  targets. When the two differ, the comment says so above the table: "Based on
  `main`, not on `release/2.0`, the branch this PR targets: the modules and the
  commit history are those of `main`. The review records are those of the whole
  repository."
- A `pull-request-number` that is not one (`0`, `#12`, a number with a leading
  zero, digits of another script) stops the action with a message that quotes it,
  before the API is asked.
- `pull_request` instead of `pull_request_target` works only for PRs from branches
  of the same repository. For PRs from forks `GITHUB_TOKEN` is read-only there, and
  the action stops with a message that says so.
- To run again when the PR gets new commits, add `synchronize` to `types` of the
  `pull_request_target` workflow. The signal workflow has it from the start:
  there the PR is found again by its head commit, so a run for a head that has
  been pushed over finds nothing, and only a run for the new head recommends.
  Review requests are only ever added, never removed, and a re-run does not add
  new names in place of the old ones: the reviews this PR is already waiting on
  do not count towards the workload of the people requested on it.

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

All of it on a fork of apache/tsfile, with the workflow files on the fork's
default branch.

**The action, on `pull_request_target`** (2026-11-26, the action at commit
`896a82b`, referenced by its SHA): triggered by `opened`, by `ready_for_review` (a
draft marked ready) and by `edited` (on a closed PR); the checkout of the PR's
base commit where it differs from the default branch's tip; review requests
refused by GitHub (HTTP 422, the fork has no collaborators) and reported as such
in the comment; a comment left by the earlier, Chinese version replaced in
place; the comment-only mode; and the dry-run mode, which wrote nothing. A
`pull_request_target` file on the default branch also ran for PRs against other
branches, conflicting ones included, and skipped the drafts among them. A day
earlier, on 2026-11-25, the same code as it stood then also ran in the vendored
form on `pull_request` (a same-repository PR) and created a new comment.

**The two workflows, on `workflow_run`** (2026-11-26, the files as shown above
with the action step replaced by a log line and a pause, so that the chain could
be watched; the action itself has not run on this trigger yet):

- With the listener not on the default branch, the signal ran and nothing
  followed within seven minutes.
- With both files on the default branch, a draft PR went through signal, lookup
  and the second job, on `opened` and on a push (`synchronize`). In both the
  lookup found the PR at its first of the three looks; the job took four seconds.
- Also for a PR against another branch, one that has the signal file and not the
  listener: the listener on the default branch ran and found the PR. A PR
  against a branch that has neither file started nothing.
- A PR with a merge conflict started no signal, and on the same PR the
  `pull_request_target` example ran once it was marked ready.
- A run for a head that had been pushed over looked three times, over twenty
  seconds, found no PR and ended without the second job.
- Of two runs of one PR that followed at once, the first, not yet started, was
  cancelled when the second arrived, and the second ran: one `recommend` job for
  the PR, not two.
- The event carried the head commit of the run. It has no `pull_request`
  field; the PR was listed in `workflow_run.pull_requests`, as it came from a
  branch of the same repository. The lookup does not read that list.

Not run on GitHub so far: the action on `workflow_run` — the chain up to it has,
as above; and a PR from another repository, the case this form is for. GitHub
does not let a PR be opened from a branch of a repository to its own fork, so it
could not be made on the fork. What was checked, read-only, is that the lookup's
query finds such PRs: by head commit, 20 of 20 PRs from forks of apache/iotdb.
Three things have not run on any trigger: a review request that succeeds, as the
fork has no collaborators; a PR from another repository on `pull_request`, the
read-only token case; and, in English, the creating of a new comment. The last
one was left out on purpose: on that fork a new comment would have pinged the
people it names, so the runs above wrote through the edit path and the dry run.
All three are covered by tests that drive the real `gh` CLI against a fake API.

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
