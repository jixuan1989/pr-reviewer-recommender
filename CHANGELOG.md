# Development record

The dated record behind the README: the backtests, what has run on GitHub and
what has not, and the counts that statements in the README and in `BEHAVIOUR.md`
rest on. The README describes the action as it is; `BEHAVIOUR.md` spells out
what it does in every case; `DESIGN.md` (in Chinese) has the design and the
record of its review rounds. A paragraph here says something about the revision
and the day it names, and about no later one.

## Backtest of 2026-11-25

Made with, on each of the two repositories:

```
python3 scripts/backtest.py --owner apache --name <repository> --repo <clone> \
    --before 2026-11-25T00:00:00Z --scan-prs 200 --max-prs 100
```

For each PR, the commit history and the review records
that went into its recommendation are cut off at the moment it was opened:

| Repository | Merged PRs scored | Top-1 | Top-3 | MRR@3 |
|---|---|---|---|---|
| apache/iotdb | 99 | 23% (16–32%) | 77% (68–84%) | 0.487 |
| apache/tsfile | 51 | 57% (43–69%) | 82% (70–90%) | 0.670 |

A PR counts as a hit when someone the action recommended did review it, and
MRR@3 is the mean of 1/rank over the first three recommended — a real reviewer
ranked fourth or lower, or not at all, counts as 0. The parentheses hold 95%
Wilson intervals. Protocol and caveats: `DESIGN.md` §5 and §7. The cut-off is by
timestamps, to the second: a review submitted in that second counts, and so does
a commit made in it. Four things in it are not as of that moment. A PR is scored
on the files it has once merged, not on those it had when it was opened, and the
reviews of the other PRs are filed under those final files as well; the PRs
those reviews come from are the merged ones, picked as such after the event, so
that some were still open at the moment in question; the map from commit authors
to GitHub accounts is built once for the whole sample, from commits up to the
newest PR in it; and the sample holds only PRs that were merged and were
reviewed by someone other than their author, which was not known when they were
opened. What each of these does to the numbers was not measured: the first and
the third can move a real reviewer down the ranking as well as up. Six things
differ from the action: that map, as said; the number of reviews waiting on each
person is not part of the backtest, as it cannot be had for a past moment; the
modules and the graph of their dependencies are those of the clone as it stands,
not of the commit the PR was opened against; the history of every PR is read
from the default branch, PRs against other branches included; the reviews come
from the 200 merged PRs that were scanned, where the action takes them from the
latest 100 (with 100, tsfile's sample is 16 PRs: `DESIGN.md` §7); and the scan
that maps commit authors to accounts goes up to 20,000 commits, where the
action's goes up to 3,000. The files of each PR are as many as GitHub lists in
the backtest: where it counts more than the hundred that one GraphQL answer
holds, the REST list is paged through (`fetch_merged_prs`) and the longer of the
two kept. GitHub's documentation gives 3000 as the most that list holds, and a
list still short of the count is used as it is: a PR with files missing counts
for fewer modules than it touched. The action reads the files of the PR it is
run for through the REST list alone, and reads them again while that list is
short of the count, up to the 3000 that GitHub lists. Of a PR open and not a
draft as read again after the fifth reading, and not found changed on it, a list
short of the count and not empty is used as it is, and the comment says so;
empty on the fifth, and short of the count, the run fails — where the backtest
would have scored the PR on what GraphQL listed. A PR found closed, or a draft
again, at that reading ends the run without a recommendation.

Going by dates has one limit: a commit that reached the base branch by a merge,
on a branch that was not rewritten since, counts from the day it was written,
which is before the day it became visible in that branch; a commit squashed or
rebased on merge counts from the merge.

## Runs on GitHub

All of it on a fork of apache/tsfile, with the workflow files on the fork's
default branch. Each paragraph names the revision it ran: a run says something
about the code it ran, and about no later version.

### `pull_request_target`: the action at `896a82b` (2026-11-26)

**The action, on `pull_request_target`, at `896a82b`** (2026-11-26, referenced
by its SHA): triggered by `opened`, by `ready_for_review` (a draft marked ready)
and by `edited` (on a closed PR); the checkout of the PR's base commit where it
differs from the default branch's tip; review requests refused by GitHub (HTTP
422, the fork has no collaborators) and reported as such in the comment; a
comment left by the earlier, Chinese version replaced in place; the comment-only
mode; and the dry-run mode, which wrote nothing. A `pull_request_target` file on
the default branch also ran for PRs against other branches, conflicting ones
included, and skipped the drafts among them. A day earlier, on 2026-11-25, the
same code as it stood then also ran in the vendored form on `pull_request` (a
same-repository PR) and created a new comment. Two things in that list are no
longer what the action does: it does not replace a comment of the Chinese
version, and it does not tell its comments as that version did, by the heading
and the author — the author of any bot account where it could not read the
account behind the token — but by three things: the account behind the token,
the heading, and the line this action ends a comment with ("Behaviour", in
`BEHAVIOUR.md`).

### `workflow_run`: watched end to end, the listener at `acff3c9` (2026-11-26)

**The two workflows, on `workflow_run`, the listener at `acff3c9`** (2026-11-26,
with the action step replaced by a log line and a pause, so that the chain could
be watched). That listener looked the PR up among the open ones only, by a
search for the head commit; the lookup in `workflow-example-workflow-run.yml`
reads the run first, goes through the closed PRs as well, and tells a PR closed
since the run was created from one pushed over. What that run showed about the
chain, which has not changed:

- With the listener not on the default branch, the signal ran and nothing
  followed within seven minutes.
- With both files on the default branch, a draft PR went through signal, lookup
  and the second job, on `opened` and on a push (`synchronize`). In both the
  lookup found the PR at its first of the three looks; the job took four
  seconds.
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
- The event carried the head commit of the run. It has no `pull_request` field;
  the PR was listed in `workflow_run.pull_requests`, as it came from a branch of
  the same repository. The lookup does not read that list.

### `workflow_run`: the action in the vendored form at `af4c357` (2026-11-27)

**The action on `workflow_run`, in the vendored form, at `af4c357`**
(2026-11-27). The copy of the action in a test branch of the fork had the same
files as that commit. The signal was `workflow-example-signal.yml` as it stood
at that commit, without `reopened`. The listener was the `find` job of
`workflow-example-workflow-run.yml` as that file stood at `af4c357`, its lookup
then a search for the head commit, its lines read apart by tabs then, then the
two steps it has commented out — the checkout and the local action — set to the
dry run, and a separate step that tried, against the real API, the two functions
of the action that tell its own comments and that post one. The listener ran
fourteen times:

- The action ran on `workflow_run`, eight times. The event has no PR, so the
  `ref` the action gives its checkout is empty: what was checked out was the tip
  of the default branch, not the head of the PR. The number the action was given
  was the one the lookup found, each time, and `BASE_REF` was the name of the
  default branch, not the branch the PR targets. Five runs printed a
  recommendation; three found a draft.
- The lookup gave each of its four answers. It named the PR eight times, once
  while another open PR had the same head commit on a branch of its own: it
  named the one on the branch of the run. It said `none` twice, both times with
  the search listing a PR whose head was no longer the run's. It said `several`
  three times — for two PRs opened from one branch, and for a third closed after
  the run was made next to one that shares its head — and `closed` once, for a
  PR closed after the run was made. On those six runs the second job was skipped
  and nothing was written.
- A PR opened as a draft and marked ready at once started the listener twice,
  once per signal. The two second jobs ran one after the other, both after the
  PR was ready, and both printed a recommendation. With the dry run off the
  second one reads the record the first left behind and asks nobody twice; that
  part is covered by the tests, as this was the dry run.
- For a PR against a branch that has the signal file and not the listener, the
  listener on the default branch found it and, once it was ready, printed a
  recommendation with the line that names the branch it read.
- On the same test branch the `pull_request_target` example in the vendored
  form, three times, checked out the base commit of the PR, a conflicting PR
  included, and was given the number by the event.
- The write check passed its 12 checks on each of the eight runs. Two comments
  written with the token, one under the title of this action and one under the
  title of an earlier version, neither with the record line, were not counted as
  this action's. A new comment was posted, then edited in place; the two others
  were left as they were. None of the comments named anybody.

The default branch of the fork was back to what it was within fifteen minutes;
the test branches are deleted and the nine test PRs are closed, with no comment
and no review request on them.

### `workflow_run`: the action as a remote action at `a4c8dbb` (2026-11-29)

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

### Two probes on the fork (2026-11-26)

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

## The lookup step on real runs, read-only

**The lookup, read-only, on a laptop** (2026-11-28). Its script, taken word for
word from `workflow-example-workflow-run.yml`, was given the run number and the
head commit of 67 real runs of `pull_request` events in apache/tsfile and
apache/iotdb, which is what the signal's runs are; 73 readings in all, as a run
that is among the newest and among the PRs closed since is read in both groups.
Of the first repository: one run per head commit among its newest 300 runs,
which come to 36, and the runs of 6 PRs closed since, all 6 among the 36. Of the
second: 25 in the same way, of the 26 head commits among its newest 300 runs,
and the runs of 6 PRs closed since, none of them among the 25. It named a PR for
18 — 17 from another repository, 1 from a branch of the repository — and for
each GitHub's record of that PR agreed on every point: the head commit is the
run's, on the run's branch, in the repository the run's head is in; the PR is
open, and was opened no later than the run was created. It named none for the
other 49, and said why: for 34 the PR has been pushed over since the run (the
one PR on the branch no longer has the run's head commit), and for 15 the PR was
closed or merged after the run was created. Each answer was set against the
listing, read again page by page and weighed by the same rule, and none
differed. No listing had a PR twice, two PRs on the run's branch, a PR opened
after the run on it, or one closed before the run that has the run's head commit
now. So `several` and `unknown` were not met with, and neither rule of the rival
was called for; and the changes made to the step since `a3c9b52` — the rival
closed before the run that has the run's head commit now, failing on a PR the
listing answers two ways of, and on a time that is not on the calendar — changed
no answer on these runs. They are covered by tests; the rival besides by a
read-only look at the PRs of the two repositories that share a head branch
(`DESIGN.md` §11). Weighed by the rule of `a3c9b52`, the 73 listings gave the
same answers. It exited 0 each time.

**Before that, on 2026-11-27, the script as it stood at `a3c9b52`**, with none
of those three changes, was given the run number and the head commit of 70 real
runs of `pull_request` events in apache/tsfile and apache/iotdb — which is what
the signal's runs are — 79 readings in all. Of the first repository: one run per
head commit among its newest 300 runs, which come to 42, and the runs of 6 PRs
closed since, 6 of them among the 42. Of the second: 25 in the same way, and the
runs of 6 PRs closed since, 3 of them among the 25. It named a PR for 28 — 25
from another repository, 3 from a branch of the repository — and for each
GitHub's record of that PR agreed on every point: the head commit is the run's,
on the run's branch, in the repository the run's head is in; the PR is open, and
was opened no later than the run was created. It named none for the other 42,
and said why: for 30 the PR has been pushed over since the run (the one PR on
the branch no longer has the run's head commit), and for 12 the PR was closed or
merged after the run was created. Each answer was set against the listing, read
again page by page and weighed by the same rule, and none differed. No listing
had a PR twice, two PRs on the run's branch, or one opened after the run on it.
So `several` and `unknown` were not met with; and the three changes made to the
step since `b1d09ad` — the rival, a PR met twice counted once, and failing on a
page or a field not as the API gives it — changed no answer on these runs. They
are covered by tests; the rival besides by a read-only look at the PRs of the
two repositories that share a head branch (`DESIGN.md` §11). Weighed by the rule
of `b1d09ad`, the 79 listings gave the same answers. It exited 0 each time.

**Before that, earlier the same day, the script as it stood at `b1d09ad`**,
without those three changes, was given 74 runs in the same way: of the first
repository, 40 of the newest runs, one per head commit, and the runs of 6 PRs
closed since; of the second, the 26 newest there are, one per head commit, and
the runs of 6 PRs closed since; four runs among them twice. It named a PR for
33, and for each GitHub's record of that PR agreed on every point, as above. It
named none for the other 41, and said why: for 29 the PR has been pushed over
since the run, and for 12 the PR was closed or merged after the run was created.
Each answer was set against three other readings, and none differed: the
listing, read again and weighed by the same rule; for a PR named, that PR as
GitHub tells of it from its own side; and GitHub's list of the newest 100 PRs of
the repository, read without the filter by head — it reaches the PR of every run
but one, an old one — in which no run had a PR more on its branch, open when it
was created, than the listing gave. So no listing was seen to come back short.
No listing gave two PRs. `several` and `unknown` were not met with there either,
nor was a case in which the rule of then and that of before part: had it gone by
the head commit each PR has now, as it did before, it would have named the same
PR, or none, on all 74. What tells the two apart, two PRs on one branch, was
covered by tests only at the time. It exited 0 each time. With the script as it
stood before, which searched by the head commit, the same had been done three
times on 24 runs; `DESIGN.md` §9 has the record of those, and that script is no
longer in the file.

For comparison, on 2026-11-27, 112 PRs of the two repositories were looked for
in two other ways: 40 from a fork and open, 24 from a fork and closed, 36 from a
branch of the repository and open, and 12 from a branch and closed. The search
for the head commit had all 112; on 2026-11-26 it had left out one of 12 closed
ones from forks of apache/iotdb. The commit endpoint, `commits/<sha>/pulls`, had
none of the 40 from a fork that are open, 22 of the 24 from a fork that are
closed, 36 of the 36 from a branch that are open, and 10 of the 12 from a branch
that are closed. This tries the lookup on real data; it is not a run of the
workflow.

## Counts behind statements in the README and in `BEHAVIOUR.md`

### Which branch a workflow file has to be on (2026-11-25 and 2026-11-26)

Both triggers run in the context of the **default branch**, and for neither does
a file on another branch count: checked on 2026-11-25 and 2026-11-26, nothing
ran while the file was only on a branch that was not the default one.

### Runs of pull requests from forks on apache/iotdb (2026-11-26)

The two rows on forks in the trigger table of the README have not been observed
in a run of this action (see "Runs on GitHub" above); what there is, is a count
on apache/iotdb on 2026-11-26. Of its 161 open pull requests from forks, opened
by people who are not members of the project, 101 had no workflow run on their
head commit: 60 have a merge conflict, which keeps GitHub from running any
`pull_request` workflow; 40 are mergeable, 32 of them opened before 2026, and
why those 40 have no run was not looked into; one has no merge state yet. (Of
the 326 open pull requests that day, 187 were in conflict, 138 were mergeable
and one had no merge state yet.) Of the 46 such pull requests from forks among
the 120 newest, 29 had their runs start at once and 8 had them start ten minutes
to fourteen hours later. That is what a run that waits for an approval looks
like, but these runs do not say why they waited, so approval is the likely cause
and not a known one.

### Pull requests with a merge conflict on apache/iotdb (2026-11-26)

Seen on the fork: no signal for either of two PRs that GitHub reports as
conflicting. How much the `workflow_run` form leaves out is a property of the
project. On 2026-11-26, 187 of the 326 open pull requests of apache/iotdb were
in conflict, 27 of the 104 opened in the previous 90 days.

### Pull requests against a branch other than the default one (2026-11-25)

4,778 of the 18,075 pull requests of apache/iotdb target a branch other than the
default one, and 144 of the 1,037 in apache/tsfile: the counts of 2026-11-25, in
`DESIGN.md` §6. The README gave the first without its date, and the second was
not in it.

### Release branches of apache/iotdb laid out differently (2026-11-26)

The `rel/0.12` to `rel/1.1` branches of apache/iotdb are laid out differently
from master (`server/` where master has `iotdb-core/`). On 2026-11-26 the files
of 8 of the 9 pull requests open against them lay entirely outside the modules
of master; where a recommendation is made for such a PR, it is "low confidence"
from the start. `dev/1.3` and `rel/1.2` are laid out as master is.

### The listing by head, what a run lists, the search (2026-11-26 to 2026-11-27)

- What a run lists as its pull requests: of the latest 60 runs of `pull_request`
  events in each of the two repositories (2026-11-27), every one from a fork,
  none listed any. What it lists for a PR from a branch of the repository itself
  was not looked at.
- The listing by head had all 60 PRs tried in each of the two repositories
  (2026-11-27), in under three seconds each, those whose head branch is gone
  since included.
- A PR whose fork is gone is not on the listing: of 24 such, every one closed,
  looked for by their head in the two repositories (2026-11-27), none was.
- The search for the head commit had the 60 PRs tried on 2026-11-27 as well. On
  2026-11-26 it had left out one of twelve closed PRs from forks of
  apache/iotdb; on 2026-11-27, of twelve in each of the two repositories, none.

The observation in the first of these, the one in the third, and the two counts
of twelve in the fourth stood, with their dates, in a comment of the lookup step
in `workflow-example-workflow-run.yml` until 2026-11-30.

### The listing lag (2026-11-26)

That a listing lags was not seen: each of seven PRs just opened in four busy
public repositories was in the list of the newest open PRs when checked 7 to 32
seconds after it was opened, as it was in the search. The listing by head was
not watched that way.

### Two PRs on one branch: the rival rule weighed (2026-11-27)

A PR opened after the run was created is not a candidate but a rival ("What this
form does not cover", in `BEHAVIOUR.md`). The rule costs a run its
recommendation where the PR that started it is the one candidate that would be
written to, and it was weighed against that on the PRs of the two repositories,
the newest 1,000 of each (2026-11-27, read-only): 39 head branches that two or
more PRs share, with 97 PRs on them — 36 branches and 90 PRs in apache/tsfile, 9
of them closed within a minute of being opened, and 3 branches and 7 PRs in
apache/iotdb. Every one of those PRs was taken for the one that started a run,
at the head it has now; the run was put 0, 1, 5 and 60 seconds after its
opening, as a run is made a moment after its event, and 1, 5 and 60 seconds
before, which is the times being off; and the listing was taken 10 seconds, a
minute, an hour and long after: 28 settings, 2,520 cases in apache/tsfile and
196 in apache/iotdb. A case comes out one of five ways: the number of the PR
that started the run handed on; another PR's number handed on; nothing handed on
where that PR was alone on its branch and open, a recommendation lost; nothing
handed on where it was closed by then, as it should be; and nothing handed on
where another was open on the branch too, which nothing tells apart. On each the
rule itself was run, the lookup's code as it is in the file, and the PR whose
number the lookup handed on was set against the PR the run was taken to start
from. The action did not run: whether it would have written to the PR handed on
is by its own rules. With no rivals, of the 90 PRs of apache/tsfile another PR's
number would have been handed on for two at each setting where the run is put
before its PR by the times — one, on a listing that comes long after — and for
one where it is 60 seconds late; with a rival only for a PR opened after the
run, for none where the run is put before its PR and for one where it is 60
seconds late; with the rule as it is, for none in any setting. It is not free:
at each of the sixteen settings where the run comes after its PR or in the same
second — four delays, four readings of the listing — it leaves one PR of the 90
without a recommendation, a PR alone on its branch and open, which a rival keeps
it from. Counting every PR closed before the run as a rival, whatever its head,
would leave 3 to 49 of them at each of those settings: the right PR's number
handed on, of the 2,520 cases, 392 in place of 876. Of the 7 of apache/iotdb no
rule handed another PR's number on, and where the times are right only counting
every closed PR as a rival left any out: the right PR's number handed on, of the
196 cases, 36 in place of 84. Where the run is put before its PR by its times,
that PR is left out: nothing is handed on, and the run ends with a note.
`DESIGN.md` §11 has the numbers, and the two PRs each kind of rival is about.

In the replay, every closed PR was taken for one that started a run at the
commit another PR on its branch has now — for each such PR whose commit is not
its own now — with the run made 1, 5 or 60 seconds after it was closed, and the
listing read at the four moments above: another PR's number would have been
handed on in none of the 3,060 cases; with the run made an hour after it, in 5
of 1,020, two pairs of PRs. Counting every closed PR as a rival would rule those
out, at the cost of the recommendations above.

### Two cases of the tests of the lookup step (2026-11-27)

Two cases of the tests of the lookup step are taken from two PRs of one
repository: on one branch, at one head commit, the older one open still and the
later one closed ten seconds after it was opened.

## The documents (2026-11-30)

The README was cut down to what a reader new to the repository needs: what the
action is, how to use it, how well it recommends, and what has and has not run.
The dated record that was in it is here now. So is the dated evidence that stood
in a comment of the lookup step in `workflow-example-workflow-run.yml`; there
the comment alone was changed, and with it the lines of
`tests/test_workflows.py` that hold that script; how the sentences of that
comment read now is the last item of "Sentences split, or reworded, as the dated
evidence moved". Parts of the text of the README were made shorter. The full
text of those parts is in `BEHAVIOUR.md`; the backtest and the runs on GitHub
are here in full. Every sentence of the old README that is not in one of the
three documents word for word is accounted for below. In `DESIGN.md`, a line at
the top says where the texts went, and dated notes stand by what was set right
there. In §11: the list of what is left of the rules of the lookup, which now
says of its cases what the code does where it said more before, and who can open
a second PR from the branch of a fork; the summary of the five answers before
the list, which gave `none` for a case that answers `several`, no condition of
the head commit for `number`, `closed` and `unknown`, and is in the order of the
script now, its closing sentence having said of the last four that nothing is
recommended for them; the definition of a candidate; the labels of the replay,
which had the action write where only the lookup's code was run; the bullet on a
branch laid out differently, which said of every recommendation for a PR against
one that it is low-confidence, which is so, where a recommendation is made,
whenever all of the files of the PR fall outside the modules, as for 8 of the 9
PRs it counts — and so of a recommendation on files inside them as well, where
the top candidate has fewer than five commits and reviews in them; and two
bullets further down, one on a listing that comes late, which said that only a
later event would have the PRs listed again, one on a listing that comes back
short. In the other chapters, three sentences that the old README had as well
are set right, each by a dated note: on the seam bonus, on bots, and on the
comments of earlier versions; one more is in §11, on the signal file. Of each of
these four the entry in the list below says what was wrong. Seven other
sentences of `DESIGN.md` are set right by a dated note as well: in §3, on how
many are recommended; in §4, on a PR found closed when its files are read anew,
to which the comment that says the run stopped may be written, and on the
comments that two overlapping runs left, of which the next run that writes a
comment edits the newest that is left and tries to take out the rest; and in
§11, on a PR with a merge conflict, on when an old PR is recommended for, and on
whether a PR's own signal has to run for it to be recommended for, and on a run
that fails before its comment is up, whose requests are on no record only where
the comment is known not to be up. The bullet of §11 on a PR with a merge
conflict says "as a rule" in its title now, and the line in §12.2 that points to
§11 names it so.

### Sentences set right

In the README, where sentences that stayed were set right:

- The opening claim: "every score can be read off the repository's history." is
  "every score can be read off the repository's history and the review requests
  waiting at the time." The reviews waiting on each person elsewhere are a
  factor of the score.
- What the action needs: "Needs a GitHub-hosted runner (for the preinstalled
  `gh`)" is "Needs what a GitHub-hosted runner has". It takes `gh`, Git and
  Python 3.10+, which a self-hosted runner can have as well.
- The example of two runs that overlap, under the remote `pull_request_target`
  workflow: "a PR opened, closed and opened again within a moment", no longer "a
  PR opened as a draft and marked ready for review right away". With
  `if: github.event.pull_request.draft == false` the `opened` event of a draft
  starts no `recommend` job, so a draft marked ready at once gets that job once.
  It is the example of the `workflow_run` form still, whose signal workflow has
  no such `if`.
- The count of PRs against a branch other than the default one, 4,778 of the
  18,075 in apache/iotdb, is given as a count of a day, with a pointer here.
- The sentence on what happens from 2026-12-02, the second under "Repositories
  that do not allow `pull_request_target`", excepts GitHub Enterprise Server
  now, as the sentence on GitHub's own announcement does, and begins "From
  2026-12-02", as the table above it does.
- The vendored form of the second workflow: "`action.yml` gives `ref:` for
  `pull_request_target` only" is "`action.yml` gives `ref:` on `pull_request`
  and `pull_request_target`, the PR's base commit, and none on `workflow_run`".
  The expression in `action.yml` reads a field of the PR of the event, which
  `pull_request` carries as well; other events that carry a PR are not among the
  triggers of the README.
- Under "Usage as a GitHub Action": "Two triggers can start a workflow that
  holds a write token" is "Of the triggers used here, two start a workflow that
  holds a write token". On `pull_request` a PR from a branch of the repository
  itself can get a write token as well, as its permissions say; that trigger is
  used here for the signal alone, which needs none.
- Under "How it scores", the seam bonus: "`u` has history on both sides of a
  Maven dependency boundary" is "the PR touches one of two modules joined by a
  Maven dependency but not the other, and `u` has committed to both (`m↔n`)":
  the seam goes by the history of commits in each of the two modules, not of
  reviews. Where the PR touches both, there is no seam bonus for the pair. The
  coupling term is another matter: it is for a PR that spans several modules,
  and for a candidate who has committed to all of them. And "Maven `<module>`
  entries (recursive) → directories with build markers (`go.mod`,
  `CMakeLists.txt`, `pyproject.toml`, …) → top-level directories." is "Maven
  `<module>` entries (recursive) and directories with build markers (`go.mod`,
  `CMakeLists.txt`, `pyproject.toml`, …), together; the top-level directories
  where both give nothing", and a sentence after it points to `DESIGN.md` §2 for
  how deep each is looked for. The first two are put together, and the last are
  modules only where the first two give none.
- In the README, where it tells which branches need the signal file: "one with a
  merge conflict starts no `pull_request` workflow at all — and does nothing" is
  "one with a merge conflict starts no `pull_request` workflow at all, nor one
  whose head commit's message says to skip the runs — and does nothing": by
  GitHub's documentation, a skip instruction in the message of the head commit
  of a pull request keeps a `pull_request` workflow from starting, as one in the
  message of a push does. Earlier in the same sentence: "is started by every
  pull request that GitHub can merge, as it is opened" is "is started by a pull
  request as it is opened": the workflow listens for four activities of a pull
  request, a draft's included — a draft PR started the signal in the runs
  recorded above — and whether GitHub starts a run for one at once is another
  matter, told of PRs from people who are not committers in the README's list
  above.

In `BEHAVIOUR.md`, the section "Behaviour" of the old README is word for word
save for the sentences set right here, each against the code, and for three
sentences added. The list under "Behaviour" in the README was made shorter, and
puts most of these matters in its own words; its sentences on bots and on the
token for PRs from forks are the same as here.

- On bots, where it said "the account name is only a fallback": the name is
  looked at as well as the type, and either is enough for an account not to be a
  candidate. A sentence the bullet had not says that a commit counts for nobody
  where the commits API links its email address to no account, or to a bot's
  only: the commit history is joined to accounts by the email address.
- On the token for PRs from forks on `pull_request`: "works only for PRs from
  branches of the same repository" no longer says "only", and "read-only there,
  and the action stops with a message that says so" is "read-only there by
  default — in a private or internal repository the owner can allow a write
  token for them — and a run that would write stops with a message that says
  so". A dry run does not stop, and in a private or internal repository write
  tokens can be allowed for PRs from forks.
- On the run of a push: "A run whose head was pushed over before its lookup
  finds no PR with that head commit and ends with a note; the run of the push
  recommends." is "A run whose PR is at another head than the run's when the PRs
  are listed — pushed over before the lookup, and not back since — finds, as a
  rule, no PR with that head commit and ends with a note; the run of the push
  recommends where its lookup finds the PR."; "Pushed over after, it names the
  PR and recommends for the files the PR has by then, the new head's; the run of
  that push follows and updates the comment." is "Where the PR was pushed over
  after the lookup, and handed on, the run goes on to it, whose files the action
  reads as they are by then — as a rule the files of the new head: a push that
  came before the action first reads the PR is, as a rule, in the first list of
  the PR's files; one that a later reading of the PR finds makes it read them
  again, or stops the run ("A request takes time"); and one that comes after the
  last of those readings is not seen, the recommendation being for the head read
  before it. The run of that push follows, as a rule, and, where its lookup
  finds the PR and it writes, updates the comment."; "Under `workflow_run` the
  next commit brings a recommendation, as on any push" is "brings a
  recommendation where its lookup finds the PR, as on any push". A PR pushed
  over and back before the lookup is at the run's commit again by then, and is
  found where the listing has it. A push that comes after the last listing of
  the files stops the run where a later reading of the PR finds it, the reading
  that follows that listing included, as the item it points to says; one that
  comes after the last of those readings is not seen, the recommendation being
  for the head read before it. A second push can have moved the PR's head on
  before the run's lookup. As a rule no other pull request on the branch has the
  run's head commit then; where one does, the lookup goes by its rules. And in
  the item of the run that stops, "A push starts a run of its own, which
  recommends for the new head, and edits that comment in place. With the
  `concurrency` block of the examples, that run waits for this one to end." is
  "A push, where the workflow runs on `synchronize`, starts a run of its own,
  which recommends for the new head — under `workflow_run`, where its lookup
  finds the PR — and, where that comment is up, edits it in place. With the
  `concurrency` block of the examples, that run waits for this one to end, as a
  rule: a run that arrives while one is waiting takes its place." Only a
  workflow that runs on `synchronize` starts a run on a push, the stopped
  comment is not always up, and GitHub keeps one job of a group running and one
  waiting; only under `workflow_run` does a run look its PR up — on
  `pull_request_target` it has the number from its event.
- The last sentence: "Whoever was asked before is not asked again" is "not asked
  again, as far as the record shows", and "fewer than `top-n` were asked in all"
  is "in all by this action". A request of which no record is left may be asked
  again, and the limit counts what this action asked.
- On duplicate comments: "the next run edits the newest and deletes the earlier
  ones" is "the next run that writes edits the newest and deletes the earlier
  ones", and "should a delete fail, it says so in the log and the comment stays
  until a later run that writes takes it out" is "should a delete fail, it says
  so in the log, and a later run that writes tries again on whatever is left";
  where three sentences ended "edits the newest and takes the older ones out",
  "takes them out" and "takes the other out", they end "deletes the earlier
  ones", "deletes them" and "deletes the other", a delete that fails only
  reported, as the first item of the section says. A delete can fail again, and
  one that failed may have been carried out all the same.
- On what is left alone: "not one the same account wrote for another workflow"
  is "not one the same account wrote for another workflow, unless it begins with
  that heading and ends with that line as well", and "not one left by an earlier
  version of this action: it has no such line, or it is under the heading that
  version used, whatever is at its end" is "not one left by an earlier version
  of this action that has no such line, or is under the heading that version
  used, whatever is at its end"; "The recommendation then goes up as a new
  comment, and the log says which one was left alone." is "Where a comment of
  this action's is found as well, that one is edited as usual; where none is,
  the recommendation goes up as a new comment. The log names each one left alone
  that the account behind the token wrote under the heading this action uses, or
  the one an earlier version used." The old sentence said less than the code
  does: where a comment of this action's is on the PR as well, that one is
  edited, and a new one is posted only where none is left; and the log names a
  comment left alone only where the account behind the token wrote it; the
  sentence after it says that a comment written by that same account, with that
  line under the heading this action uses, is taken for this action's whether or
  not the line before it names a run. With `GITHUB_TOKEN` every workflow of a
  repository writes as one account, and the action knows its comments by that
  account, the heading and the line: a comment of another workflow with all
  three would pass for this action's. Nor does it ask for the line that names
  the run: the versions from `af4c357` (2026-11-27) to `4d34193` (2026-11-28)
  wrote comments with the heading and the record and without that line, and the
  action takes them for its own.
- On a comment sent again after a change of the PR: "the recommendation is not
  written" is "no further recommendation is written". One that a late try put up
  stays where no request holds a place and the run saw none of an earlier run's
  that it could not confirm.
- On the reading before a late comment is edited: "and before a try that shows
  late is edited to the text of the run (below)," is "and before a try that
  shows late, with the text of a try before the last, is edited to the text of
  the run (below),"; "where a request of the run holds a place, the comment that
  says the run stopped is," is "where a request of the run holds a place, or the
  run saw an earlier run's request that it could not confirm, the comment that
  says the run stopped is,"; and "or, where no request holds a place, it stays
  as it is." is "or, where no request holds a place and the run saw none of an
  earlier run's that it could not confirm, it stays as it is." The PR is read
  again before that edit only where the comment found is up with the text of a
  try before the last; and the comment that says the run stopped goes by the
  same rule as after a stop between requests ("A request takes time", in
  `BEHAVIOUR.md`): a request of the run holding a place, or an earlier run's
  that the run saw — on a run that asked for nobody as well.
- On what a run reads: "The PR is read twice in a run that requests no reviewer"
  is "The PR is read twice in a run that gets as far as its files, reads them
  once, sends no review request and gets to its comment at the first try". And
  "before each request that follows a first and once more before the comment" is
  "before each reviewer that follows on the list, asked for or not, and once
  more before the comment, where the run gets to it": the pull request is read
  before each reviewer that follows one a request was sent for, whether a
  request is sent for that reviewer or not. Such a run reads it twice, and so
  does one that ends after one reading of its files with no file or no
  candidate; one that ends at its first reading of the PR reads it once; each
  further reading of the files reads it once more; where a review request is
  sent, a request refused being one sent, it is read before each reviewer that
  follows on the list, asked for or not, and, where the run gets to its comment,
  once more before it; and a comment that is sent again after a wait reads it
  once more.
- "Empty at the fifth reading as well, the job fails (exit 1), nothing written."
  is "Empty at the fifth reading, and short of GitHub's count — the PR open and
  not a draft as read again after that reading, and not found changed — the job
  fails (exit 1), nothing written, whatever the readings before it listed; …":
  the step fails on a list that is empty at the fifth reading and short of
  GitHub's count, the PR being open and not a draft as read again after that
  reading; found closed, or a draft again, by that reading, the run ends as
  `BEHAVIOUR.md` tells of such a PR, not with that failure; an earlier reading
  may have listed as many files as GitHub counts, and have been read again
  because the PR had changed, so "as well" said more than is so. And "Short of
  the count at the fifth, the files listed are scored" is "Short of the count at
  the fifth and not empty, the PR as just said, the files listed are scored":
  scored for a recommendation only where the PR is as in the failure — found
  closed, or a draft again, by the reading after, the scores come to nothing.
  Where GitHub counts no file and the PR did not change, an empty list ends the
  run with nothing to recommend. The paragraph on the backtest describes the
  same step: "empty on the fifth, the run fails" is "empty on the fifth, and
  short of the count, the run fails", and "reads them again while that list is
  short of the count: short on the fifth reading" is "reads them again while
  that list is short of the count, up to the 3000 that GitHub lists. Of a PR
  open and not a draft as read again after the fifth reading, and not found
  changed on it, a list short of the count and not empty is used as it is": a
  list of 3000 is not short, whatever GitHub counts — a PR with more files than
  that is read again while fewer than 3000 are listed, and not once 3000 are.
- On a run that stops: "it posts the record" is "where it posts its comment,
  that ends with the record". It posts nothing on a dry run, nor where no
  request of its own holds a place and it saw none of an earlier run's that it
  could not confirm. Before the first try at its comment it lists the comments
  again, and does not write over what the new listing shows another run to have
  written in the meantime: a comment not listed before is taken for a late try,
  and may be written over, where it has the text of one listed before, names the
  run of one, or has a text of this run's own; one listed before whose text
  changed since is not written over, whatever run it names, unless the text it
  has now is one this run wrote; and a try sent again after a wait is not looked
  at again.
- On a comment found after a wait: "as for any comment — a push starts one; a
  change of the base branch none" is "as for any comment — a push starts one
  where the workflow runs on `synchronize`; a change of the base branch none".
  Only a workflow that runs on that event starts a run on a push; the example
  workflow for `pull_request_target` does not.
- On a comment found after a wait, and the one of a try that shows later: "A
  comment found after the wait went up at the try before it, written on the
  reading of the PR made before that try:" is "A comment found after the wait
  went up at one of the tries sent by then, written on the reading of the PR
  made before the try that put it up:" What is looked for after a new comment is
  the text of any of its tries, so the one found went up at one of them, not as
  a rule at the try just before. And "it is then the comment of the run, and is
  edited — posted once more, the comment would be up twice — to the text as the
  reading before that edit shows it: the text sent last, or one with more of the
  requests." is "it is then the comment of the run — posted once more, the
  comment would be up twice — and, up with the text of a try before the last, is
  edited, the PR read again before that edit, to the text as the reading before
  that edit shows it: the text sent last, or one with more of the requests; up
  with the text sent last already, it is left as it is.": up with the text sent
  last already, it is not edited.
- On the request of an earlier run that could not be confirmed: "— not on a run
  that finds no files or nobody to recommend, which ends before it." ends "— not
  on a run that finds no files at any reading, or nobody to recommend, which
  ends before it; save that where the PR is found closed, or a draft again, by
  the reading after, one that found files at some reading and nobody to
  recommend at the last does it for the comment that says the run stopped, which
  a dry run does not post ("A PR that is not open any more")." Who has submitted
  a review is read then, for that request, and where it is to be seen — on the
  PR's list, or among the reviewers — the comment is posted, on a run that is
  not a dry run and where no comment of another run's shows in the meantime —
  the comments are listed again before it is written, and one of this action's
  that another run wrote to since this run listed them is not written over; a
  late copy of one listed before, or a try of a run already seen, does not keep
  the comment from being written ("A request takes time", in `BEHAVIOUR.md`);
  where no file was listed at any reading, nothing is written, as before.
- On a comment that cannot be posted: "those asked for are on no record until
  the next run finds them on the PR's list" is "those asked for on this run are
  on no record: the next run goes by the PR's list for them": a later run that
  finds them on the PR's list asks none of them again; where no comment of an
  earlier run holds a record of them — the request is the failed run's, and the
  failed run wrote none — the request stays off the record, and takes no slot,
  as `BEHAVIOUR.md` says of one on no record ("Each reviewer is asked once"). A
  request of an earlier run that is on a record, and not known to have landed,
  is as `BEHAVIOUR.md` says under "A review request is not repeated blind
  either": the later run that finds it on the PR's list takes it as made.
- On a run that fails before its comment is up, in three sentences: "A run that
  fails this way has posted no comment, so nothing it asked for is on a record;
  the log names those it asked for" is "A run that fails this way has posted no
  comment, so nothing it asked for is on a record — unless the moment is the one
  before the comment is sent again: a try before may have got the comment up all
  the same, and the log says then that whether what was asked for is on a record
  is not known. The log names those it asked for": the sentence stood over a
  list of moments that has the one before the comment is sent again, where the
  try before may have landed; "and the next run finds the former on the PR's
  list, or goes by that list for the latter" is "and the next run finds the
  former on the PR's list, as a rule, or goes by that list for the latter", and
  "the next run finds them on the PR's list, and they do not count towards
  `top-n` then" is "the next run finds them on the PR's list, as a rule, and
  they do not count towards `top-n` then": as a rule. One taken off the list by
  hand before reviewing is on no record, and may be asked again; one who has
  submitted a review is passed over as having reviewed. In `DESIGN.md`, the
  bullet of §11 on a run that leaves no record said of a comment whose answer is
  not known that its requests are on no record; a dated note sets it right.
- One sentence was added, on the reviews waiting: they are counted on 1,000 open
  PRs at most and with the PR being scored left out, as the code reads ten pages
  of a hundred and leaves that PR out.

In the rules of the lookup step and in the list of what the `workflow_run` form
does not cover, which the README gives in short and `BEHAVIOUR.md` in full:

- On the times: "closed after the run was created" and "closed after it" read
  "at or after" in three sentences. A PR closed in the very second in which the
  run was created can be a second candidate on the branch, and is one for which
  the lookup hands nothing on.
- On the candidate that is handed on: "One such PR, with the head commit of the
  run" is "One such PR that is open, with the head commit of the run": "that is
  open" was added. A number is handed on only for a candidate that is open, that
  has the head commit of the run, whose head repository is named, and that has
  no rival.
- On a head repository not named: "— its fork is gone —", in the rule on what
  may have started the run, is "— its fork may be gone since —", and in the item
  on the five shapes "its fork being gone" is "its fork may be gone since". The
  same words are changed the same way in the comment of the lookup step, which
  `workflow-example-workflow-run.yml` holds and the README shows in its block
  for the listener, and with them the lines of `tests/test_workflows.py` that
  hold that comment. The listing says that no head repository is named, and not
  why: a fork deleted since is one way, and none was seen. In the item on the
  five shapes, "where the one PR that may have started the run does not say
  which repository its head is in" is "where the one PR that may have started
  the run has the run's head commit and does not say which repository its head
  is in": that shape is given only where the one candidate has the head commit
  of the run; without it the one candidate answers `none`.
- On what does not change: "What does not change, once the run exists:" is "What
  does not change, once the run exists, whatever is pushed to or closed after
  the run was created — but for a PR closed before the run was created and
  opened again since, which counts as open at the time:". A PR closed before the
  run was created and opened again since counts as a candidate, as the list of
  what the `workflow_run` form does not cover says, and is one more than were
  open when the run was created. So does one opened in the very second in which
  the run was created, as the end of the item says; it does not say "only" for
  that.
- On the fields of the listing: "and each field has to be a string or absent" is
  "and each text field has to be a string or absent". The number of the PR has
  to be a whole number.
- On a branch without the signal file: "Until the file is there, a push starts
  no signal either." is "Until the file is there, a push starts no signal
  either, unless the PR itself adds it", as the README says where it tells which
  branches need the file.
- On the two sentences next to it, in the README: "so a PR against a release
  branch that does not have the file starts no signal — it brings the file along
  only if the PR itself adds it — and gets no recommendation" is "… starts no
  signal — unless the PR itself adds it — and where it does not, gets, as a
  rule, no recommendation", and "As far as the listener goes, a PR that changes
  the file can only do without a recommendation" is "As far as the listener
  goes, a PR that changes the file is as any PR is to each signal run: the
  changed definition decides which activities start one — others, or none — and
  the listener takes a run of the signal workflow only under the name it knows,
  started by a pull request and ended successfully; where the changed definition
  gives it anything else, no lookup starts, and the PR goes, as a rule, without
  a recommendation". The first left open whether a PR that brings the file along
  can be recommended for — it can: the listener is on the default branch — and
  the second said of a PR that changes the file that it can only do without one:
  where the signal run it changes is one the listener takes — under the name it
  knows, started by a pull request, ended successfully — the lookup starts as
  for any PR, and whether a recommendation comes of it is by the lookup's rules
  and the action's; and the definition the PR changed is the one that runs, so
  it may have the signal started at other times, or not at all. In both, "as a
  rule": where another PR on the PR's branch, at the PR's head commit, started
  the run, was pushed on and closed before the run was created — at another head
  now, it is neither a candidate nor a rival — the lookup can hand the PR on
  (`BEHAVIOUR.md`: "What is left altogether is two cases").
- On the same second: "A PR opened in the very second in which the run was
  created, and one opened later, are the next item's." is "A PR opened later is
  the next item's." A sentence added after it says that one opened in that same
  second is a candidate.
- On rivals, and on the answer that is a closed PR: "were it the one, it was
  open when the run was created and was closed right after, before anything was
  pushed" is "were it the one, either the times are off by a moment — it was
  open when the run was created and closed right after — or the run was made
  late, created only after it was closed; nothing was pushed in either case": a
  run can be made late, created only after the PR that started it was closed, as
  the README says of a run made late. And "One closed since the run was created,
  and no other: that one, closed or merged in the meantime, and nothing is
  written" is "One closed since the run was created, and no other, with the
  run's head commit and its head repository named: that one, closed or merged in
  the meantime, and nothing is written — without the commit, it comes under none
  with it, next; with the commit and no head repository named, under `unknown`,
  among the five shapes below"; and in the list of the five shapes, "then those
  of them with the run's head commit; `closed:<n>`;" is "then those of them with
  the run's head commit, a list that may be empty; `closed:<n>`, the one
  candidate there is, closed since the run was created, with the run's head
  commit and its head repository named": by the script, `closed` needs the head
  commit and a named head repository, and the second list of `several` can be
  empty.
- On the run of a push: "the push starts a run of its own, and that one
  recommends" ends "recommends where its lookup finds the PR", and "the run of
  the push follows and updates the comment" is "the run of the push follows, as
  a rule, and, where its lookup finds the PR and it writes, updates the
  comment". A run that arrives while one of its group is waiting takes its
  place. And "Nothing happens on that run when the push is before the lookup:"
  is "Nothing happens on that run when the push is before the lookup and the
  lookup hands no PR on:", and "whose files it reads as they are by then — the
  pushed ones;" is "whose files it reads as they are by then — as a rule the
  pushed ones; a push that a later reading of the PR finds makes it read them
  again, or stops the run; one that comes after the last reading is not seen,
  the recommendation being for the head read before it; the run of the push
  follows, as a rule, and, where its lookup finds the PR and it writes, updates
  the comment." The lookup can hand a PR on after a push before it — one pushed
  over and back —, and a run that finds a push by a reading of the PR makes it
  read the files again, or stops the run; one that comes after the last of those
  readings is not seen, and leaves the recommendation as it was made, for the
  run of the push to update.
- On the run of a push once more: "After the lookup the run goes on to the PR"
  is "After the lookup, where it hands the PR on, the run goes on to it": the
  job with the write token starts only where the lookup hands a number on.
- On duplicate comments: "the next run leaves one comment of this action" is
  "the next run that writes leaves one comment of this action, as a rule", and
  where the sentence ended "a delete that fails only reported", it goes on "— a
  later run that writes tries again on whatever is left": a delete can fail
  again, and one that failed may have been carried out all the same.
- On a PR closed by the time the action gets to it: "before each review request
  that follows a first, and once more before its comment" is "before each review
  request that follows a first, and, where it sent a review request, once more
  before its comment". That reading is made where a request was sent on the run,
  whatever GitHub answered to it: a refusal counts, and a dry run, which sends
  none, does not ("A request takes time", in `BEHAVIOUR.md`).
- On module paths: "a file that lives elsewhere on the other branch falls
  outside every module" is "a file whose path is under none of the modules of
  that branch falls outside every module". The modules are prefixes of paths,
  taken from the branch the action reads — the default branch in this form: a
  file that is not on that branch is in a module all the same where its path
  runs under a prefix.
- On a second PR from a branch: "Only the author can, or someone who can push to
  the PR's repository: a PR from another repository is never a candidate, nor a
  rival." is two statements now, as the script and GitHub's documentation have
  them. A second PR from the same branch can be opened by whoever may open a
  pull request from it — as a rule its author, or someone else with write access
  to the branch. And a PR is left out where the listing names a head repository
  for it other than the one the run's head is in; one for which it names none is
  counted, as the rule says.
- On the sample of the lookup: "none of the runs it was tried on had two PRs on
  one branch" names the runs of the two Apache repositories, tried read-only on
  a laptop, and says what their listings gave: in none of them did a listing
  give two PRs on one branch. The README says now only that the listing was not
  seen to miss any other, with pointers to `BEHAVIOUR.md` and here; the rule on
  what a complete listing makes of a rival is in `BEHAVIOUR.md`. The live runs
  on the fork did answer `several`.
- On a PR closed before the run was created: "One closed before the run was
  created did not start it: it is not counted" is "One closed before the run was
  created, and not opened again since, is taken not to have started it: it is
  not counted as a candidate". It may have started it, where the run was made
  late; and "and not opened again since" is there as the sentence after tells of
  one that was opened again. On one opened again since: "that can cost a run its
  recommendation, and cannot have the wrong PR written to" is "that can cost a
  run its recommendation". The clause did not hold: where the PR that started
  the run reads as closed before the run was created, at another head commit,
  the one opened again is left as the one candidate where nothing else on the
  branch counts, and is handed on, on a complete listing, where it is open now,
  has the run's head commit, its head repository is the one the run names, and
  there is no rival. On the late run: "For it to happen, two PRs have to be open
  on one branch and the listing has to miss one of them" is "That the listing
  leaves a PR out changes that only where the PR is one that would have kept the
  lookup from handing the other on: a candidate, one that counts as open at the
  time, or a rival — one put after the run by its opening time, whatever its
  state and its head now, or one put before it by its closing time that has the
  run's head commit now. That is, as a rule, the PR that started the run; where
  that one is neither — closed before the run was created, at another head,
  whether the listing has it or not — the other one is handed on on a complete
  listing as well; the PR that started the run being on the listing again by
  itself changes nothing, and only where another PR that counts is left out does
  the listing make the difference." A listing that leaves a PR out makes a
  difference only where that PR would have kept the other from being handed on:
  a candidate, or a rival of either kind. The other may be one that was closed
  when the run was created and has been opened again since; where the PR that
  started the run would not have kept it — closed before the run was created, at
  another head — the other is handed on on a complete listing as well, and only
  another such PR, left out, makes the listing the cause. And "open at the time
  and with the run's head commit now, that other one is written to" is "open now
  and at the time, with the run's head commit now, its head repository named,
  and nothing else that counts (a second candidate or a rival), the lookup hands
  that other one on; the action writes to it as to any PR — nothing to a draft
  by the time the action first reads it, and no recommendation to one closed by
  then, or to one with no files or nobody to recommend, and nothing to one
  opened by a bot.": a number is handed on for a PR that is open, and only where
  it is the one candidate and there is no rival; whether anything is written is
  for the action to say, as for any PR — nothing to a draft by the time the
  action first reads it, and no recommendation to one closed by then, or to one
  with no files or nobody to recommend, and nothing to one opened by a bot.
- On a fork deleted while the run waits: "One way it does is known: a PR whose
  fork is gone is not on it. So the PR that started the run is not found once
  its fork is deleted while the run waits, and the run ends with a note and no
  recommendation." is "One way it does, as far as seen: a PR whose fork is gone
  is not on it (`CHANGELOG.md`, under "The listing by head, what a run lists,
  the search"). What happens once the fork of the PR that started the run is
  deleted while the run waits was not seen. The lookup fails the job if the run
  says no head repository by then; if it says one still, and a valid listing is
  without the PR and names no other PR that would be handed on, the run ends
  with a note and no recommendation." Seen is that 24 closed PRs whose fork is
  gone were not on the listing by head. What the run says of a head repository
  once its fork is gone was not observed; where it names none, the lookup stops
  before it lists; and the run ends with a note only on a listing that is valid
  — one that fails, or that comes back other than a list, fails the step.
- On the late run once more: "and the two recommend for the same files, the PR's
  base branch being neither changed nor rewritten in between: one comment,
  edited in place, and nobody asked twice" is "and where the two score the same
  list of files (each gets as far as its files at the same head, the PR's base
  branch staying as it is in between, tip included, and GitHub's list of them
  the same in both), they recommend for those: one comment, which the later run
  edits in place where it writes and finds it, and nobody asked twice as far as
  the record of the comment goes". The listener passes the number of the PR on,
  not its head: a push between the readings of the two runs gives them two
  heads. The same head and the same base branch can be another diff: the action
  reads the files again when the tip of the base branch moves, an ordinary
  advance that moves the merge base included ("the base branch moved: so may the
  merge base have", a comment of `reviewer_recommender/action.py`), and where
  GitHub's list of the files comes back short and not empty at the last reading,
  and the PR is not found changed on it, it scores the files it has, and
  recommends where there is anybody to recommend. So "the same in both" is a
  condition of its own, and not one that follows from the two before it: that
  two lists are equally short does not say that they hold the same files. And
  the later run edits the comment in place only where it writes and finds it. A
  stopped run does not always get its record on a comment.
- "The other is open at the run's commit, which a run of its own comes for as
  well" is "The other is open at the run's commit, which a run of its own can
  come for as well": a run comes for a PR only where the signal runs for it —
  the branch it targets has the signal file, or the PR itself adds it.
- On the late run, the first case: "the first is neither a candidate nor a
  rival, and the other is written to." is "the first is neither a candidate nor
  a rival. Is the other then the one candidate, open, with the head commit of
  the run and its head repository named, and is there no rival, its number is
  handed on; the action writes to it as to any PR — nothing to a draft by the
  time the action first reads it, and no recommendation to one closed by then,
  or to one with no files or nobody to recommend, and nothing to one opened by a
  bot." The lookup hands the other PR's number on only where it is the one, by
  its rules; what the action then writes is by its usual rules, and a PR closed,
  or made a draft, after a reading found it open may still get the comment that
  says the run stopped ("A PR that is not open any more", in `BEHAVIOUR.md`),
  where no comment of another run's shows in the meantime.
- On the replay: "another PR was written to in none of the 3,060 cases" is here,
  under "Two PRs on one branch: the rival rule weighed", as "another PR's number
  would have been handed on in none of the 3,060 cases": it was a replay, not a
  run — on each case only the lookup's code was run, and what it counted was
  whose number the lookup handed on, not what the action would have written. In
  the same way, there, with these words; the digest of the replay in
  `BEHAVIOUR.md` keeps to the same terms: "written to the PR that started the
  run; written to another" is "the number of the PR that started the run handed
  on; another PR's number handed on"; "nothing written where that PR was alone
  on its branch and open", "nothing written where it was closed by then, as it
  should be" and "nothing written where another was open on the branch too" are
  "nothing handed on where …" each; "what it would have written to was set
  against the PR the run was taken to start from" is "the PR whose number the
  lookup handed on was set against the PR the run was taken to start from", and
  a sentence added after it says that the action did not run; "another PR would
  have been written to for two at each setting" is "another PR's number would
  have been handed on for two at each setting"; "written to the right PR",
  twice, is "the right PR's number handed on"; "no rule wrote to a wrong PR" is
  "no rule handed another PR's number on"; and "nothing is written to, and the
  run ends with a note" is "nothing is handed on, and the run ends with a note".
- "asks for reviewers for them", in "What is written in a wrong case would be
  right for the PR written to — the action reads its files and asks for
  reviewers for them — and the PR that started the run would get none from that
  run" and in "What is written is right for it — the action reads its files and
  asks for reviewers for them — but it is a recommendation that no event of that
  PR asked for", is "recommends reviewers for them" each: reviewers are asked
  for only where `request-reviewers` is on, as it is by default; the comment is
  where the recommendation is made.

### Sentences split, or reworded, as the dated evidence moved

What had its date in it went to the headings named under "Where the dated
evidence went" below. How the sentences it was in read now:

- On the default branch, under "Usage as a GitHub Action": the clause after the
  colon, "checked on 2026-11-25 and 2026-11-26, nothing ran while the file was
  only on a branch that was not the default one", is here in full, under "Which
  branch a workflow file has to be on"; the README keeps the rule alone.
- On the two rows about forks in the trigger table: "what there is, is a count
  on apache/iotdb on 2026-11-26" is "what there is, is a count on apache/iotdb,
  in `CHANGELOG.md` with its date"; (see "What has been run on GitHub") went
  with the date. The count is here under "Runs of pull requests from forks on
  apache/iotdb".
- On what a run lists as its PRs: the first of the two sentences, "and of the
  latest 60 runs of `pull_request` events in each of the two repositories
  (2026-11-27), every one from a fork, none listed any", is, in `BEHAVIOUR.md`,
  "and for a PR from a fork it lists none, as far as seen"; the second, "What it
  lists for a PR from a branch of the repository itself was not looked at", is
  here word for word. Both are under "The listing by head, what a run lists, the
  search".
- On the listing by head: three sentences — "On 2026-11-27 it had all 60 PRs
  tried in each of the two repositories, in under three seconds each, those
  whose head branch is gone since included.", "A PR whose fork is gone is not on
  it: of 24 such, looked for the same day, none was.", and "The search for the
  head commit had the 60 that day as well; the day before, it had left out one
  of twelve closed PRs from forks of apache/iotdb." — left the README and
  `BEHAVIOUR.md` for here, under "The listing by head, what a run lists, the
  search", each with its day. The second has in `BEHAVIOUR.md` one sentence in
  its place, "A PR whose fork is gone is, as far as seen, not on it"; the first
  and the third have none.
- On PRs with a merge conflict: the clause "(seen on the fork on 2026-11-26: no
  signal for either of two PRs that GitHub reports as conflicting)" is here
  under "Pull requests with a merge conflict on apache/iotdb", as "Seen on the
  fork: no signal for either of two PRs that GitHub reports as conflicting", and
  the count after it, "on 2026-11-26, 187 of the 326 open pull requests of
  apache/iotdb were in conflict, 27 of the 104 opened in the previous 90 days",
  as a sentence of its own and but for a capital letter; `BEHAVIOUR.md` points
  here for the count.
- On a PR with a merge conflict: "The recommendation comes when the author has
  resolved the conflict and pushed, which starts one." is "Once the author has
  resolved the conflict and pushed, it is as for any PR: the push starts a
  signal as any push does, and whether a recommendation comes of it is by the
  lookup's rules and the action's." The push starts a signal as a rule only, as
  the README says where it comes to the two files; the lookup may answer
  `several` or `none`, and the action may find nobody to recommend. And before
  it, in the same bullet, "GitHub starts no `pull_request` workflow for it (…),
  so there is no signal." is "GitHub starts no `pull_request` workflow for it,
  so it starts no signal of its own — as a rule, none at all: another PR on its
  branch can start one, and by it the PR is as any PR to the lookup and to the
  action, neither of which looks at whether it merges.": a PR with a conflict is
  not outside what the form covers altogether — handed on by the signal of
  another PR on its branch, it is written to as any PR is.
- On what is written to a PR handed on, which the old README did not say: the
  list the README and `BEHAVIOUR.md` give ends "or to one with no files or
  nobody to recommend, and nothing to one opened by a bot": the action ends at
  once for a PR whose author it takes for a bot, before the files are read.
  `BEHAVIOUR.md` has the rule ("A PR opened by a bot").
- On release branches laid out differently: the layout stays in `BEHAVIOUR.md`;
  the clause "on 2026-11-26 the files of 8 of the 9 pull requests open against
  them lay entirely outside the modules of master, so the recommendation is "low
  confidence" from the start" is here under "Release branches of apache/iotdb
  laid out differently", set right there: "of master; where a recommendation is
  made for such a PR, it is "low confidence" from the start" — the eight were
  counted by their files, and low confidence is said of a recommendation where
  one is made.
- On a PR whose signal run waits for an approval: "the recommendation waits with
  it" is "as a rule, the recommendation waits with it", and, where the README
  tells of ASF repositories, "and the recommendation starts with it" is "and, as
  a rule, the recommendation starts with it": whether a recommendation comes is
  by the lookup's rules and the action's, a signal of another PR on the branch
  being able to bring one before the approval. In the table that compares the
  two forms, "recommended when the approval is given" is "recommended, as a
  rule, when the approval is given"; in the row on a PR from a fork whose
  workflows never run, "nothing" is "nothing, as a rule"; and "nothing until the
  conflict is resolved" is "nothing, as a rule, until the conflict is resolved".
- On the listing lag: "That the listing lags was not seen: on 2026-11-26 each of
  seven PRs just opened in four busy public repositories was in the list of the
  newest open PRs when checked 7 to 32 seconds after it was opened, as it was in
  the search." is, in `BEHAVIOUR.md`, "That a listing lags was not seen, on the
  list of the newest PRs and on the search (`CHANGELOG.md`)." The observation is
  here under "The listing lag". The sentence before it, "The listing is asked
  for once: the run ends with a note and no recommendation, and only a later
  event brings one", is "The listing is asked for once: as a rule, the run ends
  with a note and no recommendation, until a later event, or a re-run of the
  run, brings one": the lookup step is run again by a re-run of the run, and
  lists the PRs then; a listing that comes back late or short can end in another
  PR of the branch being handed on, as the item on the late run says.
- On two cases of the tests of the lookup step: "two PRs of one repository
  (2026-11-27)" is "two PRs of one repository"; the day is here under "Two cases
  of the tests of the lookup step".
- In the comment of the lookup step, which `workflow-example-workflow-run.yml`
  holds and the README shows in its block for the listener, three observations
  stood with their days. "Of the latest 60 runs of pull request events in each
  of two repositories (2026-11-27), every one from a fork, none listed any." is
  "for a pull request from a fork, as far as seen, it lists none", joined to the
  sentence before it, which ended "the one that started it." and now ends "the
  one that started it — for a pull request from a fork, as far as seen, it lists
  none"; "it left a pull request from a fork out now and then — of twelve closed
  ones looked at on 2026-11-26, one; of twelve in each of two repositories a day
  later, none — and one left out is one candidate the fewer" is "it left a pull
  request from a fork out now and then, and what that costs is not known of the
  one left out: one that would have kept another on that branch from being
  handed on — a candidate, or a rival — or one that changes nothing": one left
  out may be a candidate, or a rival, and so one that would have kept another PR
  on the branch from being handed on, or one that changes nothing; and "Nor, as
  far as seen, is one whose fork is gone since: of twenty-four such, every one
  closed, looked for by their head in two repositories (2026-11-27), none was on
  the listing." is "The listing by head leaves out, as far as seen, one whose
  fork is gone since", said of the listing, as its count said; and "Were the one
  that started the run gone from the list, another on that branch is taken for
  it, and written to." is "So may the one that started the run be gone from the
  list: handed on by the rules above, another on that branch may be taken for it
  instead; what is written to it is for the action to say, as for any PR." The
  comment had the other PR written to: the lookup hands its number on by its
  rules, and what the action writes to it is by the action's own. And in its
  comment on the rivals, "were it the one, it was open when the run was created
  and was closed right after, before anything was pushed" is "were it the one,
  either the times are off by a moment — it was open when the run was created
  and closed right after — or the run was made late, created only after it was
  closed; nothing was pushed in either case", as `BEHAVIOUR.md` says. Their
  counts are here under "The listing by head, what a run lists, the search" as
  well, each with its day.

### Reference and headings

- Here, in this record: "the one above" is the lookup in
  `workflow-example-workflow-run.yml`; "the file above" is
  `workflow-example-signal.yml` as it stood at that commit in the sentence on
  the signal, and `workflow-example-workflow-run.yml` in the one on the laptop
  trial; "as above" is the `find` job of `workflow-example-workflow-run.yml` as
  that file stood at `af4c357` in the old description of the listener — its
  lookup was a search for the head commit then —, and in the comparison with the
  laptop trial, here, it still reads "as above"; in the bullets on the listing,
  "the same day", "that day" and "the day before" name their days; the reference
  to the section "Behaviour" names `BEHAVIOUR.md`; and (see "What has been run
  on GitHub") is (see "Runs on GitHub" above).
- Here as well, in the account of the run at `896a82b`: "it does not tell its
  comments by who wrote them ("Behaviour")" is "it does not tell its comments as
  that version did, by the heading and the author — the author of any bot
  account where it could not read the account behind the token — but by three
  things: the account behind the token, the heading, and the line this action
  ends a comment with ("Behaviour", in `BEHAVIOUR.md`)". That version did look
  at who wrote a comment; what it did not ask for is the line this action ends a
  comment with.
- In `BEHAVIOUR.md`, "this page shows the files as they are" is "the README
  shows the files as they are", and the reference to "Inputs" is to "the Inputs
  table of the README".
- In the README, "Backtest of 2026-11-25." was the first sentence of the
  backtest, which had no heading of its own; the heading of the backtest is
  "Backtest results" there and the date itself here. The comment on the backtest
  command in "Local usage" no longer says "at the top of this page" but
  ("Backtest results" above); the command has no "--before 2026-11-25T00:00:00Z"
  any more, as the day it named is that of the backtest recorded at the top of
  this file, whose command it stays in; and "What has been run on GitHub" is
  "What has run on GitHub".
- In the README once more, "See `DESIGN.md` for the design rationale, the
  backtest and its limits." is, at the end of the backtest, "Protocol and
  caveats in full: `DESIGN.md` §5 and §7. The run itself, with its date:
  `CHANGELOG.md`.", and the list under "Layout".

### Where the dated evidence went

The evidence that had its date in the old README is here under that date: the
backtest and the runs on GitHub at the top, and the rest, from "Which branch a
workflow file has to be on" to "Two cases of the tests of the lookup step", by
its headings. One count stayed in the README, for what it tells a reader: the
PRs against a branch other than the default one, which say how much the limit of
the vendored form matters. It had no date in the old README; the day it was
counted is here, and the README points to it. The replays of the two rules of
the rival are here in full; the README says of each rule what it costs and
points to `BEHAVIOUR.md` for their numbers, and to here. The sentences the rest
of it was in are under "Sentences split" above.

## What has not run on GitHub

As of 2026-11-29, the day of the last run. Not run on GitHub so far:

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

### Where the tests ran

Until 2026-12-09 the tests ran on macOS, with its bash 3.2.57, and on no other
system: on Linux, with the bash 5 of a GitHub-hosted runner, the lookup step
had run in the runs above and no test had. Since that day they also run on
Linux, in the CI of the repository that develops the action
(`.github/workflows/ci.yml`): on every push to its `main` and on every pull
request, in two jobs — with the `python3` of the runner and with Python 3.10,
the oldest version the repository says it needs — against a fake GitHub on
localhost, as on the laptop. The runs in the CI of the pull request, on the
commits that changed code, tests or the workflow, all on Ubuntu 26.04.1 LTS
(runner image 20261129.15.1, bash 5.3.9, jq 1.8.1, gh 2.106.0, git 2.56.1):

| Commit | pytest | Python 3.14.4, the `python3` of the runner | Python 3.10.22 |
|---|---|---|---|
| `65bdba4`: the workflow added, the tests as they were | 8.3.5 | 789 passed | 258 failed, 531 passed |
| `11d8f6a`: the cause below fixed, three tests added | 8.3.5 | 792 passed | 792 passed |
| `f4ca5be`: pytest 8.4.2 | 8.4.2 | 792 passed | 792 passed |
| `6a6bcb8`: only a `Z` that ends a time replaced, three tests added | 8.4.2 | 795 passed | 795 passed |
| `30f7c9a`: the hour alone read on Python 3.10, git given the date as the tool read it, two tests added | 8.4.2 | 797 passed | 797 passed |
| `5236e5f`: the date of `--before` read into UTC before git is given it, one test added | 8.4.2 | 798 passed | 798 passed |
| `5fde84b`: the docstring and a comment of the new test corrected, no test changed | 8.4.2 | 798 passed | 798 passed |
| `017634c`: the second half of that test asserted on every Python, no test added | 8.4.2 | 798 passed | 798 passed |

The commits that changed the documents alone are left out of the table. They
passed as well, on each leg: `66eb9cb` with 795; `ecba649`, between `30f7c9a`
and `5236e5f`, with 797; and `412481d` and `e2a0535`, after `5fde84b`, with
798.

The 258 had one cause, in the action and not in the workflow. git, since 2.45,
prints the date of a commit made in UTC as ending in `Z`;
`datetime.fromisoformat` reads no such ending on Python 3.10, and does since
3.11. `git_log` caught the error and left the commit out, so on Python 3.10 a
commit dated so dropped out of the history, and nothing in the log said so.
The commits the tests make carry, as a rule, the zone of the machine, which on
the runner is UTC. The log of that leg has the action's line
`history: 0 commits by 0 accounts` 264 times, and that line with no other
count. The command-line tool's `--before` and the backtest's `clone_head_date`
raised on such a date instead. Since `11d8f6a` the three read the date through
`parse_time`, which the dates of the API went through already.

`parse_time` at `4744686` replaced every `Z` of a stamp by `+00:00`, and
`11d8f6a` gave it the date of the command-line tool's `--before` as well. For a
time in UTC that is right; for two other forms of `--before` it changed the
tool, which had read the date itself until then, on Python 3.11 and later and
on the parser of Python 3.10 alike (the message of `6a6bcb8` names the former
only). `2026-12-09Z`, refused at `4744686`, was read as the midnight of that
day in UTC, while git, given the same text, takes that day at the hour of the
run. `2026-11-08Z09:10:11+00:00`, read at `4744686`, was refused. Since
`6a6bcb8` `parse_time` replaces only a `Z` that ends a time, and leaves every
other to the parser. At `6a6bcb8`, for 22 spellings of `--before`, from the
canonical to the malformed, the command-line tool named the candidates it named
at `4744686`, returned what it returned and raised the class it raised — the
candidate names, the return code and the class of the error were compared, not
the whole of the output — on Python 3.11 and 3.13 for all of them, and on the
parser of Python 3.10, tried in the shape of 3.9's, for 9; the other 13 differ
by what `11d8f6a` set right alone, that a time in UTC — in `--before`, or in
the date of a commit of the history — is read instead of raised on, and the
commit is not left out. The backtest and the tuning script read their `--before`
through `parse_time` at `4744686` already. Of 44 spellings of a timestamp,
`parse_time` at `6a6bcb8` differs from `4744686` in these, none of them ISO
8601. On every version it reads a `Z` between the day and the time, which was
refused, and refuses a day followed by `Z`, which was read as the midnight of
that day. On Python 3.11 and 3.13 it also refuses a date written without
dashes, or a week date, followed by `Z` (`20261103Z`, `2026-W45-3Z`), which
were read. On the parser of Python 3.10, tried in the shape of 3.9's, it also
refuses a space before the `Z` (`2026-11-03T07:04:59 Z`) and a hyphen between
the day and the time, which were read.

The gate of `6a6bcb8` asked for a colon, so a time of the hour alone
(`2026-11-08T12Z`) was left to the parser. Python 3.11 and later read it; on
Python 3.10 it was refused, by the backtest and the tuning script too, which
had read it at `4744686`. A stamp that is a lone `Z` reached `stamp[-2]`, an
`IndexError`, where the action turns only a `ValueError` into an error of its
own. Since `30f7c9a` a `Z` is replaced when it ends digits that follow a
character which is neither a digit, the minus before a day nor the `W` of a
week. Of the 44 spellings, a lone `Z` gives another result than at `6a6bcb8`
on every version — `ValueError` where `6a6bcb8` raised `IndexError` — and the
three with the hour alone and a `Z` (`2026-11-03T07Z` is one) give another on
Python 3.10: they are read again.

The command-line tool read `--before` twice: itself, for the date the window is
counted back from, and git, for the bound of the history, which was given the
text. git does not read every form the tool does (git 2.56, on a clone with a
commit an hour): a day alone (`2026-11-08`), or a day with a time it does not
read (`2026-11-08:12Z`), is to git that day at the time of the run; a time
without a zone (`2026-11-08 12:30`) is by the clock of the machine, where the
tool takes it as UTC. So the history was bounded elsewhere than the window was
counted from, and a commit made after the date as the tool read it could come
in: with `--before 2026-11-01` and a window of seven days, one made that day
at 04:00 UTC, after the midnight the tool read. That was so at `4744686` on
every version of Python. Since `30f7c9a` the tool gives git the date as it read
it, the form it has always given the start of the window, and since `5236e5f`
in UTC, which git reads as it is, to the second (the next paragraph). Of 42
invocations of the tool, with 36 spellings of `--before` (six of them tried
with a window of seven days and with the default one), on Python 3.11 and 3.13
with the machine on UTC and on UTC+8, one gives another result than at
`4744686`, the one above; against `66eb9cb` there is one more, `--before Z`,
which raises `ValueError` instead of `IndexError`. On the parser of Python
3.10, tried in the shape of 3.9's, eight more differ from `66eb9cb`, all with
the hour alone, which were refused and are read. The action and the two scripts
give `git_log` the time of the API, or nothing; they are not touched.

The form `isoformat()` writes was not one that git reads alike in every case.
It writes an offset as Python read it, and git does not read an offset with
seconds, or with a fraction of a second, as Python does (git 2.56, on a
repository with a commit every 15 seconds). An offset with seconds and no
fraction it reads by its hours and minutes. `--before 2026-11-08T20:30:00+08:00:30`
is 12:29:30 UTC, and git read 12:30:00, from the text as written and from what
`isoformat()` writes of it alike. An offset with a fraction of a second, as
`isoformat()` writes it with six digits, it reads as another moment, which
depends on the digits of the fraction:
`--before 2026-11-08T11:58:00.125+00:01:00.125`, which Python 3.11 and later
read and Python 3.10 refuses, is 11:57:00 UTC, and git read the text as
written as 11:57:00; `isoformat()` writes the offset as `+00:01:00.125000`,
and given that git read 12:49:00; with `.025000` in place of `.125000`,
02:49:00. From `30f7c9a` that was so at both ends of the window, and a commit
made after the date came in: a defect that `30f7c9a` brought in. At `4744686`
the end of the window was the text as written, which git read as 11:57:00; the
start of the window was written by `isoformat()` there as well, and read as
12:49:00. The offset with seconds was read as 12:30:00 at `4744686` as well.
The message of `5236e5f` says that git takes the hours and the minutes of an
offset only. That is so of an offset with seconds, not of one with a fraction
of a second; the docstring of the new test said the same until `5fde84b`.
Since `5236e5f` the command-line tool reads `--before` into UTC once and
gives git both ends of the window with `+00:00`, which it reads as it is, to
the second. `collect_history` is not touched: the other callers give it a
reference in UTC already — the action and the backtest the time at which the
PR was created, the command-line tool without `--before` and `gen_codeowners.py`
the time of the run. (The message of `5236e5f` says that the action and the
scripts give it the time of the API.) The help of `--before` says since the
same commit that a time without a zone is taken as UTC and a date without a
time as its midnight in UTC. None of the 42 invocations has an offset with
seconds or with a fraction of a second, so they all give what they gave at
`30f7c9a`.

Left as it is: git leaves out a fraction of a second, so at the start of the
window a commit made up to a second before it can come in. That is so wherever
the start has one: for `--before` with a fraction of a second, and in the runs
whose reference is the time of the run — the command-line tool without
`--before`, and `gen_codeowners.py`. The action and the backtest give the start
the time at which the PR was created, which has no fraction. That is so at
`4744686` as well.

The second half of the test of `5236e5f` asserted the candidates only where
the tool's own parser read an offset with three digits of a fraction, and
asserted the error where it did not, as on the parser of Python 3.10, tried in
the shape of 3.9's. A parser that came to refuse the spelling on any version
would have kept the test green, with git's reading of the date unchecked. Since
`017634c` the test asserts on every version, with an offset of six digits:
`--before 2026-11-08T11:58:00+00:01:00.125000` is 11:56:59.875 UTC. The parser
of Python 3.10 reads it, and git read it as 12:49:00; at `30f7c9a` the answer
was dave, and erin's commit was left out. A tool whose parser refuses an offset
with a fraction of a second passes the test as it was until `017634c`, and
fails it since.

Found in the same review, and not changed; both are so at `4744686`. A fraction
written after an hour or a minute is read as a fraction of a second:
`--before 2026-12-09T18.750Z` is 18:45:00 by ISO 8601, and Python 3.9, 3.11 and
3.13 read it as 18:00:00.750, as do the backtest and the tuning script, which
read their `--before` through `parse_time` at `4744686` already. The
command-line tool does so on every version on this branch. At `4744686` it did
so as well, on every version without the `Z` and on Python 3.11 and later with
it; with the `Z` it raised on the parser of Python 3.10. That is one error that
the branch has turned into this reading. There is a second, for the two
scripts: a `Z` between the day and the time, as in `2026-12-09Z18.750+00:00`,
raised at `4744686` on every version, and since `6a6bcb8` they read it as
above. The command-line tool read that spelling at `4744686` already. And git,
2.56 on the laptop, does not read a bound of a year before 1970, or from 2100,
as written. On this branch the bound has been changed to UTC by the time git
is given it, and the year that counts is the one after the change. Of 19 dates
tried, 15 were taken as the same month and day in 2026, at midnight by the
clock of the machine. The other 4, written with 12 for the month and 30 or 31
for the day, were taken as that day in 2012. So the window falls elsewhere.
The dates the API gives are of neither kind, and the action has no input for a
date.

The README and `pyproject.toml` have named Python 3.10 as the oldest version
since the first commit, and before this workflow no test had run on it. The
action has run on GitHub with the `python3` of the runner, which on the image
of these runs is 3.14.

pytest 8.3.5, the version of the runs on the laptop, was kept for the first
two rows, so that of the tools pytest alone was the same as in those runs.
Beside the version of Python — the laptop has 3.11, the runner 3.14 and 3.10 —
the system differed, and with it the versions of bash, jq, gh and git:
3.2.57, 1.7.1, 2.88.0 and 2.56.0 on the laptop, and 5.3.9, 1.8.1, 2.106.0 and
2.56.1 on the runner. The message of `f4ca5be` says that the system alone
differed. pytest 8.3.5 lists Python 3.12 as the newest version it supports,
and the `python3` of the runner is 3.14; 8.4.0 is the first release of pytest
to support it, and the pin has been on 8.4.2 since `f4ca5be`. The runs on the
laptop stay on 8.3.5.
