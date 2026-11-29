# pr-reviewer-recommender

Recommend and request PR reviewers based on **which modules a PR touches**, who has
committed to those modules and who has reviewed them before. No LLM, no
per-repository configuration, and every score can be read off the repository's
history.

Backtest of 2026-11-25. For each PR, the commit history and the review records
that went into its recommendation are cut off at the moment it was opened:

| Repository | Merged PRs scored | Top-1 | Top-3 | MRR@3 |
|---|---|---|---|---|
| apache/iotdb | 99 | 23% (16–32%) | 77% (68–84%) | 0.487 |
| apache/tsfile | 51 | 57% (43–69%) | 82% (70–90%) | 0.670 |

A PR counts as a hit when someone the action recommended did review it, and
MRR@3 is the mean of 1/rank over the first three recommended — a real reviewer
ranked fourth or lower, or not at all, counts as 0. The parentheses hold 95%
Wilson intervals. Protocol and caveats: `DESIGN.md` §5 and §7.
The cut-off is by timestamps, to the second: a review submitted in that second
counts, and so does a commit made in it. Four things in it are not as of that
moment. A PR is scored on the files it has once merged, not on those it had
when it was opened, and the reviews of the other PRs are filed under those
final files as well; the PRs those reviews come from are the merged ones,
picked as such after the event, so that some were still open at the moment in
question; the map from commit authors to GitHub accounts is built once for the
whole sample, from commits up to the newest PR in it; and the sample holds only
PRs that were merged and were reviewed by someone other than their author, which
was not known when they were opened. What each of these does to the numbers was
not measured: the first and the third can move a real reviewer down the ranking
as well as up. Six things differ from the action: that map, as said; the number
of reviews waiting on each person is not part of the backtest, as it cannot be
had for a past moment; the modules and the graph of their dependencies are those
of the clone as it stands, not of the commit the PR was opened against; the
history of every PR is read from the default branch, PRs against other branches
included; the reviews come from the 200 merged PRs that were scanned, where the
action takes them from the latest 100 (with 100, tsfile's sample is 16 PRs:
`DESIGN.md` §7); and the scan that maps commit authors to accounts goes up to
20,000 commits, where the action's goes up to 3,000. The files of each PR are
as many as GitHub lists in the backtest: where it counts more than the hundred
that one GraphQL answer holds, the REST list is paged through
(`fetch_merged_prs`) and the longer of the two kept. GitHub's documentation
gives 3000 as the most that list holds, and a list still short of the count is
used as it is: a PR with files missing counts for fewer modules than it
touched. The action reads the files of the PR it is run for through the REST
list alone, and reads them again while that list is short of the count: short
on the fifth reading and not empty, it is used as it is, and the comment says
so; empty on the fifth, the run fails — where the backtest would have scored
the PR on what GraphQL listed. Going by
dates has one limit: a commit that reached the base branch by a merge, on a
branch that was not rewritten since, counts from the day it was written, which
is before the day it became visible in that branch; a commit squashed or
rebased on merge counts from the merge.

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
is opened, marked ready for review, given a new commit or opened again after being
closed — one with a merge conflict starts no `pull_request` workflow at all — and
does nothing. Its
definition is taken from the PR, so the PR that triggers it may have changed the
file. It therefore gets nothing to work with — no permission, no checkout — and
its only purpose is to complete. As far as the listener goes, a PR that changes
the file can only do without a recommendation: the listener takes from the run
the fact that it happened and two IDs — the run's number and its head commit —
and reads everything else through the API. What the run itself may do with the
token it gets is another matter, and the next paragraph's.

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
          # repository is not named — its fork is gone — may be the one's: it
          # is counted, and not taken for it. One candidate, with the head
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
          # closed since, it may well be the one. One put before the run by its
          # closing time is one only with the head commit of the run now: were
          # it the one, it was open when the run was created and was closed
          # right after, before anything was pushed. Were every one closed on a
          # branch before a run a rival, nothing would be written to on a branch
          # used before. Where there are two candidates or more, or the one
          # candidate that would be written to, a rival makes it that there may
          # be two, and nothing is written. Alone, a rival is no candidate: as
          # like a later pull request on a branch brought back to the run's
          # commit, with the one that started the run pushed over, as the one
          # itself with the times off; nothing is written either way.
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
          # are "not necessarily" the one that started it. Of the latest 60
          # runs of pull request events in each of two repositories
          # (2026-11-27), every one from a fork, none listed any. Not the search for the
          # head commit: it left a pull request from a fork out now and then —
          # of twelve closed ones looked at on 2026-11-26, one; of twelve in
          # each of two repositories a day later, none — and one left out is
          # one candidate the fewer. Nor, as far as seen, is one whose fork is
          # gone since: of twenty-four such, every one closed, looked for by
          # their head in two repositories (2026-11-27), none was on the
          # listing. Were the one that started the run gone from the list,
          # another on that branch is taken for it, and written to.
          # Asked once: none found is the usual answer once the author pushed
          # again — the head has moved on, and that push starts a run of its
          # own — and a listing that failed fails this step, for it must not
          # read as "no pull request". A page that is not a list fails it the
          # same way: read as an empty one, it would end the listing there.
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
  `workflow_run.pull_requests`, is empty as well. Nor does the run say, asked
  about by its number: what it lists are the PRs that are open with its head
  commit or its branch, which GitHub's description of the field says are "not
  necessarily" the one that started it, and of the latest 60 runs of
  `pull_request` events in each of the two repositories (2026-11-27), every
  one from a fork, none listed any. What it lists for a PR from a branch of the
  repository itself was not looked at. So the lookup works the same for PRs from forks and for
  the others: it asks for the PRs, open, closed and merged alike, whose head
  is the branch the run was on in the repository the run's head is in, and
  goes through them, as a PR may have been closed while the run waited. The
  list is GitHub's own, not a search index, and is read page by page. On
  2026-11-27 it had all 60 PRs tried in each of the two repositories, in under
  three seconds each, those whose head branch is gone since included. A PR
  whose fork is gone is not on it: of 24 such, looked for the same day, none
  was. The search for the head commit had the 60 that day as well; the day
  before, it had left out one of twelve closed PRs from forks of apache/iotdb.
- A PR may have started the run when its head branch is the branch the run was
  on — the same branch in another repository is another PR's — and when it was
  open at the time: opened no later than the run was created, and open now or
  closed after the run was created. Every PR on that branch that was open at
  the time counts as a candidate, whatever head it has now: the one that
  started the run may have been pushed to, or closed, while the run waited,
  and a PR that has the run's head commit now may have had another when the
  run was created. One whose head repository is not named — its fork is gone —
  is counted too, and never taken for the one: it may be in another
  repository.
- One such PR, with the head commit of the run, and no rival (two items
  down): that is the one. More than one — a branch sent to two base branches —
  and nothing tells which of them started the run, so none is written to,
  whatever head each has now. One closed since the run was created, and no
  other: that one, closed or merged in the meantime, and nothing is written.
  None with the head commit of the run — as a rule the one that started it has
  been pushed to since: nothing.
- What does not change, once the run exists: whether more than one PR was open
  on that branch when the run was created. It goes by when each was opened and
  by when, if ever, it was closed, against when the run was created — not by
  the head it has now. A branch sent to two base branches, whose PR that
  started the run is then pushed to, closed, and put back to the run's commit:
  the other PR has the run's head commit and is open, and is not written to.
  The head commit each has now does not tell the two apart; when they were
  open does. So nothing is written to either, whatever is pushed or closed
  after the run was created — save for a listing that comes back short, and
  for a PR that is pushed to and closed before the run was created ("What
  this form does not cover"). A PR opened in the very second in which the run
  was created, and one opened later, are the next item's.
- The times are not trusted altogether. They come from two APIs, the listing
  of the PRs and the run, each to the second, and the PR that started the run
  may be put on the wrong side of the run's creation: opened a moment before
  the run was created, it is put after; closed a moment after, it is put
  before. Left out then, the one candidate left may be another, which is
  written to. So a PR left out by its times is kept as a rival. One put after
  the run by its opening time is one whatever its state and its head now:
  closed since, it may well be the one. One put before the run by its closing
  time is one only with the head commit of the run now: were it the one, it
  was open when the run was created and was closed right after, before
  anything was pushed. Were every PR ever closed on a branch a rival, nothing
  would be written to on a branch that had been used before. With two or more
  candidates, or with the one candidate that would be written to, a rival
  makes the answer "there may be two", and nothing is written. Alone, a rival
  is no candidate: as like a later PR on a branch brought back to the run's
  commit, with the one that started the run pushed over since, as the one
  itself with the times off — nothing is written either way. In the answer
  "there may be two", the PRs named are all the candidates and rivals, and
  those of them with the run's head commit are named after.
- A PR met twice in the listing counts once. Its pages are asked for one after
  the other, and a PR opened in the meantime moves them on by one, so that the
  last of one page is the first of the next. Counted twice, the one that
  started the run would be two, and nothing written. Met twice and said two
  ways — pushed to, or closed, between the two pages —, the step fails, and
  says both lines: either may be the one that keeps a PR from being written
  to, or lets it be.
- What the lookup hands on is a number, or nothing. What it found comes in one
  of five shapes, each spelled out: `number:<n>`; `several:<n,n>:<n,n>`, those
  that may have started the run, rivals included, then those of them with the
  run's head commit; `closed:<n>`; `unknown:<n>`, where the one PR that may
  have started the run does not say which repository its head is in, its fork
  being gone; and `none:<count>`, the count being how many PRs the listing
  gave, a PR met twice counted once. Anything else fails the job, so does a
  listing that fails — a page of it included —, a page that is not a list, and
  a line of the answer that is not as expected. Every line is checked before
  anything is made of it: a number, `open` or `closed`, `yes` or `no`, a commit
  SHA, a branch name as git allows one, times in one form, a closing time no
  earlier than the opening, and a repository named by an owner and a name, each
  of the characters they are made of, or not named at all; and each field has
  to be a string or absent, as the API gives it — written out instead, a number
  or an object would pass for a name — with no control character in it, which
  would end a line or pass for the separator between fields. A branch name
  with a blank at its end, taken as it came, would put a PR on another branch
  than the run's, and leave it out. Each time has to be one there is, as well: the month, the day,
  and the hour, the minute and the second each within its range. Times are
  told apart digit by digit, so a time that is no time would pass for one
  later than every other — a PR opened at it for one opened after every run —
  and the time the run was created is asked the same. A line not understood
  would else pass for another PR's or for nobody's. A failure must not read as
  "no PR", which would skip the recommendation and leave a green run — nor may
  one PR drop out of the count and leave another to be written to.
- No PR with the run's head commit is the usual case of the author having
  pushed again in the meantime. Nothing happens on that run when the push is
  before the lookup: the push starts a run of its own, and that one
  recommends. After the lookup the run goes on to the PR, whose files it reads
  as they are by then — the pushed ones; the run of the push follows and
  updates the comment. The listing is asked for once.
- The first job passes one thing on, the number it found, and the job with the
  write token starts only when there is one.
- Runs of one PR take turns (`concurrency`, keyed by that number), so that two
  that follow each other closely — a draft marked ready for review as soon as it
  is opened — do not both find no comment of theirs yet and each post one. Should
  two still overlap, the next run leaves one comment of this action: it edits
  the newest and deletes the earlier ones, a delete that fails only reported.
- Drafts are left alone by the action, which reads the flag from the PR. A signal
  workflow has no trustworthy flag to offer. So is a PR that is closed by the
  time the action gets to it: the lookup already passes nothing on for one
  closed after the run was created, and the action reads the PR again before
  its first write, before each review request that follows a first, and once
  more before its comment ("Behaviour").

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
- Two PRs on the same branch — a branch sent to two base branches — that were
  both open when the run was created, or one of which was closed after it:
  neither is written to, as nothing tells which of them started the run,
  whatever head each has now. They stay that way while both are open: a push
  moves both, as they share the branch. One closed before the run was created
  did not start it: it is not counted, unless it has the run's head commit
  now, and then it keeps the run from writing to another PR on the branch
  ("The times are not trusted altogether"). One that was closed when the run was
  created and has been opened again since counts as open at the time: that can
  cost a run its recommendation, and cannot have the wrong PR written to.
- A PR whose signal run waits for an approval, as runs of PRs from forks can and,
  in an ASF repository, by default do for anyone who is not a committer: the
  recommendation waits with it.
- A PR that the listing has only after the lookup came and went. The listing is
  asked for once: the run ends with a note and no recommendation, and only a
  later event brings one. That the listing lags was not seen: on 2026-11-26
  each of seven PRs just opened in four busy public repositories was in the
  list of the newest open PRs when checked 7 to 32 seconds after it was opened,
  as it was in the search. The listing by head was not watched that way.
- The author of a PR can open a second one from the same branch, to another base
  branch, and from then on keep both from being recommended for: every run of
  that branch has two PRs to choose from and writes to neither, until one of
  them is closed, the branch is pushed to, and the run of that push comes —
  until then the one closed is at the run's head commit still, and counts as
  a rival. It costs a recommendation and nothing else. Only the author can, or
  someone who can push to the PR's repository: a PR from another repository is
  never a candidate, nor a rival.
- A PR opened after the run was created did not exist to start it: it is not a
  candidate, but a rival (see above), open or closed, whatever head it has
  now. The rule costs a run its recommendation where the PR that started it
  is the one candidate that would be written to, and it was weighed against
  that on the PRs of the two repositories, the newest 1,000 of each
  (2026-11-27, read-only): 39 head branches that two or more PRs share, with
  97 PRs on them — 36 branches and 90 PRs in apache/tsfile, 9 of them closed
  within a minute of being opened, and 3 branches and 7 PRs in apache/iotdb.
  Every one of those PRs was taken for the one that started a run, at the head
  it has now; the run was put 0, 1, 5 and 60 seconds after its opening, as a
  run is made a moment after its event, and 1, 5 and 60 seconds before, which
  is the times being off; and the listing was taken 10 seconds, a minute, an
  hour and long after: 28 settings, 2,520 cases in apache/tsfile and 196 in
  apache/iotdb. A case comes out one of five ways: written to the PR that
  started the run; written to another; nothing written where that PR was
  alone on its branch and open, a recommendation lost; nothing written where
  it was closed by then, as it should be; and nothing written where another
  was open on the branch too, which nothing tells apart. On each the rule itself was run, the lookup's code as it is in the
  file, and what it would have written to was set against the PR the run was
  taken to start from. With no rivals, of the 90 PRs of apache/tsfile another
  PR would have been written to for two at each setting where the run is put
  before its PR by the times — one, on a listing that comes long after — and
  for one where it is 60 seconds late; with a rival only for a PR opened
  after the run, for none where the run is put before its PR and for one
  where it is 60 seconds late; with the rule as it is, for none in any
  setting. It is not free: at each of the sixteen settings where the run
  comes after its PR or in the same second — four delays, four readings of the
  listing — it leaves one PR of the 90 without a recommendation, a PR alone on
  its branch and open, which a rival keeps it from. Counting every PR closed
  before the run as a rival, whatever its head, would leave 3 to 49 of them at
  each of those settings: written to the right PR, of the 2,520 cases, 392 in
  place of 876. Of the 7 of
  apache/iotdb no rule wrote to a wrong PR, and where the times are right only
  counting every closed PR as a rival left any out: written to the right PR,
  of the 196 cases, 36 in place of 84. Where the
  run is put before its PR by its times, that PR is left out: nothing is
  written to, and the run ends with a note. `DESIGN.md` §11 has the numbers,
  and the two PRs each kind of rival is about. What is written in a wrong
  case would be right for the PR written to — the action reads its files and
  asks for reviewers for them — and the PR that started the run would get
  none from that run.
- What is left altogether is two cases. The first: a PR that started the run,
  was pushed to and was closed, all before the run was created — a run made
  late — while another PR sits open on the branch at the run's commit. Closed
  before the run by its time and at another head now, the first is neither a
  candidate nor a rival, and the other is written to. The PR that started the
  run is owed nothing, being closed. The other is open at the run's commit,
  which a run of its own comes for as well — for its opening, or for the push
  of that commit — and the two recommend for the same files, the PR's base
  branch being neither changed nor rewritten in between: one comment, edited
  in place, and nobody asked twice. Not always the same people: the
  other's own run may have ended without writing, on a listing it could not
  settle — those asked on it then get a notification that its own run did not
  send — and two runs read the rest of what a recommendation is made of — the
  reviews waiting elsewhere, the merged PRs — at different moments. The rule
  above is not made stricter for it.
  In the replay, every closed PR was taken for one that started a run at the
  commit another PR on its branch has now — for each such PR whose commit is
  not its own now — with the run made 1, 5 or 60 seconds after it was closed,
  and the listing read at the four moments above: another PR was written to
  in none of the 3,060 cases; with the run made an hour after it, in 5 of 1,020, two pairs of PRs.
  Counting every closed PR as a rival would rule those out, at the cost of
  the recommendations above. The second is a listing that comes back short.
  One way it does is known: a PR whose fork is gone is not on it. So the PR
  that started the run is not found once its fork is deleted while the run
  waits, and the run ends with a note and no recommendation. Beyond that,
  should the listing leave out the PR that started the run and list another
  on that branch, open at the time and with the run's head commit now, that
  other one is written to. What is written is right for it — the action reads its files and asks
  for reviewers for them — but it is a recommendation that no event of that PR
  asked for, and the PR that started the run gets none from that run. For it
  to happen, two PRs have to be open on one branch and the listing has to
  miss one of them. That the listing misses any other was not seen; none of
  the runs it was tried on had two PRs on one branch ("The lookup, read-only,
  on a laptop").

The tests compare the two files with what they should be, line by line, so that
nothing can be added to them: no permission, no expression read from the event,
no step. They run the lookup step under `bash -e` with a stand-in for `gh` that
notes down how it was called and, where jq is installed, answers for the step's
own jq filters to pick from: a run that says what it was, and runs that do not;
one PR on the branch; two or more that were open when the run was created,
whatever head each has now; one pushed to since; one closed since; one opened
after it; one whose fork is gone; ones from another branch or another
repository; none; a failed listing; a line of the answer that is not as
expected, field by field; and an answer the step has no case for. A rival is
asked for on its own conditions: one opened after the run, whatever its state
and its head now; one closed before the run, with the run's head commit and
without it, merged and not; each from another branch or another repository,
where it is none. It makes "there may be two" with the one candidate that would
be written to and with two or more candidates, and only with those: where the
one candidate is closed since, at another commit, or without a named
repository, nothing is written whatever a rival says. The two are taken from
two PRs of one repository (2026-11-27): on one branch, at one head commit, the
older one open still and the later one closed ten seconds after it was
opened. Taken as started by the later one, on a run put 60 seconds after its
opening: by its closing time that one is put before the run, and nothing is
written to the older one. Taken as started by the older one, on a run made
hours after the later one was opened and closed: nothing is written to it
either, the later one being at the head commit of the run still. A PR met
twice counts once; met twice and said two ways it fails the step, and a third
page that says a third thing of it as well. Times are read as times there are
— the last day of February by the year, the last second of a day — and a run
created at the 29th of February of a common year, at the 31st of April, at 24
o'clock, at the 60th minute or at the 60th second fails it, before the listing
is asked for. The step's own jq filters, run by jq, fail on a page that is not
a list, on a number that is not a whole one, and on a field that is neither a
string nor absent. The step is
run once more with the real `gh` against a fake API: it reads the run first and
makes the listing after, asks for the listing once, reads a listing of three
pages to the end before it names a pull request — and names none where a PR
closed since is on the last page, and counts a PR the listing has on two pages
once —, and fails when a page cannot be read, when
a page is not a list, when
the API will not answer, and on what the API says of a PR that is not as
expected. They also check that this page shows the files as they are, the
vendored form of each as its example shows it, that every `uses:` in them, the
commented-out vendored form included, names a commit — the checkout of that
form the one `action.yml` uses —, and that the action is told the PR of the
event ("Inputs").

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
  overlapped and each left one, the next run edits the newest and deletes the
  earlier ones of this action — should a delete fail, it says so in the log and
  the comment stays until a later run that writes takes it out. Which comments
  are this action's is not guessed:
  with `GITHUB_TOKEN` every workflow of a repository writes as one account, and
  that account may edit and delete the comments of every account. A comment is
  taken for this action's only when GitHub says that the account behind the
  token wrote it, it starts with the recommender's heading, and it ends with the
  line this action puts there ("What the comment looks like"). Nothing else is
  ever edited or deleted: not a comment under the same heading by another
  account, not one the same account wrote for another workflow, and not one
  left by an earlier version of this action: it has no such line, or it is under
  the heading that version used, whatever is at its end. The recommendation then
  goes up as a new comment, and the log says which one was left alone.
- A write that may have been carried out is not simply sent again. To post a
  comment and get no answer, or to be told "later": the action looks through
  the comments for the one of this run — after the last try as well — and sends
  the request again when it is not to be found. It looks once more after a
  short wait before each try that follows, as what GitHub carried out can take
  a moment to show: found at either time, the write is taken as done and not
  sent again. A comment that GitHub carried out and shows later than that is
  posted again, and once more should the second show as late: up to three
  comments of this action are on the PR then, until a later run that writes
  edits the newest and takes the older ones out. A comment found after the
  wait went up at the try before it, written on the reading of the PR made
  before that try: what changes after a comment is up is for the next run, as
  for any comment — a push starts one; a change of the base branch none, and
  the job is to be run again by hand. The comment asks for no review itself —
  the requests were sent before it, and are not sent again — and a run that
  comes for the PR finds it and edits it.
  For an edit, landed is that the comment is listed again with the text of
  this run in it. An edit none of whose three tries was confirmed, nor found
  after any of them, fails the job: no other comment is edited and no second
  one is posted, and the next run edits the first one. A try refused after one
  that got no answer settles nothing about that one — it may have landed, and
  the right to carry it out be gone since — so whether it landed is looked up
  then too: found, the write is taken as done; not found, the run fails on the
  failure that left it open. Can the comments not be read at such a moment,
  the job fails: better a red run than two comments. Before a comment is sent
  again after the wait, before another comment of this action's is edited, or
  a new one posted, after the one to be edited was found gone, and before a
  try that shows late is edited to the text of the run (below), the PR is read
  again: closed, a draft, at another head or on another branch by then, the
  recommendation is not written; where a request of the run holds a place,
  the comment that says the run stopped is, and the log says whether the try
  before may have landed all the same. A try that shows late is up, and the
  log says so: the comment that says the run stopped is written over it, or,
  where no request holds a place, it stays as it is. That reading counts as the
  others do, with who has submitted a review read first while an earlier
  run's request is not seen, or one of the run's own is not confirmed: a
  request it shows is taken in, and the comment, and the comment that says
  the run stopped, are written as it shows them. What is looked for after an
  edit is then the text sent last; after a new comment, the text of any of its
  tries, the newest where more than one shows. A try that landed may show only
  to the look after a later one: it is then the comment of the run, and is
  edited — posted once more, the comment would be up twice — to the text as the
  reading before that edit shows it: the text sent last, or one with more of the
  requests. The others, and one that shows to no look of the run, are copies of
  the comment of the run, with the record as it was, until a later run that
  writes edits the newest and takes them out. Should GitHub carry out an edit
  after one sent later — the answer to the first lost, the second sent after the
  wait — the comment has the text of the first: the run's own requests are on
  its record all the same, though one that only the reading in between confirmed
  is there as not confirmed, and so is an earlier run's request that only that
  reading showed: should either be taken off by hand with no review, a later run
  may ask again. Should GitHub carry the first out later still, after the edit
  of a later run, the comment has that first text, and the later run's requests
  are on no record, as for a run that failed before its comment. Should the
  recommendation of the run show only after the comments were listed for that
  comment, both are up — as for a comment that shows late, above — until a later
  run that writes edits the newest and takes the other out; both end with the
  record. Where no request of the run holds a place, and it saw none of an
  earlier run's that could not be confirmed, nothing more is written: a
  recommendation of the run that went up all the same stays until the next run,
  with the record as it was before. Not to be read then, the PR is not written
  to again, and the job fails. A review request is not repeated blind either, on
  the same lines (the item that begins "A review request is not repeated
  blind").
- Reviewers are requested **before** the comment is written, and the comment
  reports what actually happened. GitHub refuses a request for someone who is
  not a collaborator of the repository (HTTP 422); the comment then says who
  could not be requested. Nobody lower in the ranking takes that person's place
  on the same run, as the recommendations were made before; the person refused
  is on no record, so a later run may ask others, those who rank into the top
  `top-n` by then. Should a later reading of the run show the person on the PR's
  list all the same — added by hand — or among those who have reviewed, the
  comment says that instead (`Already requested`, `Already reviewed`), not to
  add them by hand: added, a reviewer would be told once more of a PR they have
  reviewed. The log keeps the refusal. Who has submitted a review is not read
  again for a refusal alone: one refused last, who reviews in the moment before
  the comment, is still asked to be added.
- A review request is not repeated blind either. To ask for a reviewer and get no
  answer, or to be told "later": the action reads the PR's list of requested
  reviewers — after the last try as well, once more after a short wait before
  each try that follows, and after a try that is refused when an earlier one
  got no answer. Before that try is sent the PR itself is read again as well:
  closed, a draft again, pushed over, or made to target another branch in
  those seconds, no more is requested on this run and the recommendation is
  not posted (the item that begins "A request takes time"). That reading has
  the PR's list of requested reviewers too: the person on it, the request
  counts as made, and is not sent again. Requests seen on it since — of an
  earlier run, say, that could not confirm them, or a review since by one of
  those, read first while any is not seen — may by then take the `top-n`
  places: the request is then not sent again, and holds its place as one not
  known to have landed, for it may have. On the list, the request
  counts as made, and the log says that the
  answer did not confirm it. Not on it, the reviews are read before the
  request is sent again: GitHub takes a reviewer off the list as soon as they
  submit one, so one who reviewed in the meantime is off it though the request
  reached them, and asked again they would be told once more of a PR they have
  reviewed. One who has submitted a review — by those reviews, or by the ones
  read with the PR right before the try — is taken for reviewed, and not asked
  again. It is not said whether the request reached them: they are off the list
  for having reviewed, not for not having been asked. So, asked on this run,
  they hold a place like a request not known to have landed, and are set apart
  in the comment in the same way (next item).
  Neither, the action asks again, up to three times in all. Neither the last
  time either, it is not known whether the request reached GitHub: it may
  have, with the answer gone astray. The comment then neither claims the
  request nor calls it a failure. It says so and asks for the person to be
  added by hand, and the person holds a place towards `top-n`, set apart in
  the last line of the comment ("What the comment looks like"), so that no one
  else is asked in it. So it is when a later try is refused and the person is
  found on neither list: the one before it may have landed, and the request
  is one not known to have landed. The next run reads what became of the
  request: is the person on the PR's list of requested reviewers by then — as
  read before the files or at any later reading of the PR in that run,
  whoever put them there — or among those who have submitted a
  review, they count as asked from then on: one of the `top-n`, for good.
  Neither, and the place is theirs no longer: they are asked for like any other
  candidate, should they still rank high enough. That is done on a run with
  `request-reviewers: false` as well, or the reminder would be gone once the
  comment was updated, and on a dry run — not on a run that finds no files or
  nobody to recommend, which ends before it. Found neither and not asked again,
  the request stays on the record of the run as not confirmed all the same: it
  holds no place there, and a later run settles it by what it reads, for a
  review given after the last reading of the run shows only to a later one. What
  this costs: a request never seen stays on the record, so every later run reads
  the reviews for it, and one who is added by hand much later and then reviews
  takes the place as asked by the action; and a request that never reached
  GitHub keeps its place until a next run, and the `pull_request_target` example
  runs on no push, so there may be none — hence the reminder. A request that
  shows on the list at none of the next run's readings of the PR is not caught,
  and that run may ask for one reviewer more; one that shows at any of them —
  the first, one between its requests, one before a request sent again, the
  looks at the PR's list and at the reviews that tell whether a request whose
  answer went astray landed, the one before its comment, one before the comment
  is sent again or written in place of one gone, or the one that finds the PR
  changed — holds its place from then on. A request this run sends the same
  reviewer and GitHub refuses settles that request only: the earlier one may
  show yet, and the comment then says what is to be seen of them, not to add
  them by hand (as for any refusal, previous item). Should either list not be
  readable at such a moment, the job fails before the comment is posted: the
  comment would have to call the request made or not made without knowing which
  it was. A run that fails this way has posted no comment, so nothing it asked
  for is on a record; the log names those it asked for and those whose request
  it could not confirm, and the next run finds the former on the PR's list, or
  goes by that list for the latter.
- Each reviewer is asked once per PR by this action, and at most `top-n`
  reviewers in all. Passed over, and named in the comment: who is on the PR's
  list of reviewers already, whoever put them there; who has submitted a review
  on it — GitHub takes a reviewer off that list as soon as they submit, so going
  by the list alone would have them asked again on the next push (a review of
  any kind counts once it is submitted, a comment-only one as well; one still
  being written does not); and whom this
  action asked on an earlier run, which it knows from the last line of its
  comment. The first two hold no place towards `top-n` — the second save for
  one whom this action asked for on that same run, the answer not confirming
  it (previous item) — the third does, and so does a request this action could
  not confirm.
  That line is the only record: delete the comment, and they may be
  asked once more. The same goes for a run that asked for reviewers and then
  failed before its comment was up: the next run finds them on the PR's list,
  and they do not count towards `top-n` then, so a PR can come to have more
  than `top-n` reviewers asked for by this action, one more for each person
  such a run asked. A run that stops because the PR changed is not such a
  run: it posts the record (next item). A request of this run that it could
  not confirm, and that a later reading of the PR in the same run shows on
  its list, is taken as made, and the comment says so; one that a later
  reading shows among those who have submitted a review is taken as reviewed —
  not to be added by hand, which would tell them once more of a PR they have
  reviewed — and holds its place as one not known to have reached them before
  they reviewed. The other way round, a reviewer whose request could not be
  confirmed holds a place on the run that asked, landed or not; a later run
  holds it only where it sees the request or a review (previous item), and may
  ask them once more where it finds nothing left of the request.
- A request takes time, and gh waits before it sends a failed one again. So
  once a request was sent, before each reviewer that follows — asked for or
  not — who has submitted a review is read again, and then the PR: that is
  the last reading before the request. The PR is read once more before a
  request that is sent again after a wait, and once more before the comment,
  which reports on the requests: a run that asked for nobody reads nothing
  more there. Where an earlier run's request is still not to be seen, or a
  request of the run is not confirmed, who has submitted a review is read
  again first: a review takes the reviewer off the list, and one whose
  request is not confirmed and who has reviewed since is not to be added by
  hand. Closed, or a draft again, by then: the run ends
  there, with nothing more requested and no recommendation, and exit 0 — as
  for a PR found closed at the start. At another head, or made to target
  another branch: the same, and exit 1, with a message that says what
  changed. The reviewers were chosen for the PR as it was read, and a request
  cannot be taken back. In place of the recommendation, a comment is posted
  that says the run stopped, names those asked for on it — without an @: the
  request told them — and those whose request it could not confirm, and ends
  with the record: without it, the next run would not count their places, and
  could ask `top-n` more. That record has what the readings showed up to the
  stop, the one that found the change included: an earlier run's request seen
  by then — its reviewer on the PR's list, or among those who have reviewed —
  keeps its place. Where no request of the run holds a place (each was refused),
  nothing is posted — unless the run saw an earlier run's request that it could
  not confirm: the comment that says the run stopped is posted then, its record
  with that request as made, so that its place stays held should the request be
  taken off later. So it is for a PR found closed, or a draft again, once its
  files were scored, before any request ("A PR that is not open any more"). A
  push starts a run of its own, which recommends for the new head, and edits
  that comment in place. With the `concurrency` block of the examples, that run
  waits for this one to end. Without it, it may write first: so the comments are
  listed again before that comment is written, and one of this action's that
  another run wrote to since this run listed them is not written over: the log
  names those asked instead. A comment listed then is another run's once its
  text is not what it was then, nor one this run wrote, whatever it is now. One
  new since is another run's but for three kinds, which are written over, with
  or without the `concurrency` block: one with a text of the run's own, its
  recommendation that shows late; one with the text of one listed then, a copy
  of it that shows late; and one that names the run of one listed then, whatever
  its text (the line before the record, "What the comment looks like"): a try of
  that run's comment that shows late — the run sent it again with what a reading
  in between showed, and the try before the last shows only by then. What the
  records of the last two hold that the run's own does not is carried over into
  the comment that says it stopped: a request one has as made holds its place as
  made; one it has as not confirmed goes on the record as such, as an earlier
  run's request that the run could not settle does ("A review request is not
  repeated blind"), and a later run holds its place only where it sees the
  request or a review — or as made, where a reading of the run showed the
  request or a review: the run saw it land. Taken for another run's, and not
  written over, are three more kinds that are not: a late copy, with another
  text, of a comment that names no run — written by the action run outside
  GitHub Actions, or by a version before it named one —, told by its text alone;
  a late try of a run none of whose comments showed to the listing at the start;
  and a comment listed then that its own run wrote to after that (an edit GitHub
  carried out late). The places of the run that stopped are then on no record,
  as for a run that failed before its comment. The other way
  round, two runs outside GitHub Actions at once can write the very same
  text, and the comment of one is taken for a copy of the other's, and
  written over. Without the `concurrency` block, a run whose comment was
  listed then may be at work still: a comment it posts since is taken for a
  late try, and written over; one it edits since is not. That is looked at once,
  before the first try: a try sent again after a wait can still write over the
  other run's comment — the look after a try that got no answer may even show
  that comment, and the try after it writes over it all the same — and a run of
  the new head that lists the comments before that comment is up and writes
  after it leaves the places of the run that stopped on no record, as for a run
  that failed before its comment. A change of the base branch starts none: the
  job is to be run again by hand. The tip of the base branch is not compared at
  these readings: on a
  busy branch it moves every few minutes, and stopped for every move a run
  would fail as a rule. Should the PR not be readable at such a moment, the
  job fails, before anything more is requested or posted — before a request
  that was to be sent again as well: the log then says that it is not known
  whether the try before landed, and the next run goes by the PR's list for
  that person.
- A comment that cannot be posted fails the job (exit 1) rather than letting a
  run pass that posted nothing. When reviewers were asked for on that run, the
  log names them, and those whose request it could not confirm. Of the record it
  says what it knows. Every try refused by GitHub, and none before them left
  open whether it landed: the comment is known not to be up, and those asked for
  are on no record until the next run finds them on the PR's list. An answer
  gone astray — or a try refused after one that got no answer, which may have
  landed all the same: it is not known whether the comment is up, nor whether
  there is a record. Where the try was an edit, it may show only after the next
  run has listed the comments, and that run writes its comment over it with what
  it listed. With the `concurrency` block the runs do not overlap, and a run
  ends well only once its edit is confirmed or found: it takes a run that failed
  so, or a listing older than an edit GitHub confirmed. Shown to a look the next
  run makes after an edit of its own failed, it is written over all the same.
  What only that edit had is lost then: a request it had as made that the text
  listed had as not confirmed stays on the record as not confirmed, held only
  where a run sees the request or a review; one the text listed did not have is
  on no record, as for a run that failed before its comment ("Each reviewer is
  asked once"): not asked again while on the PR's list or among the reviewers,
  and its place free for another, one place for each request lost so; one taken
  off the list by hand with no review may be asked again. Should the comment of
  this action be gone since it was listed, the action edits an earlier one of
  its own, and posts a new one only when none is left.
- Bots are recognised by their GitHub account type; the account name is only a
  fallback.
- Drafts get nothing. The action reads the flag from the PR itself, so it does not
  depend on the trigger; on `pull_request_target` the example workflow also skips
  them earlier, which saves a job.
- A PR that is not open any more when the action gets to it gets nothing either.
  The action reads the PR as it is then, not as it was when the run started;
  under `workflow_run` a run can wait a long time for its turn. It reads the PR
  again after its files were read and scored, which takes a while: closed, or a
  draft again, by then, nothing is written — but for the comment that says the
  run stopped, where those readings showed a request that an earlier run could
  not confirm: its record has the request as made, as after a stop between
  requests ("A request takes time"). Who has submitted a review is read for it
  then where the last pass over the files found nobody to recommend, and so did
  not read it. Where no pass so far listed any files, the comments were not read
  either: nothing is written, and the record stays as it was, with such a
  request as not confirmed. With a new head by then, the files of that head are
  read and scored instead, and the same for another base branch or for a move of
  the base branch's tip — a PR stacked on another, with the one below merged
  meanwhile, is another diff. Each reading of the PR is one request to the API,
  which answers for the PR and for where the branch it targets is at: asked in
  two requests, the PR would have the time between them to change behind a
  reading that is none the wiser. That is what one request saves; GitHub does
  not say that the fields of one answer are of one moment. Nothing is required
  of the branch of a PR that is not open: it may be gone since — deleted after
  the PR was merged — and GitHub then says nothing of it, not even its name. For
  an open one, a branch that cannot be read — gone, or its tip come back as no
  commit SHA — fails the job (exit 1) there and then: it is named where an
  earlier reading of this run heard its name, and on a first reading, where
  GitHub's answer is the same were the branch not to be read with the token, the
  message says that it is one or the other. A request that fails in a way `gh`
  retries — no answer, a 5xx, a rate limit — is tried up to three times in all,
  with a wait before each try that follows; an answer with an error in it is not
  tried again, as it would come the same. The PR is read twice in a run that
  requests no reviewer: at the start, and after its files — the last reading
  before the comment. It is read once more with each further reading of its
  files and, where reviewers are requested, before each request that follows a
  first and once more before the comment ("A request takes time"). A PR with no
  files costs the readings of the PR and of its files and nothing more: the
  commit history, the review records, the load and the comments are read only
  once files have been seen. The files are read at most five times. Should the
  PR have changed under the fifth reading, nothing is written and the job fails
  (exit 1) instead of passing: no run is sure to come for the last change, so a
  green run would be the last word on the PR. The message says at how many of
  the five it changed. A reading that comes to nothing — no files, or nobody to
  recommend — does not end the run there: the PR is read again in the same way,
  and a new head is read and scored. A list of the files shorter than GitHub's
  count of them — empty, or not; the count is the larger of the two readings of
  the PR, before the list and after it, for one made while GitHub was still
  working the diff out may say 0, and where both say 0, the count an earlier
  reading gave for the same head and the same tip of the branch, which 0 does
  not undo — is not the list of the PR's files, and is read again the same way,
  short of the most GitHub lists (3000, its documentation says). Empty at the
  fifth reading as well, the job fails (exit 1), nothing written. Short of the
  count at the fifth, the files listed are scored, and the comment says how many
  of how many they are, as it does for a PR with more files than GitHub lists. A
  push in the moment between the last reading of the PR and the write is not
  caught, nor a move of the tip between its last reading and the write. Who has
  submitted a review is read — where there is anybody to recommend, and
  `request-reviewers` is on or an earlier run left a request unconfirmed — after
  the files and before the PR is read again, once more with each further
  reading: a review submitted while the files were read takes the reviewer off
  the PR's list of requested reviewers, so going by the list alone would have
  them asked for the review they just gave, and read before the files, it would
  be missed. A reviewer seen on that list at any reading of the PR in the run is
  taken as on it, so one whose request was taken off in between is not asked for
  again either. With `request-reviewers: false` it is read only when an earlier
  run left a request unconfirmed, to tell whether it landed.
- Under `workflow_run` the action reads the default branch, whatever branch the PR
  targets. When the two differ, the comment says so above the table: "Based on
  `main`, not on `release/2.0`, the branch this PR targets: the modules and the
  commit history are those of `main`. The review records are those of the whole
  repository."
- A `pull-request-number` that is not one (`0`, `#12`, a number with a leading
  zero, digits of another script) stops the action with a message that quotes it,
  before its first request to the API — the checkout of the base, a step of the
  action, has run by then. So does one that is not the PR of the event on
  `pull_request` and `pull_request_target` (exit 2): the commit on disk is the
  base of that PR as the event had it, and another number would be scored
  against another's branch.
- `pull_request` instead of `pull_request_target` works only for PRs from branches
  of the same repository. For PRs from forks `GITHUB_TOKEN` is read-only there, and
  the action stops with a message that says so.
- To run again when the PR gets new commits, add `synchronize` to `types` of the
  `pull_request_target` workflow. The signal workflow has it from the start:
  only an event starts a run, and a run recommends for the files the PR has when
  the action reads it. A run whose head was pushed over before its lookup finds
  no PR with that head commit and ends with a note; the run of the push
  recommends. Pushed over after, it names the PR and recommends for the files
  the PR has by then, the new head's; the run of that push follows and updates
  the comment. Both run on `reopened` as well: a PR closed and opened again is
  taken as one just opened: nothing for a draft. Neither runs on `edited`, which
  fires for every change to the title and the description as well; so when the
  PR is made to target another branch, nothing runs for that alone. Under
  `workflow_run` the next commit brings a recommendation, as on any push; it
  reads the default branch, as every run of that form does. With the
  `pull_request_target` example, which runs on no push, the next run is a re-run
  of the job. A re-run is documented to keep the commit and the ref it was
  started with; that it keeps the rest of the event too was not tried. If it
  does, the action is given the base commit of the branch the PR targeted then.
  It reads the PR's files as they are by then, which are the ones against the
  new base, but finds the modules and the commit history in the old branch. On
  such a run it requests no reviewer, under `pull_request` and
  `pull_request_target` alike: the people chosen for a branch the PR no longer
  targets are not those a run on the new one would choose, and a request cannot
  be taken back. The comment is posted all the same, names them, and says which
  branch was read and that no review was requested; they can be added in the
  Reviewers box. With `synchronize` added, the next commit brings a run started
  with the new base, which requests as usual. Review requests are only ever
  added, never removed, and the reviews a PR is already waiting on do not count
  towards the workload of the people requested on it: a re-run does not demote
  them and request other people on top of them. Whoever was asked before is not
  asked again, so the run on the new head asks only people new to the PR, and
  only while fewer than `top-n` were asked in all.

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
reviewers this action asked on the PR — here none. The line before it is one
too, on a comment written in a job of GitHub Actions: the run and the attempt
of that job (`GITHUB_RUN_ID` and `GITHUB_RUN_ATTEMPT`, which GitHub sets in
every job). The text of one run's comment can differ from one try to the next,
and without that line two runs could write the same text: a run that stops
goes by it to tell a try of an earlier run's comment that shows late from a
comment another run wrote since ("Behaviour"). Run outside GitHub Actions, the
action writes no such line. The line is a hint, not a proof: other workflows
that write with the same token write as the same account, and two invocations
of the action in one attempt of a workflow run name the same run. A request that
could not be confirmed is set apart after `; unconfirmed:`, as in
`<!-- pr-reviewer-recommender requested: alice,bob; unconfirmed: henry -->`: it
holds a place towards `top-n` on the run that asked, and is not claimed as made
("Behaviour"). So is an earlier run's request that could not be confirmed and
that no reading of the run showed: it holds no place on the run, and stays on
the record for a later run to settle by what it sees. One who has reviewed the
PR is set apart there too, where this action asked for them on that run and
cannot say whether the request reached them: the next run finds them among the
reviewers, and their place stays theirs as asked.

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
only, by a search for the head commit; the one above reads the run first, goes
through the closed PRs as well, and tells a PR closed since the run was created
from one pushed over.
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

**The action on `workflow_run`, in the vendored form, at `af4c357`**
(2026-11-27). The copy of the action in a test branch of the fork had the
same files as that commit. The signal was the file above, without
`reopened`. The listener was the `find` job as above, its lines read apart by
tabs then, then the two steps it has commented out — the checkout and the
local action — set to the dry run, and a separate step that tried, against
the real API, the two functions of the action that tell its own comments and
that post one. The listener ran fourteen times:

- The action ran on `workflow_run`, eight times. The event has no PR, so
  the `ref` the action gives its checkout is empty: what was checked out
  was the tip of the default branch, not the head of the PR. The number
  the action was given was the one the lookup found, each time, and
  `BASE_REF` was the name of the default branch, not the branch the PR
  targets. Five runs printed a recommendation; three found a draft.
- The lookup gave each of its four answers. It named the PR eight times,
  once while another open PR had the same head commit on a branch of its
  own: it named the one on the branch of the run. It said `none` twice,
  both times with the search listing a PR whose head was no longer the
  run's. It said `several` three times — for two PRs opened from one
  branch, and for a third closed after the run was made next to one that
  shares its head — and `closed` once, for a PR closed after the run was
  made. On those six runs the second job was skipped and nothing was
  written.
- A PR opened as a draft and marked ready at once started the listener
  twice, once per signal. The two second jobs ran one after the other,
  both after the PR was ready, and both printed a recommendation. With the
  dry run off the second one reads the record the first left behind and
  asks nobody twice; that part is covered by the tests, as this was the
  dry run.
- For a PR against a branch that has the signal file and not the
  listener, the listener on the default branch found it and, once it was
  ready, printed a recommendation with the line that names the branch it
  read.
- On the same test branch the `pull_request_target` example in the
  vendored form, three times, checked out the base commit of the PR, a
  conflicting PR included, and was given the number by the event.
- The write check passed its 12 checks on each of the eight runs. Two
  comments written with the token, one under the title of this action and
  one under the title of an earlier version, neither with the record line,
  were not counted as this action's. A new comment was posted, then edited
  in place; the two others were left as they were. None of the comments
  named anybody.

The default branch of the fork was back to what it was within fifteen
minutes; the test branches are deleted and the nine test PRs are closed,
with no comment and no review request on them.

**The action on `workflow_run`, as a remote action, at `a4c8dbb`**
(2026-11-29). The listener and the `pull_request_target` example, on a test
branch of the fork made its default branch for 18 minutes, named the action by
that commit, and GitHub fetched it from this repository. The workflow files
were the examples, the action steps set to the dry run, with the write check
after the listener's as before. The signal ran 18 times, the listener 18 times
(one of them a run made again), the `pull_request_target` example 6 times:

- The lookup named the PR 10 times. It said `several` 6 times: for two open PRs
  with one head, three times; for three, one of them closed before the run on
  that head and one opened three seconds before the run was made and closed
  after it, once; and twice once a PR was opened at the head of an open one: in
  its own run, and in an earlier run of that head made again after it was
  opened, where it is a rival. It met no PR whose head repository is not named,
  and no PR listed twice. It said `none` once, for a head that a second push had
  replaced, and `closed` once. The second job ran where the PR was named, and
  was skipped the other 8 times.
- The action ran on `workflow_run` 10 times, each time with the number the
  lookup found and the default branch checked out. It printed a recommendation
  5 times, 2 of them with the line that names the branch it read; it found a
  draft 4 times; and once a PR that changes no file, which it said, working
  nothing out.
- `reopened` started the signal, and the listener found the PR, a draft still;
  the `pull_request_target` example skipped it as a draft.
- The `pull_request_target` example ran the action 4 times, each time with the
  base commit of the PR checked out, a conflicting PR among them: 3
  recommendations, and the PR that changes no file. It skipped 2 drafts.
- The write check passed its 12 checks on each of the 10 runs. Each of the 8
  comments printed, 5 by the listener and 3 by the `pull_request_target`
  example, had before its record the line that names its run, attempt 1.

The PR that changes no file is the one opened, closed and opened again on a
branch that is the base and an empty commit; marked ready, it was to show a
recommendation after `reopened`, and showed the path of a PR with no file
instead. The checker of the test passed 320 of its 322 checks on the logs: the
two others wanted a recommendation there. The checker was wrong, not the
action; with those two corrected, and the case added to the checker's own test,
all 322 pass. The default branch of the fork was back to what it was 18 minutes
after it was switched; the test branches are deleted and the ten test PRs
closed, with no comment and no review request on them.

**The lookup, read-only, on a laptop** (2026-11-28). Its script, taken word
for word from the file above, was given the run number and the head commit of
67 real runs of `pull_request` events in apache/tsfile and apache/iotdb, which
is what the signal's runs are; 73 readings in all, as a run that is among the
newest and among the PRs closed since is read in both groups. Of the first
repository: one run per head commit among its newest 300 runs, which come to
36, and the runs of 6 PRs closed since, all 6 among the 36. Of the second: 25
in the same way, of the 26 head commits among its newest 300 runs, and the runs
of 6 PRs closed since, none of them among the 25. It named a PR for 18 — 17
from another repository, 1 from a branch of the repository — and for each
GitHub's record of that PR agreed on every point: the head commit is the run's,
on the run's branch, in the repository the run's head is in; the PR is open,
and was opened no later than the run was created. It named none for the other
49, and said why: for 34 the PR has been pushed over since the run (the one PR
on the branch no longer has the run's head commit), and for 15 the PR was
closed or merged after the run was created. Each answer was set against the
listing, read again page by page and weighed by the same rule, and none
differed. No listing had a PR twice, two PRs on the run's branch, a PR opened
after the run on it, or one closed before the run that has the run's head
commit now. So `several` and `unknown` were not met with, and neither rule of
the rival was called for; and the changes made to the step since `a3c9b52` —
the rival closed before the run that has the run's head commit now, failing on
a PR the listing answers two ways of, and on a time that is not on the
calendar — changed no answer on these runs. They are covered by tests; the
rival besides by a read-only look at the PRs of the two repositories that share
a head branch (`DESIGN.md` §11). Weighed by the rule of `a3c9b52`, the 73
listings gave the same answers. It exited 0 each time.

**Before that, on 2026-11-27, the script as it stood at `a3c9b52`**, with
none of those three changes, was given the run number and the head
commit of 70 real runs of `pull_request` events in apache/tsfile and
apache/iotdb — which is what the signal's runs are — 79 readings in all. Of
the first repository: one run per head commit among its newest 300 runs, which
come to 42, and the runs of 6 PRs closed since, 6 of them among the 42. Of the
second: 25 in the same way, and the runs of 6 PRs closed since, 3 of them among
the 25. It named a PR for 28 — 25 from another repository, 3 from a branch of
the repository — and for each GitHub's record of that PR agreed on every
point: the head commit is the run's, on the run's branch, in the repository
the run's head is in; the PR is open, and was opened no later than the run was
created. It named none for the other 42, and said why: for 30 the PR has been
pushed over since the run (the one PR on the branch no longer has the run's
head commit), and for 12 the PR was closed or merged after the run was
created. Each answer was set against the listing, read again page by page and
weighed by the same rule, and none differed. No listing had a PR twice, two
PRs on the run's branch, or one opened after the run on it. So `several` and
`unknown` were not met with; and the three changes made to the step since
`b1d09ad` — the rival, a PR met twice counted once, and failing on a page or a
field not as the API gives it — changed no answer on these runs. They are
covered by tests; the rival besides by a read-only look at the PRs of the two
repositories that share a head branch (`DESIGN.md` §11). Weighed by the rule of
`b1d09ad`, the 79 listings gave the same answers. It exited 0 each time.

**Before that, earlier the same day, the script as it stood at `b1d09ad`**,
without those three changes, was given 74 runs in the same way: of the first
repository, 40 of the newest runs, one per head commit, and the runs of 6 PRs
closed since; of the second, the 26 newest there are, one per head commit, and
the runs of 6 PRs closed since; four runs among them twice. It named a PR for
33, and for each GitHub's record of that PR agreed on every point, as above.
It named none for the other 41, and said why: for 29 the PR has been pushed
over since the run, and for 12 the PR was closed or merged after the run was
created. Each answer was set against three other readings, and none differed:
the listing, read again and weighed by the same rule; for a PR named, that PR
as GitHub tells of it from its own side; and GitHub's list of the newest 100
PRs of the repository, read without the filter by head — it reaches the PR of
every run but one, an old one — in which no run had a PR more on its branch,
open when it was created, than the listing gave. So no listing was seen to
come back short. No listing gave two PRs. `several` and `unknown` were not met
with there either, nor was a case in which the rule of then and that of before
part: had it gone by the head commit each PR has now, as it did before, it
would have named the same PR, or none, on all 74. What tells the two apart,
two PRs on one branch, was covered by tests only at the time. It exited 0 each
time. With the script as it stood before, which searched by the head commit,
the same had been done three times on 24 runs; `DESIGN.md` §9 has the record of
those, and that script is no longer in the file.

For comparison, on 2026-11-27, 112 PRs of the two repositories were looked for
in two other ways: 40 from a fork and open, 24 from a fork and closed, 36 from a
branch of the repository and open, and 12 from a branch and closed. The search
for the head commit had all 112; on 2026-11-26 it had left out one of 12 closed
ones from forks of apache/iotdb. The commit endpoint, `commits/<sha>/pulls`, had
none of the 40 from a fork that are open, 22 of the 24 from a fork that are
closed, 36 of the 36 from a branch that are open, and 10 of the 12 from a
branch that are closed. This tries the lookup on real data; it is not a run of
the workflow.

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

**What the job of the lookup needs**, in another probe run (2026-11-26, run
45841886368). A job with `actions: read` and `pull-requests: read`, and nothing
more, read the run by its number and searched the PRs by the head commit. That
is what `find` asks for: it has no `contents: read` and checks nothing out. The
listing `find` makes now — the PRs of the repository whose head is a branch of a
given owner, open and closed alike — is another call, of the REST API and not of
the search, with a rate limit of its own; it was tried on a laptop first, and
every lookup of the run at `a4c8dbb` above made it on GitHub.

Not run on GitHub so far:

- The action on `workflow_run` with the dry run off, in one run: the dry run and
  the write check ran apart.
- A PR from another repository, on any trigger. GitHub does not let a PR be
  opened from a branch of a repository to its own fork, so it could not be made
  on the fork.
- What changed after `af4c357` and the run at `a4c8dbb` above did not take:
  `reopened` on a PR that is ready for review, which starts the workflows by
  itself (the PR opened again above was a draft); of the lookup step, a PR met
  twice in the listing counted once, a PR whose head repository is not named, a
  PR open when the run was created and at another head now that keeps one at the
  run's head from being written, a rival opened after the run that is closed or
  at another head by the lookup, and its failures on a line, a page, a field or
  a time of the answer not as the API gives it and on a listing that answers two
  ways of one PR (GitHub answered as it should each time); and in the action,
  what the dry runs above did not come to: the fifth reading of the files, the
  reading of the PR after files that found nobody to recommend, the count of the
  reviewers asked in one run towards `top-n`, the place held for one who has
  reviewed where this action cannot say whether its request reached them, the
  reconciliation of a review request with the PR's list of requested reviewers —
  read again after the wait before each new try, and once more after a try that
  is refused — with the reviews read before the request is sent again, the place
  held for a request that could not be confirmed, which stays with one seen on
  that list at any reading of the PR in the run, the comments listed again
  before an edit is sent again, the failure on a comments page that names no
  next cursor, the edit of an earlier comment when the newest is gone, and the
  lines the log prints when a run ends without its comment; since 2026-11-28
  also the PR read again before each review request that follows a first, before
  one sent again after a wait, and before the comment, with who has submitted a
  review read again with it; the failure on an answer of GraphQL that has errors
  in it, on a field of the PR in another shape than the API's, on an empty list
  of files where GitHub counts files, and on a number given that is not the PR
  of the event; and a PR closed or merged whose branch is gone. Nor these,
  changed after `b993847`: the list of files read again while it is shorter than
  GitHub's count, and the comment's line on a PR scored on fewer files than
  GitHub counts; the failure on an object of the answer in another shape; who
  has reviewed read before the PR between requests; a request found on the PR's
  list by the reading before it was to be sent again; a request of an earlier
  run seen at a later reading; what the lookup step's checks of a branch name,
  of an owner and a repository name, of a closing time before the opening, and
  of control characters turn away (the names and times of the runs above passed
  them), and what they let through that the runs did not have: an owner's login
  with `_` in it, as managed users have, and a branch named `@`, which git
  allows and the step takes since 2026-11-28; the comment of a run that stopped
  once it had requested a review; the places counted before a request is sent
  again; a request of the run taken as made once the PR's list shows it; the
  reviews read again before the comment while a request of an earlier run is not
  seen; the PR read again before the comment is sent again or written in place
  of one gone; the failure on a page of reviews or a list of requested reviewers
  in another shape than the API's; two branches told apart by a blank git allows
  at the end of a name (U+00A0, say); a review found by the reading before a
  request was to be sent again; the record of a run that stopped as the readings
  up to the stop show it; an earlier run's request held after this run's request
  for the same reviewer was refused; the failure on a review whose user is
  missing or in another shape; a login a record names twice counted once; what
  the reading before the comment is sent again or written in place of one gone
  shows of the requests, and the comment written as it shows them; what the
  looks after an answer gone astray show of other requests; a request of the run
  that could not be confirmed taken as reviewed once a later reading shows a
  review; the comment of a stopped run posted for an earlier request seen where
  no request of the run holds a place; a late copy of an earlier comment written
  over by that comment; a count of 0 for the files of a diff that GitHub gave a
  count for before; who has submitted a review read before the comment, and
  before it is sent again, while a request of the run is not confirmed; a try of
  a new comment that shows only to the look after a later one, edited to the
  text as the reading before that edit shows it; and the use of the run named in
  each comment (the line is printed in the runs above), by which the comment of
  a stopped run is written over a late try of an earlier run's comment with
  another text, with what that try has on its record carried over; the record
  keeping as not confirmed an earlier run's request that no reading showed, on
  the comment of a run that stopped as on a recommendation; the comment of a run
  that stops once the files are scored, where an earlier run's request was seen,
  with the reviews read then where the last pass did not and the list of every
  reading; a late comment's request not confirmed taken as made where a reading
  of the run saw it; and a refused request of one a later reading shows on the
  list or among the reviewers, not asked to be added by hand.
- A re-run of the `pull_request_target` job after the PR was made to target
  another branch: what the action does with an event whose base branch is no
  longer the PR's is tested. GitHub's documentation says that a re-run goes by
  the commit and the ref of the original event and by the rights of whoever
  set it off first; whether the rest of the event is kept as it was, the base
  branch of the PR among it, it does not say, and no run has tried.

Two things have not run on any trigger: a review request that succeeds, as the
fork has no collaborators; and a PR from another repository on `pull_request`,
the read-only token case. In one run of the action, no new comment has been
posted in English: on that fork it would have pinged the people it names, so
the runs above went through the edit path and the dry run. The function that
posts has, in the write check, on a comment that names nobody.

How each of that is covered:

- What the action does, a successful review request included: by tests that
  drive the real `gh` CLI against a fake API.
- The lookup step: as a script, under `bash -e` with a stand-in for `gh`, and
  with its two jq filters run by jq where jq is installed; and once more with
  the real `gh` against a fake API, which answers as GitHub does to the run and
  to the listing by head, page by page. What GitHub answers to a real run is not
  in those tests; the step has been run by hand on real data ("The lookup,
  read-only, on a laptop"), and on GitHub in the runs above, for the answers
  they came to. Its failures, a PR listed twice and a head repository not named
  are in the tests alone.
- The triggers, and which file has to be on which branch: by tests that compare
  the workflow files with what they should be, and by the runs above as far as
  they go: not, for one, by a PR opened again while ready for review.

The tests ran on macOS, with its bash 3.2.57, and on no other system: on
Linux, with the bash 5 of a GitHub-hosted runner, the lookup step has run in
the runs above and no test has.

Needs a GitHub-hosted runner (for the preinstalled `gh`), Python 3.10+ and no
third-party Python package.

## Local usage

```bash
# recommend for a file list against a local clone (commit signals only)
python3 -m reviewer_recommender.cli --repo /path/to/clone \
    --files "java/tsfile/src/main/java/org/apache/tsfile/X.java,java/common/Y.java"

# backtest against merged PRs (history cut off at each PR's opening but for four things,
# see the backtest at the top of this page; needs gh auth; the clone must be up to date)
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
