# pr-reviewer-recommender

Recommend and request PR reviewers based on **which modules a PR touches**, who
has committed to those modules and who has reviewed them before. No LLM, no
per-repository configuration, and every score can be read off the repository's
history and the review requests waiting at the time.

Needs what a GitHub-hosted runner has — `gh`, Git and Python 3.10+ — and no
third-party Python package.

## How it scores

For each candidate `u` and the set `M` of modules the PR touches:

```
score(u) = [ Σ_m λc·C(u,m) + λr·R(u,m) + coupling(u, M) + seams(u, M) ] · workload(u)
```

- `C(u,m)` — commits of `u` in module `m`, time-decayed (180-day half-life)
- `R(u,m)` — reviews by `u` of merged PRs that touched `m`, time-decayed; λr =
  2.5, since reviewing is the closer signal to the task at hand
- `coupling` — the PR spans several modules and `u` has committed to all of them
- `seams` — the PR touches one of two modules joined by a Maven dependency but
  not the other, and `u` has committed to both (`m↔n`)
- `workload` — ×0.75 per review request waiting for `u`; six or more: not a
  candidate

A PR that touches nothing but files outside every module (the root README, say)
is scored on that remainder with weight 0.2. The PR author, bots and accounts
with six or more reviews waiting are left out of the ranking.

Also ships `scripts/gen_codeowners.py`, which writes a suggested CODEOWNERS from
module history.

Modules are discovered from the repository: Maven `<module>` entries (recursive)
and directories with build markers (`go.mod`, `CMakeLists.txt`,
`pyproject.toml`, …), together; the top-level directories where both give
nothing. How deep each is looked for: `DESIGN.md` §2. A file belongs to the
module with the longest matching prefix.

## Backtest results

To see how well it recommends, the recommender was run on pull requests that are
history already: the merged PRs of the two repositories it is meant for,
apache/iotdb and apache/tsfile (`scripts/backtest.py`). Each PR is recommended
for as at the moment it was opened, the commit history and the review records
being cut off there but for four things (`DESIGN.md` §5), and the result is set
against who did review it. The PRs tried are those, of the 200 merged PRs of
each repository most recently updated before a cut-off day (`CHANGELOG.md`),
that got a review that counts here: one by a person other than their author, in
GitHub's sense of a review, among the hundred reviews of a PR read at most.

| Repository | Merged PRs tried | The first one recommended was among the reviewers | One of the first three was |
|---|---|---|---|
| apache/iotdb | 99 | 23% (16–32%) | 77% (68–84%) |
| apache/tsfile | 51 | 57% (43–69%) | 82% (70–90%) |
| Both | 150 | 35% | 79% |

A PR counts as a hit when someone recommended did review it — in GitHub's sense
of a review: one submitted as approved, changes requested or commented, by a
person other than the author. A review dismissed since is not counted, and a
"+1" in a comment is not one. The parentheses give 95% confidence intervals.

How to read this:

- **Read the whole list, not the first name.** In IoTDB the first person
  recommended was among the reviewers in 23% of the PRs, and one of the first
  three in 77%: in most PRs the list has the right people in it, but the order
  does not single one out.
- **TsFile is slightly ahead of IoTDB on the first three**: 82% against 77%. The
  intervals overlap, so the difference does not support a conclusion.
- **The sample is one part of the whole.** Half to three quarters of those 200
  merged PRs went in without a review by anyone but their author that counts
  here, and on those nothing can be checked. What is left is small — 99 PRs in
  IoTDB, 51 in TsFile (`DESIGN.md` §6) — and it says nothing about the others.
- **The replay is not the action.** Four things in it are not as of the moment
  the PR was opened, among them that a PR is scored on the files it has once
  merged; and it differs from the action in six points, among them that the
  reviews waiting on each person are left out, as they cannot be had for a past
  moment. What each of these does to the numbers was not measured. Nor is the
  TsFile sample stable in size: it depends on how far back the merged PRs were
  scanned — of the 100 most recently updated, 16 qualify, of 200, 51
  (`DESIGN.md` §7).

Protocol and caveats in full: `DESIGN.md` §5 and §7. The run itself, with its
date: `CHANGELOG.md`.

## What has run on GitHub

The action has run on GitHub on a fork of apache/tsfile only. On
`pull_request_target` the build that ran wrote for real — it edited a comment in
place — and its review requests were refused by GitHub (HTTP 422 — the fork has
no collaborators) and reported so in the comment. An earlier version ran on
`pull_request`, in the vendored form, for a PR from a branch of the repository
itself, and posted a new comment. On `workflow_run` it ran in the dry run only,
in the vendored form and as a remote action. The lookup step of the
`workflow_run` form ran in each of those runs; its script ran besides against
real runs of apache/iotdb and apache/tsfile, read-only and on a laptop.

Not run on GitHub so far:

- a review request that succeeds;
- a new comment in English, posted by the action in a run of its own: the runs
  edited a comment that was there; the function that posts has run in a write
  check, on a comment that names nobody;
- the action on `workflow_run` with the dry run off;
- a PR from another repository, on any trigger;
- the parts of the action and of the lookup step that those runs did not reach,
  changes made after the runs among them, and a re-run of the
  `pull_request_target` job after the PR was made to target another branch.

What the action does in these cases, a successful review request included, is
covered by tests, most of which drive the real `gh` CLI against a fake API —
save what GitHub hands it on a re-run: whether the event keeps the base branch
the PR targeted at first, which the tests take as given, no run has shown
(`CHANGELOG.md`). The tests run on macOS and, in the CI of this repository, on
Linux, on a GitHub-hosted runner. What each of the rest rests on, and the dated
record of every run of the action on GitHub: `CHANGELOG.md`.

## Usage as a GitHub Action

Of the triggers used here, two start a workflow that holds a write token:
`pull_request_target` and `workflow_run`. Both run in the context of the
**default branch**, and for neither does a file on another branch count. The PR
that adds the file to the default branch therefore gets no run itself; the next
ones do. (Under `workflow_run`, described below, the PR that adds the two files
does get one run of the signal workflow, which ends without a recommendation.)

Whether `pull_request_target` is yours to use is not only for you to decide:

| | `pull_request_target` | `workflow_run` |
|---|---|---|
| Workflow files | one, on the default branch | two: the one with the token on the default branch, the other on every branch that receives PRs |
| Public repositories | blocked by GitHub from 2026-12-02, unless an Actions event policy allows the trigger | not affected |
| Private and internal repositories | allowed | allowed |
| Apache Software Foundation repositories | not allowed | the prescribed form |
| PR from a fork whose workflows wait for an approval | recommended at once | recommended, as a rule, when the approval is given |
| PR from a fork whose workflows never run | recommended | nothing, as a rule |
| PR with a merge conflict | recommended | nothing, as a rule, until the conflict is resolved |
| PR against a branch other than the default one | that branch's history | the default branch's history and layout; the comment says so |

The block in the second row is GitHub's own
([announcement](https://github.blog/changelog/2026-11-02-pull_request_target-blocked-by-default-december-2/)):
it applies to public repositories on GitHub Free, GitHub Team and GitHub
Enterprise Cloud, and not to GitHub Enterprise Server.

The two rows on forks have not been observed in a run of this action; what there
is, is a count on apache/iotdb, in `CHANGELOG.md` with its date.

### Remote action

On `pull_request_target`, for a repository that may use it. The shortest setup,
and the one that covers PRs against every branch — release branches included:

```yaml
# .github/workflows/reviewer-recommend.yml, on the default branch
name: reviewer-recommend
on:
  pull_request_target:
    types: [opened, ready_for_review, reopened]
permissions:
  contents: read
  pull-requests: write
jobs:
  recommend:
    if: github.event.pull_request.draft == false   # a draft waits until it is ready
    runs-on: ubuntu-latest
    timeout-minutes: 15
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

The `concurrency` block makes the runs of one PR take turns. Without it, two
that overlap — a PR opened, closed and opened again within a moment — can both
find no comment of theirs yet and each post one.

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

The local action is read from the PR's base commit, so the directory has to
exist on every branch whose PRs you want covered. A release branch cut before
the action was added does not have it — use the remote form for those. This
matters more than it sounds: when it was counted, 4,778 of the 18,075 pull
requests of apache/iotdb targeted a branch other than the default one
(`CHANGELOG.md`). `actions/checkout` is pinned to a commit SHA as well, the one
`action.yml` uses: the step runs in a job that holds a write token. The
`concurrency` block of the remote form belongs in this job as well.

### Repositories that do not allow `pull_request_target`

The Apache Software Foundation is one: its [GitHub Actions
policy](https://infra.apache.org/github-actions-policy.html) forbids the trigger
for anything that holds a token, disables it for its repositories from November
2026, and prescribes the two workflows below instead. From 2026-12-02 every
public repository, GitHub Enterprise Server apart, without an allowing Actions
event policy is another.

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
  it, and, as a rule, the recommendation starts with it.

Two files, in two places. The second has to be on the default branch only. The
first has to be on **every branch that receives PRs**: GitHub takes the
definition of a `pull_request` workflow from the merge reference of the PR, base
branch plus PR, so a PR against a release branch that does not have the file
starts no signal — unless the PR itself adds it — and where it does not, gets,
as a rule, no recommendation. The PR that adds the two files gets a run of the
signal workflow and no recommendation: the listener is not on the default branch
until that PR is merged.

The first workflow is started by a pull request as it is opened, marked ready
for review, given a new commit or opened again after being closed — one with a
merge conflict starts no `pull_request` workflow at all, nor one whose head
commit's message says to skip the runs — and does nothing. Its definition is
taken from the PR, so the PR that triggers it may have changed the file. It
therefore gets nothing to work with — no permission, no checkout — and its only
purpose is to complete. As far as the listener goes, a PR that changes the file
is as any PR is to each signal run: the changed definition decides which
activities start one — others, or none — and the listener takes a run of the
signal workflow only under the name it knows, started by a pull request and
ended successfully; where the changed definition gives it anything else, no
lookup starts, and the PR goes, as a rule, without a recommendation. The
listener takes from the run the fact that it happened and two IDs — the run's
number and its head commit — and reads everything else through the API. What the
run itself may do with the token it gets is another matter, and the next
paragraph's.

What keeps the signal workflow harmless, then, is not the file: it is that a PR
from a fork gets a token that may only read, and no secrets. That is so by
default. In a **private or internal repository** it depends on two settings,
under Settings → Actions → General → "Fork pull request workflows": leave
**Send write tokens to workflows from pull requests** and **Send secrets to
workflows from pull requests** off wherever PRs may come from people you would
not trust with write access. With either on, the definition of the signal
workflow is theirs to change — `permissions: {}` in the template is what the
file asks for, and a PR can edit the file. A PR from a branch of the repository
itself is from someone who has write access already; in a public repository
GitHub gives fork PRs a read-only token and no secrets whatever the settings.

```yaml
name: reviewer-signal

on:
  pull_request:
    types: [opened, ready_for_review, synchronize, reopened]
    # synchronize belongs here: only an event starts a run, and only a run
    # recommends. Without it, a push after the opening starts no run, so
    # what it changed is not recommended for.
    # reopened: one closed and opened again is recommended for as on opening.

# The definition that runs is taken from the pull request, so the PR that
# triggers it may have changed this file. It therefore asks for nothing: no
# permission, no checkout, and one echo. Its only purpose is to complete.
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
          # Fields are separated by a character that is not a blank and that
          # none of them can hold: `read` keeps an empty field where it is. Two
          # tabs in a row would count as one, and what follows an empty field
          # would shift into its place — a pull request whose fork is gone
          # names neither the owner nor the repository of its head.
          sep=$'\x1f'
          time_re='^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$'
          stamp() { local d=${1//[^0-9]/}; echo "${d:0:14}"; }
          lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
          # Times are told apart digit by digit, as numbers are, and that puts two
          # in order only where both are times there are. So each is asked to be in
          # the calendar as well: the month, the day — February's by the year —, and
          # the hour, the minute and the second each within its range. Left to its
          # shape alone, `2026-13-45T25:61:61Z` would pass for a time later than
          # every other, and a pull request opened at it for one opened after every
          # run. Asked in a condition, where its failing is seen and ends nothing.
          in_calendar() {
          local t=${1//[^0-9]/}
          local y=$((10#${t:0:4})) m=$((10#${t:4:2})) d=$((10#${t:6:2})) days
          [ "$m" -ge 1 ] && [ "$m" -le 12 ] && [ "$d" -ge 1 ] || return 1
          [ "${t:8:2}" -le 23 ] && [ "${t:10:2}" -le 59 ] && [ "${t:12:2}" -le 59 ] || return 1
          case $m in
          2) if [ $((y % 4)) -eq 0 ] && { [ $((y % 100)) -ne 0 ] || [ $((y % 400)) -eq 0 ]; }; then days=29; else days=28; fi ;;
          4|6|9|11) days=30 ;;
          *) days=31 ;;
          esac
          [ "$d" -le "$days" ]
          }
          # A branch name as git allows one (git check-ref-format): no blank,
          # none of ~ ^ : ? * [ \, no "..", no "@{", no part that starts with a
          # dot or ends in ".lock", no slash at either end nor two in a row, and
          # not ending in a dot ("@" alone is one: refs/heads/@ is a name git
          # allows). Nor a control character, which the jq
          # filters below refuse in every field before this is asked. (The
          # blank is spelled out: a class such as [:space:] takes in other
          # characters as well in some locales, which git allows.) A name that
          # is not one is no branch the run was on, nor one to tell from it:
          # told from the run's by the letter, a name with a blank at its end
          # would leave the pull request out as one of another branch.
          ref_ok() {
          case $1 in
          ''|*' '*|*[~^:?*\\[]*|*..*|*'@{'*|/*|*/|*//*|*.|*.lock|*.lock/*|.*|*/.*) return 1 ;;
          esac
          }
          owner_re='^[A-Za-z0-9_-]+$'      # what an account's login is made of (_ in those of managed users)
          name_re='^[A-Za-z0-9._-]+$'      # what the name of a repository is made of
          # Each field comes as the API gives it or not at all: a string as it
          # is, a missing one as empty, anything else makes jq fail. Written
          # out as text instead, a number or an object would pass for a name: a
          # branch called "null" would be looked for, and found. A string with
          # a control character in it makes jq fail as well: a line break
          # would end the record there, and what follows it would not be read
          # — nor would the separator, in a field, be told from one.
          run=$(gh api "repos/$REPO/actions/runs/$RUN_ID" \
            --jq 'def text: if type == "string" then (if any(explode[]; . < 32 or . == 127) then error("a control character")
          else . end) elif . == null then "" else error("not a string") end;
          [(.head_sha | text), (.head_branch | text), (.head_repository.full_name | text), (.created_at | text)] | join("\u001f")') \
            || { echo "::error::could not read what run $RUN_ID was"; exit 1; }
          IFS=$sep read -r run_sha branch head_repo created <<< "$run" || true
          if [[ "$run_sha" != "$HEAD_SHA" ]] || ! ref_ok "$branch" \
            || [[ ! "$head_repo" =~ ^[A-Za-z0-9_-]+/[A-Za-z0-9._-]+$ ]] \
            || [[ ! "$created" =~ $time_re ]] || ! in_calendar "$created"; then
          # The repository of the head has to be an owner and a name, and
          # nothing more: the listing below is asked for by that owner.
          # Said with blanks where the separators were, which the log would not show.
          echo "::error::run $RUN_ID does not say what it ran on; the API answered: ${run//$sep/ }"
          exit 1
          fi
          # Says which pull request started the run, from what the listing
          # lists. It was started by a pull request that was open, on the branch
          # the run was on, when the run was created. Of the pull requests on
          # that branch, one opened after the run was created did not exist to
          # start it, and one closed before was not open to; every other is
          # kept as a candidate, whatever head it has now: the listing gives
          # the head as it is now, and the one that started the run may have
          # been pushed to, or closed, since. Gone by its head, a later pull
          # request with the run's head commit on the same branch would pass
          # for it, and be written to. A head in another repository than the
          # run's is another pull request's, and is left out. One whose head
          # repository is not named — its fork may be gone since — may be the
          # one's: it is counted, and not taken for it. One candidate, with the head
          # commit of the run and its repository named: that is the one. More
          # than one: nothing tells which. None with the head commit of the run:
          # nothing to recommend, as the one that started it was pushed to since.
          # The times are not trusted altogether, though. They come from
          # another place than the run's own, each to the second, and the pull
          # request that started the run may be put on the wrong side of the
          # run's creation by them: opened a moment before the run was created,
          # it is put after; closed a moment after, it is put before. Left out
          # then, the one candidate left may be another, which is written to.
          # So one left out by its times is kept as a rival. One put after the
          # run by its opening time is one whatever its state and its head now:
          # closed since, it may well be the one. One put before the run by
          # its closing time is one only with the head commit of the run now:
          # were it the one, either the times are off by a moment — it was
          # open when the run was created and closed right after — or the run
          # was made late, created only after it was closed; nothing was
          # pushed in either case. Were every one closed on a branch before a
          # run a rival, nothing would be written to on a branch used before.
          # Where there are two candidates or more, or the one candidate that
          # would be written to, a rival makes it that there may be two, and
          # nothing is written. Alone, a rival is no candidate: as like a
          # later pull request on a branch brought back to the run's commit,
          # with the one that started the run pushed over, as the one itself
          # with the times off; nothing is written either way.
          # Every line is checked for its shape first — a branch name as git
          # allows one, an owner and a repository name of what they are made
          # of, times in the calendar, a closing time not before the opening —,
          # and a pull request met
          # twice counts once: the pages of the listing are asked for one after
          # the other, and one opened in the meantime moves them on by one, so
          # that the last of a page is the first of the next. Met twice and said
          # two ways — pushed to, or closed, between the two pages —, the step
          # fails: either line may be the one that keeps a pull request from
          # being written to. A line not understood is neither "another pull
          # request" nor "none found": taken for either, it would leave a green
          # run that wrote to the wrong pull request, or to none.
          classify() {
          local number state merged oid ref owner name closed opened listed=0 place shaped seen="" line met same one
          local numbers=() states=() with_head=() unnamed=() rivals=() rival_heads=() earlier=()
          while IFS=$sep read -r number state merged oid ref owner name closed opened; do
          [ -n "$number" ] || continue
          shaped=yes
          [[ "$number" =~ ^[1-9][0-9]*$ ]] || shaped=no
          [[ "$state" =~ ^(open|closed)$ ]] || shaped=no
          [[ "$merged" =~ ^(yes|no)$ ]] || shaped=no
          [[ "$oid" =~ ^[0-9a-f]{40}$ ]] || shaped=no
          ref_ok "$ref" || shaped=no
          [[ "$opened" =~ $time_re ]] && in_calendar "$opened" || shaped=no
          if [ -n "$owner" ] && [ -n "$name" ]; then
          place=named
          [[ "$owner" =~ $owner_re && "$name" =~ $name_re ]] || shaped=no
          elif [ -z "$owner" ] && [ -z "$name" ]; then place=none
          else shaped=no; place=none
          fi
          if [ "$state" = open ]; then
          if [ "$merged" != no ] || [ -n "$closed" ]; then shaped=no; fi
          else
          [[ "$closed" =~ $time_re ]] && in_calendar "$closed" || shaped=no
          # Closed before it was opened, by the times: one of the two is wrong,
          # and either may be the one that leaves it out.
          if [ "$shaped" = yes ] && [[ "$(stamp "$closed")" < "$(stamp "$opened")" ]]; then shaped=no; fi
          fi
          if [ "$shaped" = no ]; then
          echo "::error::a line of the listing's answer is not as expected: $number $state $merged $oid $closed $opened" \
            "(its branch and the repository of its head are checked too, and not shown)"
          return 1
          fi
          line="$number$sep$state$sep$merged$sep$oid$sep$ref$sep$owner$sep$name$sep$closed$sep$opened"
          case " $seen" in *" $number "*)
          met=""; same=no
          for one in "${earlier[@]}"; do
          case "$one" in
          "$number"$sep*) met=$one; if [ "$one" = "$line" ]; then same=yes; fi; break ;;
          esac
          done
          if [ "$same" != yes ]; then
          echo "::error::the listing answers two ways of one pull request: ${met//$sep/ } — and: ${line//$sep/ }"
          return 1
          fi
          continue ;;
          esac
          seen="$seen$number "
          earlier+=("$line")
          listed=$((listed + 1))
          [ "$ref" = "$branch" ] || continue
          if [ "$place" = named ] && [ "$(lower "$owner")/$(lower "$name")" != "$(lower "$head_repo")" ]; then continue; fi
          if [[ "$(stamp "$opened")" > "$(stamp "$created")" ]]; then
          rivals+=("$number")
          if [ "$oid" = "$HEAD_SHA" ]; then rival_heads+=("$number"); fi
          continue
          fi
          if [ "$state" != open ] && [[ "$(stamp "$closed")" < "$(stamp "$created")" ]]; then
          if [ "$oid" = "$HEAD_SHA" ]; then rivals+=("$number"); rival_heads+=("$number"); fi
          continue
          fi
          numbers+=("$number")
          states+=("$state")
          if [ "$oid" = "$HEAD_SHA" ]; then with_head+=("$number"); fi
          if [ "$place" = none ]; then unnamed+=("$number"); fi
          done <<< "$rows"
          # Rivals are counted where two or more are found anyway, and with the one
          # candidate that would be written to: two may be the one then.
          if [ "${#numbers[@]}" -gt 1 ] \
            || { [ "${states[0]}" = open ] && [ "${#with_head[@]}" = 1 ] && [ "${#unnamed[@]}" = 0 ]; }; then
          numbers+=("${rivals[@]}")
          with_head+=("${rival_heads[@]}")
          fi
          if [ "${#numbers[@]}" -gt 1 ]; then
          all=$(printf '%s\n' "${numbers[@]}" | sort -n | paste -sd, -)
          heads=$(printf '%s\n' "${with_head[@]}" | sort -n | paste -sd, -)
          found="several:$all:$heads"
          elif [ "${#numbers[@]}" = 0 ] || [ "${#with_head[@]}" = 0 ]; then
          found="none:$listed"
          elif [ "${#unnamed[@]}" = 1 ]; then
          found="unknown:${numbers[0]}"
          elif [ "${states[0]}" = open ]; then
          found="number:${numbers[0]}"
          else
          found="closed:${numbers[0]}"
          fi
          }
          # Lists the pull requests whose head is the branch the run was on,
          # in the repository the run's head is in: open, closed and merged
          # alike, from a fork or from a branch of this repository, and from a
          # branch that is gone since. Nothing else says which pull
          # requests from a fork are on that branch. Nor does the run say which
          # one started it: it lists those that are open with its head commit
          # or its branch, and GitHub's own description of the field says they
          # are "not necessarily" the one that started it — for a pull request
          # from a fork, as far as seen, it lists none. Not the search for the
          # head commit: it left a pull request from a fork out now and then,
          # and what that costs is not known of the one left out: one that
          # would have kept another on that branch from being handed on — a
          # candidate, or a rival — or one that changes nothing. The listing by
          # head leaves out, as far as seen, one whose fork is gone since. So
          # may the one that started the run be gone from the list: handed on
          # by the rules above, another on that branch may be taken for it
          # instead; what is written to it is for the action to say, as for any
          # PR. Asked once: none found is the usual answer once the author
          # pushed again — the head has moved on, and that push starts a run of
          # its own — and a listing that failed fails this step, for it must
          # not read as "no pull request". A page that is not a list fails it
          # the same way: read as an empty one, it would end the listing there.
          rows=$(gh api -X GET "repos/$REPO/pulls" -f "head=${head_repo%%/*}:$branch" -f state=all -f per_page=100 \
            --paginate \
            --jq 'def text: if type == "string" then (if any(explode[]; . < 32 or . == 127) then error("a control character")
          else . end) elif . == null then "" else error("not a string") end;
          if type != "array" then error("not an array") else .[] end
          | [(.number | if type == "number" and (. == floor) then tostring else error("not a whole number") end),
          (.state | text), ((.merged_at | text) as $merged | if $merged == "" then "no" else "yes" end),
          (.head.sha | text), (.head.ref | text), (.head.repo.owner.login | text), (.head.repo.name | text),
          (.closed_at | text), (.created_at | text)] | join("\u001f")') \
            || { echo "::error::could not list the pull requests whose head is the branch the run was on"; exit 1; }
          classify
          PR=
          case "$found" in
          number:*) PR=${found#number:} ;;
          several:*) both=${found#several:}; all=${both%%:*}; heads=${both#*:}
          if [ -n "$heads" ]; then heads=" #${heads//,/, #}"; else heads=" none"; fi
          echo "several pull requests on the branch the run was on may be the one that started the run: #${all//,/, #} — with the head commit of the run now:$heads. Nothing tells which one did, nothing to recommend" ;;
          closed:*) echo "the pull request with the head commit of the run on the branch the run was on (#${found#closed:}) was open when the run was created and is closed since: nothing to recommend" ;;
          unknown:*) echo "the pull request with the head commit of the run on the branch the run was on (#${found#unknown:}) does not say which repository its head is in: nothing to recommend" ;;
          none:*) echo "no pull request that was open when the run was created has the head commit of the run now, on the branch the run was on, among the ${found#none:} the listing listed: nothing to recommend" ;;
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
commit of the run. The action does the same: `action.yml` gives `ref:` on
`pull_request` and `pull_request_target`, the PR's base commit, and none on
`workflow_run`. Told the commit of the run explicitly, `actions/checkout`
compares it with the head commit of the PR from a fork and refuses the checkout
when the two are the same. They are for a PR opened from a fork's copy of the
default branch, up to date with it, to a branch behind it. Left out, the
checkout takes that commit on its own.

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
  The event is not enough to go by: it has no `pull_request` field, and for a PR
  from a fork — the case the lookup is for — its list of them,
  `workflow_run.pull_requests`, is empty as well; nor does the run say, asked
  about by its number: what it lists are the PRs that are open with its head
  commit or its branch — for a PR from a fork, none, as far as seen. So the
  lookup works the same for PRs from forks and for the others: it asks for the
  PRs, open, closed and merged alike, whose head is the branch the run was on in
  the repository the run's head is in, and goes through them, as a PR may have
  been closed while the run waited. The list is GitHub's own, not a search
  index, and is read page by page.
- A PR may have started the run when its head branch is the branch the run was
  on — the same branch in another repository is another PR's — and when it was
  open at the time: opened no later than the run was created, and open now or
  closed at or after the run was created. Every PR on that branch that was open
  at the time counts as a candidate, whatever head it has now. One for which the
  listing names no head repository counts too, and is never taken for the one.
- One open candidate, with the head commit of the run, and no rival (next item):
  that is the one, and its number is handed on. More than one — a branch sent to
  two base branches: nothing tells which of them started the run, so none is
  written to. One closed since the run was created, and no other: nothing is
  written. None with the head commit of the run — as a rule the one that started
  it has been pushed to since: nothing.
- The times come from two APIs, each to the second, so the PR that started the
  run may be put on the wrong side of the run's creation. A PR that may be the
  one for that reason is kept as a rival — one put after the run by its opening
  time, whatever its state and its head now, or one put before it by its closing
  time that has the run's head commit now — and with a rival nothing is written,
  be there a candidate or none.
- What the lookup hands on is a number, or nothing, and says which case it
  found. Anything else fails the job, so does a listing that fails, a page of it
  included: a failure must not read as "no PR", which would skip the
  recommendation and leave a green run.
- No PR with the run's head commit is the usual case of the author having pushed
  again in the meantime. Nothing happens on that run when the push is before the
  lookup and the lookup hands no PR on: the push starts a run of its own, and
  that one recommends where its lookup finds the PR. After the lookup, where it
  hands the PR on, the run goes on to it, whose files it reads as they are by
  then — as a rule the pushed ones; a push that a later reading of the PR finds
  makes it read them again, or stops the run; one that comes after the last
  reading is not seen, the recommendation being for the head read before it; the
  run of the push follows, as a rule, and, where its lookup finds the PR and it
  writes, updates the comment. The listing is asked for once.
- The first job passes one thing on, the number it found, and the job with the
  write token starts only when there is one.
- Runs of one PR take turns (`concurrency`, keyed by that number), so that two
  that follow each other closely — a draft marked ready for review as soon as it
  is opened — do not both find no comment of theirs yet and each post one.
  Should two still overlap, the next run that writes leaves one comment of this
  action, as a rule: it edits the newest and deletes the earlier ones, and a
  delete that fails is only reported — a later run that writes tries again on
  whatever is left.
- Drafts are left alone by the action, which reads the flag from the PR. A
  signal workflow has no trustworthy flag to offer. So is a PR that is closed by
  the time the action gets to it: the lookup already passes nothing on for one
  closed at or after the run was created, and the action reads the PR again
  before its first write, before each review request that follows a first, and,
  where it sent a review request, once more before its comment ("Behaviour").

The rules in every case, and what the tests of the step cover: `BEHAVIOUR.md`.

What this form does not cover:

- A PR with a merge conflict. GitHub starts no `pull_request` workflow for it,
  so it starts no signal of its own — as a rule, none at all: another PR on its
  branch can start one, and by it the PR is as any PR to the lookup and to the
  action, neither of which looks at whether it merges. Once the author has
  resolved the conflict and pushed, it is as for any PR: the push starts a
  signal as any push does, and whether a recommendation comes of it is by the
  lookup's rules and the action's. How much that leaves out is a property of the
  project; `CHANGELOG.md` has the count for apache/iotdb. The
  `pull_request_target` form is not held back by it.
- A PR against a branch that does not have the signal file. Until the file is
  there, a push starts no signal either, unless the PR itself adds it.
- A PR against a branch that is laid out differently from the default branch.
  The action reads the default branch — under the Apache policy the only branch
  such a workflow may check out — so it finds the modules of that branch, and a
  file whose path is under none of the modules of that branch falls outside
  every module. The comment then says which branch was read. The `rel/0.12` to
  `rel/1.1` branches of apache/iotdb are laid out like that (`server/` where
  master has `iotdb-core/`); `dev/1.3` and `rel/1.2` are laid out as master is.
- Two PRs on the same branch — a branch sent to two base branches — that were
  both open when the run was created, or one of which was closed at or after it:
  neither is written to, as nothing tells which of them started the run,
  whatever head each has now. They stay that way while both are open: a push
  moves both, as they share the branch. One closed before the run was created,
  and not opened again since, is taken not to have started it: it is not counted
  as a candidate, but where it has the run's head commit now it is a rival, and
  keeps the run from writing to another PR on the branch ("The times are not
  trusted altogether", in `BEHAVIOUR.md`). One that was closed when the run was
  created and has been opened again since counts as open at the time: that can
  cost a run its recommendation.
- A PR whose signal run waits for an approval, as runs of PRs from forks can
  and, in an ASF repository, by default do for anyone who is not a committer: as
  a rule, the recommendation waits with it.
- A PR that the listing has only after the lookup came and went. The listing is
  asked for once: as a rule, the run ends with a note and no recommendation,
  until a later event, or a re-run of the run, brings one. That a listing lags
  was not seen, on the list of the newest PRs and on the search
  (`CHANGELOG.md`). The listing by head was not watched that way.
- The author of a PR can open a second one from the same branch, to another base
  branch, and from then on keep both from being recommended for: every run of
  that branch has two PRs to choose from and writes to neither, until one of
  them is closed, the branch is pushed to, and the run of that push comes —
  until then the one closed is at the run's head commit still, and counts as a
  rival. It costs a recommendation and nothing else. Only someone who may open a
  pull request from that branch can do it: as a rule its author, or someone else
  with write access to the branch. And a PR that the listing names another head
  repository for than the one the run's head is in is never a candidate, nor a
  rival.
- A PR opened after the run was created did not exist to start it: it is not a
  candidate, but a rival (see above), open or closed, whatever head it has now.
  The rule costs a run its recommendation where the PR that started it is the
  one candidate that would be written to. It was weighed against that in a
  replay on real PRs (`BEHAVIOUR.md` and `DESIGN.md` §11 have the numbers,
  `CHANGELOG.md` the replay). What is written in a wrong case would be right for
  the PR written to — the action reads its files and recommends reviewers for
  them — and the PR that started the run would get none from that run.
- What is left altogether is two cases. The first: a PR that started the run,
  was pushed to and was closed, all before the run was created — a run made late
  — while another PR sits open on the branch at the run's commit. Closed before
  the run by its time and at another head now, the first is neither a candidate
  nor a rival. Is the other then the one candidate, open, with the head commit
  of the run and its head repository named, and is there no rival, its number is
  handed on; the action writes to it as to any PR — nothing to a draft by the
  time the action first reads it, and no recommendation to one closed by then,
  or to one with no files or nobody to recommend, and nothing to one opened by a
  bot. The PR that started the run is owed nothing, being closed. The other is
  open at the run's commit, which a run of its own can come for as well — for
  its opening, or for the push of that commit — and where the two score the same
  list of files (each gets as far as its files at the same head, the PR's base
  branch staying as it is in between, tip included, and GitHub's list of them
  the same in both), they recommend for those: one comment, which the later run
  edits in place where it writes and finds it, and nobody asked twice as far as
  the record of the comment goes. Not always the same people: the other's own
  run may have ended without writing, on a listing it could not settle — those
  asked on it then get a notification that its own run did not send — and two
  runs read the rest of what a recommendation is made of — the reviews waiting
  elsewhere, the merged PRs — at different moments. The rule above is not made
  stricter for it. How often that happens was counted in a replay on real PRs,
  for delays of the run that the replay assumed; so was the cost of the
  alternative, counting every closed PR as a rival: it would rule the case out,
  and leave a PR that is alone on its branch and open without a recommendation
  (`BEHAVIOUR.md` and `DESIGN.md` §11 have the numbers, `CHANGELOG.md` the
  replay). The second is a listing that comes back short. One way it does, as
  far as seen: a PR whose fork is gone is not on it (`CHANGELOG.md`, under "The
  listing by head, what a run lists, the search"). What happens once the fork of
  the PR that started the run is deleted while the run waits was not seen. The
  lookup fails the job if the run says no head repository by then; if it says
  one still, and a valid listing is without the PR and names no other PR that
  would be handed on, the run ends with a note and no recommendation. Beyond
  that, should the listing leave out the PR that started the run and list
  another on that branch, open now and at the time, with the run's head commit
  now, its head repository named, and nothing else that counts (a second
  candidate or a rival), the lookup hands that other one on; the action writes
  to it as to any PR — nothing to a draft by the time the action first reads it,
  and no recommendation to one closed by then, or to one with no files or nobody
  to recommend, and nothing to one opened by a bot. What is written is right for
  it — the action reads its files and recommends reviewers for them — but it is
  a recommendation that no event of that PR asked for, and the PR that started
  the run gets none from that run. That the listing leaves a PR out changes that
  only where the PR is one that would have kept the lookup from handing the
  other on: a candidate, one that counts as open at the time, or a rival — one
  put after the run by its opening time, whatever its state and its head now, or
  one put before it by its closing time that has the run's head commit now. That
  is, as a rule, the PR that started the run; where that one is neither — closed
  before the run was created, at another head, whether the listing has it or not
  — the other one is handed on on a complete listing as well; the PR that
  started the run being on the listing again by itself changes nothing, and only
  where another PR that counts is left out does the listing make the difference.
  That the listing misses any other was not seen (`BEHAVIOUR.md`;
  `CHANGELOG.md`: "The lookup, read-only, on a laptop").

The tests compare the two files with what they should be, line by line, so that
nothing can be added to them: no permission, no expression read from the event,
no step. They run the lookup step under `bash -e` with a stand-in for `gh`, and
once more with the real `gh` against a fake API. What they cover, case by case:
`BEHAVIOUR.md`.

### Inputs

| Input | Default | Meaning |
|---|---|---|
| `github-token` | — (required) | Token with `pull-requests: write`; the checkout needs `contents: read` as well. `secrets.GITHUB_TOKEN` is enough on `pull_request_target` and on `workflow_run`. |
| `pull-request-number` | — | Number of the pull request. Taken from the event when left out, as on `pull_request_target`. A `workflow_run` event has no `pull_request` field, so that workflow passes the number. It has to be the number on its own: 1 to 12 digits and no leading zero. Anything but an empty string takes the place of the event's number, and the action stops before its first request to the API when that is not a number (the checkout of the base, a step of the action, has run by then). On `pull_request` and `pull_request_target` it has to be the event's own number: the commit on disk is the base of that PR as the event had it, and given another the action stops there as well (exit 2). |
| `top-n` | `3` | How many reviewers to recommend and request. At least 2. It also bounds what the action asks on a PR in all, over all of its runs; see "Behaviour" for the cases in which it does not. |
| `window-days` | `365` | How far back the history goes. |
| `request-reviewers` | `true` | Also request the recommended reviewers. `false` posts the comment only. |
| `dry-run` | `false` | Print the comment and the requests to the log. Writes nothing. |

### Behaviour

- One comment per PR, edited in place on later runs. Should two runs have
  overlapped and each left one, the next run that writes edits the newest and
  deletes the earlier ones of this action; a delete that fails is only reported,
  and a later run that writes tries again on whatever is left. Which comments
  are this action's is not guessed: a comment is taken for this action's only
  when GitHub says that the account behind the token wrote it, it starts with
  the recommender's heading, and it ends with the line this action puts there
  ("What the comment looks like"). Nothing else is ever edited or deleted.
- Reviewers are requested **before** the comment is written, and the comment
  reports what happened: who was requested, who was already on the PR's list of
  reviewers or has reviewed it, whom this action asked on an earlier run, who
  was left out because `top-n` reviewers were asked in all, and who could not
  be. GitHub refuses a request for someone who is not a collaborator of the
  repository (HTTP 422); the comment then says who and asks for them to be added
  by hand — unless a later reading of the run shows them on the PR's list of
  reviewers or among those who have reviewed, and then it says that.
- Each reviewer is asked once per PR by this action, and at most `top-n`
  reviewers in all, as far as the record of the comment goes. A later run goes
  by the record line of the comment, so all that is off for a request missing
  from the record: the comment deleted, a run that asked for reviewers and
  failed before its comment was up, an edit that showed late and was written
  over. And a request that could not be confirmed holds its place on a later run
  only where that run sees it on the PR's list of reviewers or sees a review by
  that person.
- A write whose answer does not come is not simply sent again: the action looks
  whether it was carried out, and tries up to three times in all. A request that
  cannot be confirmed either way is said so in the comment, and the person is to
  be added by hand — unless a later reading of the PR shows the request or a
  review by that person, and then the comment says so instead.
- The PR is read again before each request that follows a first, before one that
  is sent again after a wait, before the comment on a run that sent a review
  request, and before a comment that is sent again after wait, that goes to
  another comment of this action's because the one to be edited was found gone,
  or that brings a try that shows late to the text of the run. Closed or a draft
  again by then: nothing more is requested and no further recommendation is
  written. At another head, or made to target another branch by then: the same,
  and the job fails. As a rule, where a request of the run holds a place, a
  comment that says the run stopped is posted in place of the recommendation,
  ending with the record; it is posted as well where the run saw an earlier
  run's request that it could not confirm. The comments are listed again before
  the first try at the comment that says the run stopped, and what the new
  listing shows another run to have written in the meantime is not written over;
  that is looked at once — a try sent again after a wait can still write over
  it.
- A PR that is a draft when the action first reads it gets nothing, and one that
  is not open any more by then gets no recommendation either. The action reads
  the PR as it is then, not as it was when the run started.
- Under `workflow_run` the action reads the default branch, whatever branch the
  PR targets. When the two differ, the comment says so above the table.
- A comment that cannot be posted fails the job (exit 1) rather than letting a
  run pass that posted nothing.
- Bots are recognised by their GitHub account type and by their account name — a
  whole word such as `bot` or `codecov` in it, or one of a few automation
  accounts named in full — and either is enough for an account not to be a
  candidate. A commit counts for nobody where the commits API links its email
  address to no account, or to a bot's only: commit history counts for an
  account through the email addresses the API links to it, and through no other.
- A `pull-request-number` that is not one (`0`, `#12`, a number with a leading
  zero, digits of another script) stops the action with a message that quotes
  it, before its first request to the API — the checkout of the base, a step of
  the action, has run by then. On `pull_request` and `pull_request_target` it
  has to be the PR of the event (exit 2).
- `pull_request` instead of `pull_request_target` works for PRs from branches of
  the same repository. For PRs from forks `GITHUB_TOKEN` is read-only there by
  default — in a private or internal repository the owner can allow a write
  token for them — and a run that would write stops with a message that says so.
- To run again when the PR gets new commits, add `synchronize` to `types` of the
  `pull_request_target` workflow; the signal workflow has it from the start.
  Review requests are only ever added, never removed: as far as the record of
  the comment goes, the run on the new head asks only people new to the PR, and
  only while fewer than `top-n` are asked in all by this action.

Every case of these — a write that GitHub shows late, two runs that overlap, a
PR that changes while the action is at work — is written out in `BEHAVIOUR.md`.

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

<!-- pr-reviewer-recommender run: 12345678901.1 -->
<!-- pr-reviewer-recommender requested: -->
```

The line outside the fold reports on the review requests, so it varies: who
was requested (`Reviews requested from @alice and @bob.`), who was already on the
list (`Already requested: @carol.`), who has reviewed the PR already (`Already
reviewed: @dan.`), whom this action asked on an earlier run (`Asked before on this
pull request, and not asked again: @erin.`), who was left out because `top-n`
reviewers were asked in all (`Not asked, as this action asks at most 3 reviewers
per pull request: @frank.`), who could not be (`Could not request a review
from @grace (…); add @grace in the Reviewers box.`), and for whom it is not known
whether the request reached GitHub (`It is not known whether the review request
for @henry reached GitHub (…); add @henry in the Reviewers box.`), and why none
was requested on a run that had people to name ("No review was requested on
this run: the reviewers above were chosen for `main`, and the pull request
targets `release/2.0` (see the note above). Add them in the Reviewers box if
they fit the change."). When the top candidate has fewer than five commits and
reviews in the touched modules, the table is preceded by a "Low confidence"
note.

The last line is an HTML comment, which GitHub does not show. It is what tells
the comment of this action from any other, and it keeps what no API keeps: the
reviewers this action asked on the PR — here none. On a comment written in a job
of GitHub Actions, the line before it names the run and the attempt of the job
that wrote the comment (`GITHUB_RUN_ID` and `GITHUB_RUN_ATTEMPT`); a request
that could not be confirmed is set apart after `; unconfirmed:`. Both lines, and
every form they take, are written out in `BEHAVIOUR.md`.

## Local usage

```bash
# recommend for a file list against a local clone (commit signals only)
python3 -m reviewer_recommender.cli --repo /path/to/clone \
    --files "java/tsfile/src/main/java/org/apache/tsfile/X.java,java/common/Y.java"

# backtest against merged PRs: history cut off at each PR's opening, but for
# four things ("Backtest results" above). Needs gh auth and an up-to-date clone
python3 scripts/backtest.py --owner apache --name iotdb --repo /path/to/iotdb \
    --scan-prs 200 --max-prs 100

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
- `.github/workflows/ci.yml` — the CI of this repository: the tests on Linux, on
  every pull request and on every push to `main`
- `workflow-example.yml` — the workflow file for `pull_request_target`, ready to copy
- `workflow-example-signal.yml`, `workflow-example-workflow-run.yml` — the same for `workflow_run`

The other documents:

- `BEHAVIOUR.md` — what the action does in every case, the rules of the lookup
  step of the `workflow_run` form, and what the tests cover
- `DESIGN.md` — the design and the reasoning behind it, in Chinese
- `CHANGELOG.md` — the dated record: backtests, what has run on GitHub, and the
  counts behind the statements made here
