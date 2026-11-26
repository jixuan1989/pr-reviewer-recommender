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
  manages before a workflow may call it. The list names commits: each new
  version of this action is on it only after it has been reviewed. Until a
  commit is on that list, there is the vendored form of the second workflow,
  shown below: `actions/checkout` and a copy of this action in the repository.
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
a recommendation: the listener takes from the run the fact that it happened and
two IDs — the run's number and its head commit — and reads everything else
through the API.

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
    # Both read-only: to look the run and the pull requests up.
    permissions:
      actions: read
      pull-requests: read
    outputs:
      number: ${{ steps.pr.outputs.number }}
    steps:
      # This workflow always runs from the default branch, and the pull request
      # may come from anybody: nothing from the pull request may be checked out
      # or run here. The event contributes two values, the number of the run
      # and its head commit. GitHub sets both, and they are IDs, which is all an
      # event should hand a script. They reach the shell through env: and are
      # checked before they are used. Everything else — the branch the run was
      # on, the repository of its head, when it was created, and the pull
      # requests themselves — is read through the API.
      - name: Find the pull request
        id: pr
        env:
          GH_TOKEN: ${{ github.token }}
          REPO: ${{ github.repository }}
          RUN_ID: ${{ github.event.workflow_run.id }}
          HEAD_SHA: ${{ github.event.workflow_run.head_sha }}
        run: |
          [[ "$HEAD_SHA" =~ ^[0-9a-f]{40}$ ]] || { echo "::error::head sha is not a commit SHA"; exit 1; }
          [[ "$RUN_ID" =~ ^[1-9][0-9]*$ ]] || { echo "::error::the run id is not a number"; exit 1; }
          # What the run was: the branch it ran on, the repository its head is
          # in, and when it was created. Checked against the event's head commit.
          run=$(gh api "repos/$REPO/actions/runs/$RUN_ID" \
            --jq '[.head_sha, .head_branch, (.head_repository.full_name // ""), .created_at] | map(tostring) | @tsv') \
            || { echo "::error::could not read what run $RUN_ID was"; exit 1; }
          IFS=$'\t' read -r run_sha branch head_repo created <<< "$run" || true
          if [[ "$run_sha" != "$HEAD_SHA" || -z "$branch" || -z "$head_repo" ]] \
            || [[ ! "$created" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
            echo "::error::run $RUN_ID does not say what it ran on; the API answered: $run"
            exit 1
          fi
          stamp() { local d=${1//[^0-9]/}; echo "${d:0:14}"; }
          lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
          # Says which pull request started the run, from what the search listed.
          # A candidate has the head commit of the run on the branch the run was
          # on, in the repository the run's head is in — the same commit on
          # another branch, or in another repository, is another pull request's.
          # Of the candidates, the open ones and the ones closed since the run
          # was created may have started it; one closed before it was created
          # was not open to. One open and none closed since: that is the one.
          # More than one: nothing tells which. None open but one closed since:
          # that one, closed or merged in the meantime.
          classify() {
            local number state oid ref owner name closed listed=0
            local open=() since=() all=()
            while IFS=$'\t' read -r number state oid ref owner name closed; do
              [ -n "$number" ] || continue
              if [[ ! "$number" =~ ^[1-9][0-9]*$ || ! "$state" =~ ^(OPEN|CLOSED|MERGED)$ ]] \
                || [[ ! "$oid" =~ ^[0-9a-f]{40}$ ]] \
                || [[ "$state" != OPEN && ! "$closed" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$ ]]; then
                echo "::error::a line of the search's answer is not as expected: $number $state $oid $closed"
                return 1
              fi
              listed=$((listed + 1))
              [ "$oid" = "$HEAD_SHA" ] && [ "$ref" = "$branch" ] \
                && [ "$(lower "$owner")/$(lower "$name")" = "$(lower "$head_repo")" ] || continue
              if [ "$state" = OPEN ]; then
                open+=("$number")
              elif [[ "$(stamp "$closed")" > "$(stamp "$created")" || "$(stamp "$closed")" == "$(stamp "$created")" ]]; then
                since+=("$number")
              fi
            done <<< "$rows"
            if [ "${#open[@]}" = 1 ] && [ "${#since[@]}" = 0 ]; then
              found="number:${open[0]}"
            elif [ "$((${#open[@]} + ${#since[@]}))" -gt 1 ]; then
              all=("${open[@]}" "${since[@]}")
              found="several:$(printf '%s\n' "${all[@]}" | sort -n | paste -sd, -)"
            elif [ "${#since[@]}" = 1 ]; then
              found="closed:${since[0]}"
            else
              found="none:$listed"
            fi
          }
          # Also finds a pull request from a fork. The search ranks by how well
          # a pull request matches and lists 30 by default; 1000 leaves room for
          # the one with this head commit not to be among the first. A failed
          # query fails this step: it must not read as "no pull request".
          found=none:0
          for attempt in 1 2 3; do
            [ "$attempt" = 1 ] || sleep 10
            rows=$(gh pr list -R "$REPO" --state all --search "$HEAD_SHA" --limit 1000 \
              --json number,state,headRefOid,headRefName,headRepositoryOwner,headRepository,closedAt \
              --jq '.[] | [.number, .state, .headRefOid, .headRefName, (.headRepositoryOwner.login // ""), (.headRepository.name // ""), (.closedAt // "")] | map(tostring) | @tsv') \
              || { echo "::error::the search for the pull request failed"; exit 1; }
            classify
            case "$found" in none:*) ;; *) break ;; esac
          done
          PR=
          case "$found" in
            number:*) PR=${found#number:} ;;
            several:*) list=${found#several:}; echo "several pull requests have the head commit of the run on the branch the run was on: #${list//,/, #}. Open, or closed since the run was created: nothing tells which one started it, nothing to recommend" ;;
            closed:*) echo "the pull request with the head commit of the run on the branch the run was on (#${found#closed:}) was closed after the run was created: nothing to recommend" ;;
            # Normal when the author pushed again: the head of the pull request
            # has moved on, and the push starts a run of its own. The search
            # index can also take a moment to list a pull request that was just
            # opened, which is why it was asked three times.
            none:*) echo "no open pull request has the head commit of the run on the branch the run was on, among the ${found#none:} the search listed: nothing to recommend" ;;
            *) echo "::error::unexpected answer: $found"; exit 1 ;;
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
commit of the run. The action does the same: `action.yml` gives `ref:` for
`pull_request_target` only, the PR's base commit. Told the commit of the run
explicitly, `actions/checkout` compares it with the head commit of the PR from
a fork and refuses the checkout when the two are the same. They are for a PR
opened from a fork's copy of the default branch, up to date with it, to a
branch behind it. Left out, the checkout takes that commit on its own.

Both files are in this repository, ready to copy: `workflow-example-signal.yml`
and `workflow-example-workflow-run.yml`. What keeps the second one safe:

- Nothing from the PR is checked out or run. The workflow checks out nothing
  itself; the job that holds the write token runs one step, the action, and the
  action checks out the default branch only. In the vendored form that job runs
  `actions/checkout` on the default branch and the action from there.
- Of the event it reads four fields. Two are compared where it is decided
  whether to run at all: the run was started by a pull request, and it finished
  normally. The other two are IDs — the number of the run and its head commit,
  which GitHub sets and a PR cannot forge. They reach the shell through `env:`
  and are checked before they are used: a number, and 40 hexadecimal digits.
  No other value from the event is read into a script: not a branch name, not a
  title, not a comment.
- Before any PR is looked for, the run is asked what it was: the branch it ran
  on, the repository its head is in, and when it was created, read through the
  API by its number. Its head commit has to be the event's. A run that cannot
  be read, or whose answer is not as expected, fails the job.
- The PR is looked up through the API, in a job that can read and cannot write.
  The event is not enough to go by: it has no `pull_request` field, and for a
  PR from a fork — the case the lookup is for — its list of them,
  `workflow_run.pull_requests`, is empty as well. So the lookup works the same
  for PRs from forks and for the others: a search for the head commit, among
  open and closed PRs alike, as a PR may have been closed while the run waited.
- A PR counts as having started the run when it has the head commit of the run
  on the branch the run was on, in the repository the run's head is in — the
  same commit on another branch, or in another repository, is another PR's —
  and when it was open at the time: open now, or closed after the run was
  created. One such PR, and no other open or closed since: that is the one.
  None open but one closed since the run was created: that one, closed or
  merged in the meantime, and nothing is written. More than one — a branch sent
  to two base branches — and nothing tells which of them started the run, so
  neither is written to.
- What the lookup hands on is a number, or nothing. What it found comes in one
  of four shapes, each spelled out: `number:<n>`, `several:<n,n>`,
  `closed:<n>` or `none:<count>`, the count being how many PRs the search
  listed. Anything else fails the job, so does a query that fails and a line of
  an answer that is not as expected: a failure must not read as "no PR", which
  would skip the recommendation and leave a green run.
- No PR found is the normal case of the author having pushed again in the
  meantime; nothing happens then, and the push starts a run of its own. GitHub's
  search can take a moment to list a PR that was just opened, so the lookup asks
  three times, ten seconds apart.
- The first job passes one thing on, the number it found, and the job with the
  write token starts only when there is one.
- Runs of one PR take turns (`concurrency`, keyed by that number), so that two
  that follow each other closely — a draft marked ready for review as soon as it
  is opened — do not both find no comment of theirs yet and each post one. Should
  two still overlap, the next run leaves one comment of this action: it edits
  the newest and deletes the earlier ones.
- Drafts are left alone by the action, which reads the flag from the PR. A signal
  workflow has no trustworthy flag to offer. So is a PR that is closed by the
  time the action gets to it: the lookup already passes nothing on for one
  closed after the run was created, and the action reads the PR again right
  before it writes.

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
- Two PRs with the same head commit on the same branch — a branch sent to two
  base branches — when both are open, or one of them was closed after the run
  was created: neither is written to, as nothing tells which of them started the
  run. One closed before the run was created did not start it and is not
  counted.
- A PR whose signal run waits for an approval, as runs of PRs from forks can and,
  in an ASF repository, by default do for anyone who is not a committer: the
  recommendation waits with it.
- A PR that GitHub's search lists only after the third look, twenty seconds after
  the first: the run ends with a note and no recommendation, and the next push
  brings one. In the runs described below the PR was there at the first look.
- The author of a PR can open a second one from the same branch, to another base
  branch, and so keep both from being recommended for as long as both have that
  head. It costs a recommendation and nothing else. The lookup knows when the
  run was created and when a PR was closed, not when it was opened: a PR opened
  on that commit after the run started, and closed since, counts as well, as
  does one closed in the same second in which the run was created.

The tests compare the two files with what they should be, line by line, so that
nothing can be added to them: no permission, no expression read from the event,
no step. They run the lookup step under `bash -e` with a stand-in for `gh` that
notes down how it was called and, where jq is installed, answers for the step's
own jq filters to pick from: a run that says what it was, and runs that do not;
one PR with that head, two, one closed since the run was created, none, a failed
query, a line of the answer that is not as expected, and an answer of no known
shape. They also check that this page shows the files as they are, the vendored
form of each as its example shows it, and that every `uses:` in them, the
commented-out vendored form included, names a commit — the checkout of that form
the one `action.yml` uses.

### Inputs

| Input | Default | Meaning |
|---|---|---|
| `github-token` | — (required) | Token with `pull-requests: write`; the checkout needs `contents: read` as well. `secrets.GITHUB_TOKEN` is enough on `pull_request_target` and on `workflow_run`. |
| `pull-request-number` | — | Number of the pull request. Taken from the event when left out, as on `pull_request_target`. A `workflow_run` event has no `pull_request` field, so that workflow passes the number. It has to be the number on its own: 1 to 12 digits and no leading zero. Anything but an empty string takes the place of the event's number, and the action stops before it asks the API when that is not a number. |
| `top-n` | `3` | How many reviewers to recommend and request. At least 2. It also bounds what the action asks on a PR in all, over all of its runs. |
| `window-days` | `365` | How far back the history goes. |
| `request-reviewers` | `true` | Also request the recommended reviewers. `false` posts the comment only. |
| `dry-run` | `false` | Print the comment and the requests to the log. Writes nothing. |

### Behaviour

- One comment per PR, edited in place on later runs. Should two runs have
  overlapped and each left one, the next run edits the newest and deletes the
  earlier ones of this action. Which comments are this action's is not guessed:
  with `GITHUB_TOKEN` every workflow of a repository writes as one account, and
  that account may edit and delete the comments of every account. A comment is
  taken for this action's only when GitHub says that the account behind the
  token wrote it, it starts with the recommender's heading, and it ends with the
  line this action puts there ("What the comment looks like"). Nothing else is
  ever edited or deleted: not a comment under the same heading by another
  account, not one the same account wrote for another workflow, and not one
  left by an earlier version of this action, which has no such line. The
  recommendation then goes up as a new comment, and the log says which one was
  left alone.
- A request that may have been carried out is not simply sent again. To post a
  comment and get no answer, or to be told "later": the action looks through
  the comments for the one of this run — after the last try as well — and sends
  the request again only when it did not land. An edit that got no answer is
  sent again, which changes nothing; an edit that got no answer three times
  fails the job instead of posting a second comment, and the next run edits the
  first one. Can the comments not be read at such a moment, the job fails:
  better a red run than two comments.
- Reviewers are requested **before** the comment is written, and the comment reports
  what actually happened. GitHub refuses a request for someone who is not a
  collaborator of the repository (HTTP 422); the comment then says who could not be
  requested.
- Each reviewer is asked once per PR by this action, and at most `top-n`
  reviewers in all. Passed over, and named in the comment: who is on the PR's
  list of reviewers already, whoever put them there; who has submitted a review
  on it — GitHub takes a reviewer off that list as soon as they submit, so going
  by the list alone would have them asked again on the next push; and whom this
  action asked on an earlier run, which it knows from the last line of its
  comment. That line is the only record: delete the comment, and they may be
  asked once more.
- A comment that cannot be posted fails the job (exit 1) rather than letting a run
  pass that posted nothing.
- Bots are recognised by their GitHub account type; the account name is only a
  fallback.
- Drafts get nothing. The action reads the flag from the PR itself, so it does not
  depend on the trigger; on `pull_request_target` the example workflow also skips
  them earlier, which saves a job.
- A PR that is not open any more when the action gets to it gets nothing either.
  The action reads the PR as it is then, not as it was when the run started; under
  `workflow_run` a run can wait a long time for its turn. It reads the PR once
  more right before its first write, as reading the files and scoring them takes
  a while: closed, or a draft again, by then, nothing is written. With a new head
  by then, the files of that head are read and scored instead, and the same for
  another base branch; three times over, nothing is written, and the run the last
  change started recommends. A push in the moment between that last read and the
  write is not caught.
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
  Review requests are only ever added, never removed, and the reviews a PR is
  already waiting on do not count towards the workload of the people requested
  on it: a re-run does not demote them and request other people on top of them.
  Whoever was asked before is not asked again, so the run on the new head asks
  only people new to the PR, and only while fewer than `top-n` were asked in all.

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

<!-- pr-reviewer-recommender requested: -->
```

The line outside the fold reports on the review requests, so it varies: who
was requested (`Reviews requested from @alice and @bob.`), who was already on the
list (`Already requested: @carol.`), who has reviewed the PR already (`Already
reviewed: @dan.`), whom this action asked on an earlier run (`Asked before on this
pull request, and not asked again: @erin.`), who was left out because `top-n`
reviewers were asked in all (`Not asked, as this action asks at most 3 reviewers
per pull request: @frank.`), and who could not be (`Could not request a review
from @grace (…); add @grace in the Reviewers box.`). When the top candidate has
fewer than five commits and reviews in the touched modules, the table is preceded
by a "Low confidence" note.

The last line is an HTML comment, which GitHub does not show. It is what tells
the comment of this action from any other, and it keeps what no API keeps: the
reviewers this action asked on the PR — here none.

### What has been run on GitHub

All of it on a fork of apache/tsfile, with the workflow files on the fork's
default branch. Each paragraph names the revision it ran: a run says something
about the code it ran, and about no later version.

**The action, on `pull_request_target`, at `896a82b`** (2026-11-26, referenced
by its SHA): triggered by `opened`, by `ready_for_review` (a draft marked ready)
and by `edited` (on a closed PR); the checkout of the PR's base commit where it
differs from the default branch's tip; review requests refused by GitHub (HTTP
422, the fork has no collaborators) and reported as such in the comment; a
comment left by the earlier, Chinese version replaced in place; the
comment-only mode; and the dry-run mode, which wrote nothing. A
`pull_request_target` file on the default branch also ran for PRs against other
branches, conflicting ones included, and skipped the drafts among them. A day
earlier, on 2026-11-25, the same code as it stood then also ran in the vendored
form on `pull_request` (a same-repository PR) and created a new comment. Two
things in that list are no longer what the action does: it does not replace a
comment of the Chinese version, and it does not tell its comments by who wrote
them ("Behaviour").

**The two workflows, on `workflow_run`, the listener at `acff3c9`**
(2026-11-26, with the action step replaced by a log line and a pause, so that
the chain could be watched). That listener looked the PR up among the open ones
only, by head commit; the one above reads the run first, searches closed PRs as
well, and tells a PR closed since the run was created from one pushed over.
What that run showed about the chain, which has not changed:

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

**The lookup as it is now, read-only, on a laptop** (2026-11-26). Its script,
taken word for word from the file above, was given the run number and the head
commit of 24 real signal runs of PRs from forks, the 12 newest such runs of each
of apache/tsfile and apache/iotdb. It named a PR for 12 of them, and for each of
the 12 GitHub's record of that PR agreed on every point: the head commit is the
run's, on the run's branch, in the repository the run's head is in; the PR is
open; and the run is among the checks of its last commit. It named none for the
other 12, and said why: for six the PR has been pushed over since, for four the
commit is in no PR any more, and for two the PR was merged after the run was
created. It exited 0 each time. This tries the lookup on real data; it is not a
run of the workflow.

**What a write token may do**, in a probe step on the fork (2026-11-26, run
45840998152; the job failed later, in another step). The job had what the
action's job has, `contents: read` and `pull-requests: write`. With
`GITHUB_TOKEN` a workflow writes as `github-actions[bot]`; GitHub's answer on a
comment says whether that account wrote it, yes for the comments the step had
just posted and no for one of another account; and the token may edit and
delete a comment that another account wrote. That is why the action does not
take the ability to edit a comment as proof that the comment is its own. A
comment's body comes back from GitHub byte for byte, the `<!-- … -->` line
included.

Not run on GitHub so far: the action on `workflow_run`; the listener above, as a
workflow; and a PR from another repository on any trigger — GitHub does not let
a PR be opened from a branch of a repository to its own fork, so it could not be
made on the fork. Two things have not run on any trigger: a review request that
succeeds, as the fork has no collaborators; and a PR from another repository on
`pull_request`, the read-only token case. The action has not posted a new
comment in English: on that fork it would have pinged the people it names, so
the runs above went through the edit path and the dry run. All of it is covered
by tests that drive the real `gh` CLI against a fake API.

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
