# Behaviour in detail

What the action does in every case, the rules of the lookup step of the
`workflow_run` form, and what the tests cover. The README gives the short form
of each. Why it is done this way, round by round: `DESIGN.md`. What has run on
GitHub, and the counts and replays behind the statements here: `CHANGELOG.md`.

## What the comment looks like

The sample is in the README. What the lines outside the table say:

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

## Behaviour

- One comment per PR, edited in place on later runs. Should two runs have
  overlapped and each left one, the next run that writes edits the newest and
  deletes the earlier ones of this action — should a delete fail, it says so in
  the log, and a later run that writes tries again on whatever is left. Which
  comments are this action's is not guessed: with `GITHUB_TOKEN` every workflow
  of a repository writes as one account, and that account may edit and delete
  the comments of every account. A comment is taken for this action's only when
  GitHub says that the account behind the token wrote it, it starts with the
  recommender's heading, and it ends with the line this action puts there ("What
  the comment looks like"). Nothing else is ever edited or deleted: not a
  comment under the same heading by another account, not one the same account
  wrote for another workflow, unless it begins with that heading and ends with
  that line as well, and not one left by an earlier version of this action that
  has no such line, or is under the heading that version used, whatever is at
  its end. Where a comment of this action's is found as well, that one is edited
  as usual; where none is, the recommendation goes up as a new comment. The log
  names each one left alone that the account behind the token wrote under the
  heading this action uses, or the one an earlier version used. A comment
  written by that same account, with that line under the heading this action
  uses, is taken for this action's whether or not the line before it names a run
  ("What the comment looks like").
- A write that may have been carried out is not simply sent again. To post a
  comment and get no answer, or to be told "later": the action looks through the
  comments for the one of this run — after the last try as well — and sends the
  request again when it is not to be found. It looks once more after a short
  wait before each try that follows, as what GitHub carried out can take a
  moment to show: found at either time, the write is taken as done and not sent
  again. A comment that GitHub carried out and shows later than that is posted
  again, and once more should the second show as late: up to three comments of
  this action are on the PR then, until a later run that writes edits the newest
  and deletes the earlier ones, a delete that fails only reported (the first
  item of this section). A comment found after the wait went up at one of the
  tries sent by then, written on the reading of the PR made before the try that
  put it up: what changes after a comment is up is for the next run, as for any
  comment — a push starts one where the workflow runs on `synchronize`; a change
  of the base branch none, and the job is to be run again by hand. The comment
  asks for no review itself — the requests were sent before it, and are not sent
  again — and a run that comes for the PR finds it and edits it. For an edit,
  landed is that the comment is listed again with the text of this run in it. An
  edit none of whose three tries was confirmed, nor found after any of them,
  fails the job: no other comment is edited and no second one is posted, and the
  next run edits the first one. A try refused after one that got no answer
  settles nothing about that one — it may have landed, and the right to carry it
  out be gone since — so whether it landed is looked up then too: found, the
  write is taken as done; not found, the run fails on the failure that left it
  open. Can the comments not be read at such a moment, the job fails: better a
  red run than two comments. Before a comment is sent again after the wait,
  before another comment of this action's is edited, or a new one posted, after
  the one to be edited was found gone, and before a try that shows late, with
  the text of a try before the last, is edited to the text of the run (below),
  the PR is read again: closed, a draft, at another head or on another branch by
  then, no further recommendation is written; where a request of the run holds a
  place, or the run saw an earlier run's request that it could not confirm, the
  comment that says the run stopped is, and the log says whether the try before
  may have landed all the same. A try that shows late is up, and the log says
  so: the comment that says the run stopped is written over it, or, where no
  request holds a place and the run saw none of an earlier run's that it could
  not confirm, it stays as it is. That reading counts as the others do, with who
  has submitted a review read first while an earlier run's request is not seen,
  or one of the run's own is not confirmed: a request it shows is taken in, and
  the comment, and the comment that says the run stopped, are written as it
  shows them. What is looked for after an edit is then the text sent last; after
  a new comment, the text of any of its tries, the newest where more than one
  shows. A try that landed may show only to the look after a later one: it is
  then the comment of the run — posted once more, the comment would be up twice
  — and, up with the text of a try before the last, is edited, the PR read again
  before that edit, to the text as the reading before that edit shows it: the
  text sent last, or one with more of the requests; up with the text sent last
  already, it is left as it is. The others, and one that shows to no look of the
  run, are copies of the comment of the run, with the record as it was, until a
  later run that writes edits the newest and deletes them, a delete that fails
  only reported (the first item of this section). Should GitHub carry out an
  edit after one sent later — the answer to the first lost, the second sent
  after the wait — the comment has the text of the first: the run's own requests
  are on its record all the same, though one that only the reading in between
  confirmed is there as not confirmed, and so is an earlier run's request that
  only that reading showed: should either be taken off by hand with no review, a
  later run may ask again. Should GitHub carry the first out later still, after
  the edit of a later run, the comment has that first text, and the later run's
  requests are on no record, as for a run that failed before its comment. Should
  the recommendation of the run show only after the comments were listed for
  that comment, both are up — as for a comment that shows late, above — until a
  later run that writes edits the newest and deletes the other, a delete that
  fails only reported (the first item of this section); both end with the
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
- A review request is not repeated blind either. To ask for a reviewer and get
  no answer, or to be told "later": the action reads the PR's list of requested
  reviewers — after the last try as well, once more after a short wait before
  each try that follows, and after a try that is refused when an earlier one got
  no answer. Before that try is sent the PR itself is read again as well:
  closed, a draft again, pushed over, or made to target another branch in those
  seconds, no more is requested on this run and the recommendation is not posted
  (the item that begins "A request takes time"). That reading has the PR's list
  of requested reviewers too: the person on it, the request counts as made, and
  is not sent again. Requests seen on it since — of an earlier run, say, that
  could not confirm them, or a review since by one of those, read first while
  any is not seen — may by then take the `top-n` places: the request is then not
  sent again, and holds its place as one not known to have landed, for it may
  have. On the list, the request counts as made, and the log says that the
  answer did not confirm it. Not on it, the reviews are read before the request
  is sent again: GitHub takes a reviewer off the list as soon as they submit
  one, so one who reviewed in the meantime is off it though the request reached
  them, and asked again they would be told once more of a PR they have reviewed.
  One who has submitted a review — by those reviews, or by the ones read with
  the PR right before the try — is taken for reviewed, and not asked again. It
  is not said whether the request reached them: they are off the list for having
  reviewed, not for not having been asked. So, asked on this run, they hold a
  place like a request not known to have landed, and are set apart in the
  comment in the same way (next item). Neither, the action asks again, up to
  three times in all. Neither the last time either, it is not known whether the
  request reached GitHub: it may have, with the answer gone astray. The comment
  then neither claims the request nor calls it a failure. It says so and asks
  for the person to be added by hand, and the person holds a place towards
  `top-n`, set apart in the last line of the comment ("What the comment looks
  like"), so that no one else is asked in it. So it is when a later try is
  refused and the person is found on neither list: the one before it may have
  landed, and the request is one not known to have landed. The next run reads
  what became of the request: is the person on the PR's list of requested
  reviewers by then — as read before the files or at any later reading of the PR
  in that run, whoever put them there — or among those who have submitted a
  review, they count as asked from then on: one of the `top-n`, for good.
  Neither, and the place is theirs no longer: they are asked for like any other
  candidate, should they still rank high enough. That is done on a run with
  `request-reviewers: false` as well, or the reminder would be gone once the
  comment was updated, and on a dry run — not on a run that finds no files at
  any reading, or nobody to recommend, which ends before it; save that where the
  PR is found closed, or a draft again, by the reading after, one that found
  files at some reading and nobody to recommend at the last does it for the
  comment that says the run stopped, which a dry run does not post ("A PR that
  is not open any more"). Found neither and not asked again, the request stays
  on the record of the run as not confirmed all the same: it holds no place
  there, and a later run settles it by what it reads, for a review given after
  the last reading of the run shows only to a later one. What this costs: a
  request never seen stays on the record, so every later run reads the reviews
  for it, and one who is added by hand much later and then reviews takes the
  place as asked by the action; and a request that never reached GitHub keeps
  its place until a next run, and the `pull_request_target` example runs on no
  push, so there may be none — hence the reminder. A request that shows on the
  list at none of the next run's readings of the PR is not caught, and that run
  may ask for one reviewer more; one that shows at any of them — the first, one
  between its requests, one before a request sent again, the looks at the PR's
  list and at the reviews that tell whether a request whose answer went astray
  landed, the one before its comment, one before the comment is sent again or
  written in place of one gone, or the one that finds the PR changed — holds its
  place from then on. A request this run sends the same reviewer and GitHub
  refuses settles that request only: the earlier one may show yet, and the
  comment then says what is to be seen of them, not to add them by hand (as for
  any refusal, previous item). Should either list not be readable at such a
  moment, the job fails before the comment is posted: the comment would have to
  call the request made or not made without knowing which it was. A run that
  fails this way has posted no comment, so nothing it asked for is on a record —
  unless the moment is the one before the comment is sent again: a try before
  may have got the comment up all the same, and the log says then that whether
  what was asked for is on a record is not known. The log names those it asked
  for and those whose request it could not confirm, and the next run finds the
  former on the PR's list, as a rule, or goes by that list for the latter.
- Each reviewer is asked once per PR by this action, and at most `top-n`
  reviewers in all. Passed over, and named in the comment: who is on the PR's
  list of reviewers already, whoever put them there; who has submitted a review
  on it — GitHub takes a reviewer off that list as soon as they submit, so going
  by the list alone would have them asked again on the next push (a review of
  any kind counts once it is submitted, a comment-only one as well; one still
  being written does not); and whom this action asked on an earlier run, which
  it knows from the last line of its comment. The first two hold no place
  towards `top-n` — the second save for one whom this action asked for on that
  same run, the answer not confirming it (previous item) — the third does, and
  so does a request this action could not confirm. That line is the only record:
  delete the comment, and they may be asked once more. The same goes for a run
  that asked for reviewers and then failed before its comment was up: the next
  run finds them on the PR's list, as a rule, and they do not count towards
  `top-n` then, so a PR can come to have more than `top-n` reviewers asked for
  by this action, one more for each person such a run asked. A run that stops
  because the PR changed is not such a run, as a rule: where it posts its
  comment, that ends with the record (next item). A request of this run that it
  could not confirm, and that a later reading of the PR in the same run shows on
  its list, is taken as made, and the comment says so; one that a later reading
  shows among those who have submitted a review is taken as reviewed — not to be
  added by hand, which would tell them once more of a PR they have reviewed —
  and holds its place as one not known to have reached them before they
  reviewed. The other way round, a reviewer whose request could not be confirmed
  holds a place on the run that asked, landed or not; a later run holds it only
  where it sees the request or a review (previous item), and may ask them once
  more where it finds nothing left of the request.
- A request takes time, and gh waits before it sends a failed one again. So once
  a request was sent, before each reviewer that follows — asked for or not — who
  has submitted a review is read again, and then the PR: that is the last
  reading before the request. The PR is read once more before a request that is
  sent again after a wait, and once more before the comment, which reports on
  the requests: a run that asked for nobody reads nothing more there. Where an
  earlier run's request is still not to be seen, or a request of the run is not
  confirmed, who has submitted a review is read again first: a review takes the
  reviewer off the list, and one whose request is not confirmed and who has
  reviewed since is not to be added by hand. Closed, or a draft again, by then:
  the run ends there, with nothing more requested and no recommendation, and
  exit 0 — as for a PR found closed at the start. At another head, or made to
  target another branch: the same, and exit 1, with a message that says what
  changed. The reviewers were chosen for the PR as it was read, and a request
  cannot be taken back. In place of the recommendation, a comment is posted that
  says the run stopped, names those asked for on it — without an @: the request
  told them — and those whose request it could not confirm, and ends with the
  record: without it, the next run would not count their places, and could ask
  `top-n` more. That record has what the readings showed up to the stop, the one
  that found the change included: an earlier run's request seen by then — its
  reviewer on the PR's list, or among those who have reviewed — keeps its place.
  Where no request of the run holds a place (each was refused), nothing is
  posted — unless the run saw an earlier run's request that it could not
  confirm: the comment that says the run stopped is posted then, its record with
  that request as made, so that its place stays held should the request be taken
  off later. So it is for a PR found closed, or a draft again, once its files
  were scored, before any request ("A PR that is not open any more"). A push,
  where the workflow runs on `synchronize`, starts a run of its own, which
  recommends for the new head — under `workflow_run`, where its lookup finds the
  PR — and, where that comment is up, edits it in place. With the `concurrency`
  block of the examples, that run waits for this one to end, as a rule: a run
  that arrives while one is waiting takes its place. Without it, it may write
  first: so the comments are listed again before that comment is written, and
  one of this action's that another run wrote to since this run listed them is
  not written over: the log names those asked instead. A comment listed then is
  another run's once its text is not what it was then, nor one this run wrote,
  whatever it is now. One new since is another run's but for three kinds, which
  are written over, with or without the `concurrency` block: one with a text of
  the run's own, its recommendation that shows late; one with the text of one
  listed then, a copy of it that shows late; and one that names the run of one
  listed then, whatever its text (the line before the record, "What the comment
  looks like"): a try of that run's comment that shows late — the run sent it
  again with what a reading in between showed, and the try before the last shows
  only by then. What the records of the last two hold that the run's own does
  not is carried over into the comment that says it stopped: a request one has
  as made holds its place as made; one it has as not confirmed goes on the
  record as such, as an earlier run's request that the run could not settle does
  ("A review request is not repeated blind"), and a later run holds its place
  only where it sees the request or a review — or as made, where a reading of
  the run showed the request or a review: the run saw it land. Taken for another
  run's, and not written over, are three more kinds that are not: a late copy,
  with another text, of a comment that names no run — written by the action run
  outside GitHub Actions, or by a version before it named one —, told by its
  text alone; a late try of a run none of whose comments showed to the listing
  at the start; and a comment listed then that its own run wrote to after that
  (an edit GitHub carried out late). The places of the run that stopped are then
  on no record, as for a run that failed before its comment. The other way
  round, two runs outside GitHub Actions at once can write the very same text,
  and the comment of one is taken for a copy of the other's, and written over.
  Without the `concurrency` block, a run whose comment was listed then may be at
  work still: a comment it posts since is taken for a late try, and written
  over; one it edits since is not. That is looked at once, before the first try:
  a try sent again after a wait can still write over the other run's comment —
  the look after a try that got no answer may even show that comment, and the
  try after it writes over it all the same — and a run of the new head that
  lists the comments before that comment is up and writes after it leaves the
  places of the run that stopped on no record, as for a run that failed before
  its comment. A change of the base branch starts none: the job is to be run
  again by hand. The tip of the base branch is not compared at these readings:
  on a busy branch it moves every few minutes, and stopped for every move a run
  would fail as a rule. Should the PR not be readable at such a moment, the job
  fails, before anything more is requested or posted — before a request that was
  to be sent again as well: the log then says that it is not known whether the
  try before landed, and the next run goes by the PR's list for that person.
- A comment that cannot be posted fails the job (exit 1) rather than letting a
  run pass that posted nothing. When reviewers were asked for on that run, the
  log names them, and those whose request it could not confirm. Of the record it
  says what it knows. Every try refused by GitHub, and none before them left
  open whether it landed: the comment is known not to be up, and those asked for
  on this run are on no record: the next run goes by the PR's list for them. An
  answer gone astray — or a try refused after one that got no answer, which may
  have landed all the same: it is not known whether the comment is up, nor
  whether there is a record. Where the try was an edit, it may show only after
  the next run has listed the comments, and that run writes its comment over it
  with what it listed. With the `concurrency` block the runs do not overlap, and
  a run ends well only once its edit is confirmed or found: it takes a run that
  failed so, or a listing older than an edit GitHub confirmed. Shown to a look
  the next run makes after an edit of its own failed, it is written over all the
  same. What only that edit had is lost then: a request it had as made that the
  text listed had as not confirmed stays on the record as not confirmed, held
  only where a run sees the request or a review; one the text listed did not
  have is on no record, as for a run that failed before its comment ("Each
  reviewer is asked once"): not asked again while on the PR's list or among the
  reviewers, and its place free for another, one place for each request lost so;
  one taken off the list by hand with no review may be asked again. Should the
  comment of this action be gone since it was listed, the action edits an
  earlier one of its own, and posts a new one only when none is left.
- Bots are recognised by their GitHub account type and by their account name — a
  whole word such as `bot` or `codecov` in it, or one of a few automation
  accounts named in full — and either is enough for an account not to be a
  candidate. A commit counts for nobody where the commits API links its email
  address to no account, or to a bot's only: commit history counts for an
  account through the email addresses the API links to it, and through no other.
- The reviews waiting on each person are counted on the open PRs of the
  repository as the API lists them first, 1,000 at most and the PR being scored
  apart: in a repository with more open PRs than that, the rest are left out of
  the count.
- Drafts get nothing. The action reads the flag from the PR itself, so it does
  not depend on the trigger; on `pull_request_target` the example workflow also
  skips them earlier, which saves a job.
- A PR opened by a bot gets nothing either: the action takes the author for one
  as it takes a candidate, by the GitHub account type or by the account name,
  and ends with a line in the log before the files are read.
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
  gets as far as its files, reads them once, sends no review request and gets to
  its comment at the first try: at the start, and after its files — the last
  reading before the comment. It is read once more with each further reading of
  its files and, where a review request is sent, whatever GitHub answered,
  before each reviewer that follows on the list, asked for or not, and once more
  before the comment, where the run gets to it ("A request takes time"). A PR
  with no files costs the readings of the PR and of its files and nothing more:
  the commit history, the review records, the load and the comments are read
  only once files have been seen. The files are read at most five times. Should
  the PR have changed under the fifth reading, nothing is written and the job
  fails (exit 1) instead of passing: no run is sure to come for the last change,
  so a green run would be the last word on the PR. The message says at how many
  of the five it changed. A reading that comes to nothing — no files, or nobody
  to recommend — does not end the run there: the PR is read again in the same
  way, and a new head is read and scored. A list of the files shorter than
  GitHub's count of them — empty, or not; the count is the larger of the two
  readings of the PR, before the list and after it, for one made while GitHub
  was still working the diff out may say 0, and where both say 0, the count an
  earlier reading gave for the same head and the same tip of the branch, which 0
  does not undo — is not the list of the PR's files, and is read again the same
  way, short of the most GitHub lists (3000, its documentation says). Empty at
  the fifth reading, and short of GitHub's count — the PR open and not a draft
  as read again after that reading, and not found changed — the job fails (exit
  1), nothing written, whatever the readings before it listed; the PR read again
  after it and found closed, or a draft again, the run ends as the item "A PR
  that is not open any more when the action gets to it" tells. Short of the
  count at the fifth and not empty, the PR as just said, the files listed are
  scored, and the comment says how many of how many they are, as it does for a
  PR with more files than GitHub lists. A push in the moment between the last
  reading of the PR and the write is not caught, nor a move of the tip between
  its last reading and the write. Who has submitted a review is read — where
  there is anybody to recommend, and `request-reviewers` is on or an earlier run
  left a request unconfirmed — after the files and before the PR is read again,
  once more with each further reading: a review submitted while the files were
  read takes the reviewer off the PR's list of requested reviewers, so going by
  the list alone would have them asked for the review they just gave, and read
  before the files, it would be missed. A reviewer seen on that list at any
  reading of the PR in the run is taken as on it, so one whose request was taken
  off in between is not asked for again either. With `request-reviewers: false`
  it is read only when an earlier run left a request unconfirmed, to tell
  whether it landed.
- Under `workflow_run` the action reads the default branch, whatever branch the
  PR targets. When the two differ, the comment says so above the table: "Based
  on `main`, not on `release/2.0`, the branch this PR targets: the modules and
  the commit history are those of `main`. The review records are those of the
  whole repository."
- A `pull-request-number` that is not one (`0`, `#12`, a number with a leading
  zero, digits of another script) stops the action with a message that quotes
  it, before its first request to the API — the checkout of the base, a step of
  the action, has run by then. So does one that is not the PR of the event on
  `pull_request` and `pull_request_target` (exit 2): the commit on disk is the
  base of that PR as the event had it, and another number would be scored
  against another's branch.
- `pull_request` instead of `pull_request_target` works for PRs from branches of
  the same repository. For PRs from forks `GITHUB_TOKEN` is read-only there by
  default — in a private or internal repository the owner can allow a write
  token for them — and a run that would write stops with a message that says so.
- To run again when the PR gets new commits, add `synchronize` to `types` of the
  `pull_request_target` workflow. The signal workflow has it from the start:
  only an event starts a run, and a run recommends for the files the PR has when
  the action reads it. A run whose PR is at another head than the run's when the
  PRs are listed — pushed over before the lookup, and not back since — finds, as
  a rule, no PR with that head commit and ends with a note; the run of the push
  recommends where its lookup finds the PR. Where the PR was pushed over after
  the lookup, and handed on, the run goes on to it, whose files the action reads
  as they are by then — as a rule the files of the new head: a push that came
  before the action first reads the PR is, as a rule, in the first list of the
  PR's files; one that a later reading of the PR finds makes it read them again,
  or stops the run ("A request takes time"); and one that comes after the last
  of those readings is not seen, the recommendation being for the head read
  before it. The run of that push follows, as a rule, and, where its lookup
  finds the PR and it writes, updates the comment. Both run on `reopened` as
  well: a PR closed and opened again is taken as one just opened: nothing for a
  draft. Neither runs on `edited`, which fires for every change to the title and
  the description as well; so when the PR is made to target another branch,
  nothing runs for that alone. Under `workflow_run` the next commit brings a
  recommendation where its lookup finds the PR, as on any push; it reads the
  default branch, as every run of that form does. With the `pull_request_target`
  example, which runs on no push, the next run is a re-run of the job. A re-run
  is documented to keep the commit and the ref it was started with; that it
  keeps the rest of the event too was not tried. If it does, the action is given
  the base commit of the branch the PR targeted then. It reads the PR's files as
  they are by then, which are the ones against the new base, but finds the
  modules and the commit history in the old branch. On such a run it requests no
  reviewer, under `pull_request` and `pull_request_target` alike: the people
  chosen for a branch the PR no longer targets are not those a run on the new
  one would choose, and a request cannot be taken back. The comment is posted
  all the same, names them, and says which branch was read and that no review
  was requested; they can be added in the Reviewers box. With `synchronize`
  added, the next commit brings a run started with the new base, which requests
  as usual. Review requests are only ever added, never removed, and the reviews
  a PR is already waiting on do not count towards the workload of the people
  requested on it: a re-run does not demote them and request other people on top
  of them. Whoever was asked before is not asked again, as far as the record
  shows ("Each reviewer is asked once"): so the run on the new head asks only
  people new to the PR, and only while fewer than `top-n` were asked in all by
  this action.

## The lookup step of the `workflow_run` form

### What keeps the second workflow safe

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
  `workflow_run.pull_requests`, is empty as well. Nor does the run say, asked
  about by its number: what it lists are the PRs that are open with its head
  commit or its branch, which GitHub's description of the field says are "not
  necessarily" the one that started it — and for a PR from a fork it lists none,
  as far as seen. So the lookup works the same for PRs from forks and for the
  others: it asks for the PRs, open, closed and merged alike, whose head is the
  branch the run was on in the repository the run's head is in, and goes through
  them, as a PR may have been closed while the run waited. The list is GitHub's
  own, not a search index, and is read page by page. A PR whose fork is gone is,
  as far as seen, not on it.
- A PR may have started the run when its head branch is the branch the run was
  on — the same branch in another repository is another PR's — and when it was
  open at the time: opened no later than the run was created, and open now or
  closed at or after it was created. Every PR on that branch that was open at
  the time counts as a candidate, whatever head it has now: the one that started
  the run may have been pushed to, or closed, while the run waited, and a PR
  that has the run's head commit now may have had another when the run was
  created. One whose head repository is not named — its fork may be gone since —
  is counted too, and never taken for the one: it may be in another repository.
- One such PR that is open, with the head commit of the run, and no rival (two
  items down): that is the one. More than one — a branch sent to two base
  branches — and nothing tells which of them started the run, so none is written
  to, whatever head each has now. One closed since the run was created, and no
  other, with the run's head commit and its head repository named: that one,
  closed or merged in the meantime, and nothing is written — without the commit,
  it comes under none with it, next; with the commit and no head repository
  named, under `unknown`, among the five shapes below. None with the head commit
  of the run — as a rule the one that started it has been pushed to since:
  nothing.
- What does not change, once the run exists, whatever is pushed to or closed
  after the run was created — but for a PR closed before the run was created and
  opened again since, which counts as open at the time: whether more than one PR
  was open on that branch when the run was created. It goes by when each was
  opened and by when, if ever, it was closed, against when the run was created —
  not by the head it has now. A branch sent to two base branches, whose PR that
  started the run is then pushed to, closed, and put back to the run's commit:
  the other PR has the run's head commit and is open, and is not written to. The
  head commit each has now does not tell the two apart; when they were open
  does. So nothing is written to either, whatever is pushed or closed after the
  run was created — save for a listing that comes back short, and for a PR that
  is pushed to and closed before the run was created ("What this form does not
  cover"). A PR opened later is the next item's. One opened in the very second
  in which the run was created is not left out: it counts as a candidate, a
  second one on the branch, and nothing is written either way.
- The times are not trusted altogether. They come from two APIs, the listing of
  the PRs and the run, each to the second, and the PR that started the run may
  be put on the wrong side of the run's creation: opened a moment before the run
  was created, it is put after; closed a moment after, it is put before. Left
  out then, the one candidate left may be another, which is written to. So a PR
  left out by its times is kept as a rival. One put after the run by its opening
  time is one whatever its state and its head now: closed since, it may well be
  the one. One put before the run by its closing time is one only with the head
  commit of the run now: were it the one, either the times are off by a moment —
  it was open when the run was created and closed right after — or the run was
  made late, created only after it was closed; nothing was pushed in either
  case. Were every PR ever closed on a branch a rival, nothing would be written
  to on a branch that had been used before. With two or more candidates, or with
  the one candidate that would be written to, a rival makes the answer "there
  may be two", and nothing is written. Alone, a rival is no candidate: as like a
  later PR on a branch brought back to the run's commit, with the one that
  started the run pushed over since, as the one itself with the times off —
  nothing is written either way. In the answer "there may be two", the PRs named
  are all the candidates and rivals, and those of them with the run's head
  commit are named after.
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
  run's head commit, a list that may be empty; `closed:<n>`, the one candidate
  there is, closed since the run was created, with the run's head commit and its
  head repository named; `unknown:<n>`, where the one PR that may have started
  the run has the run's head commit and does not say which repository its head
  is in — its fork may be gone since; and `none:<count>`, the count being how
  many PRs the listing gave, a PR met twice counted once. Anything else fails
  the job, so does a listing that fails — a page of it included —, a page that
  is not a list, and a line of the answer that is not as expected. Every line is
  checked before anything is made of it: a number, `open` or `closed`, `yes` or
  `no`, a commit SHA, a branch name as git allows one, times in one form, a
  closing time no earlier than the opening, and a repository named by an owner
  and a name, each of the characters they are made of, or not named at all; and
  each text field has to be a string or absent, as the API gives it — written
  out instead, a number or an object would pass for a name — with no control
  character in it, which would end a line or pass for the separator between
  fields. A branch name with a blank at its end, taken as it came, would put a
  PR on another branch than the run's, and leave it out. Each time has to be one
  there is, as well: the month, the day, and the hour, the minute and the second
  each within its range. Times are told apart digit by digit, so a time that is
  no time would pass for one later than every other — a PR opened at it for one
  opened after every run — and the time the run was created is asked the same. A
  line not understood would else pass for another PR's or for nobody's. A
  failure must not read as "no PR", which would skip the recommendation and
  leave a green run — nor may one PR drop out of the count and leave another to
  be written to.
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

### What this form does not cover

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
  trusted altogether"). One that was closed when the run was created and has
  been opened again since counts as open at the time: that can cost a run its
  recommendation.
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
  one candidate that would be written to, and it was weighed against that on the
  PRs of the two repositories, the newest 1,000 of each. In the replay, with
  both kinds of rival, another PR's number would have been handed on in none of
  the cases; with this rule alone, in four cases, all with the run made a minute
  after its PR was opened. The two kinds together are not free: in each of the
  sixteen settings, of 28, in which the run comes after its PR or in the same
  second, they leave one PR of the 90 tried in TsFile without a recommendation,
  one alone on its branch and open (`DESIGN.md` §11 has the numbers,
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
  stricter for it. In a replay on real PRs, another PR's number would have been
  handed on in none of the cases with the run made up to a minute after the
  closing, and in 5 of 1,020 with the run made an hour after (`CHANGELOG.md`).
  Counting every closed PR as a rival would rule those out, at the cost of
  recommendations: it would leave a PR that is alone on its branch and open
  without one (`DESIGN.md` §11). The second is a listing that comes back short.
  One way it does, as far as seen: a PR whose fork is gone is not on it
  (`CHANGELOG.md`, under "The listing by head, what a run lists, the search").
  What happens once the fork of the PR that started the run is deleted while the
  run waits was not seen. The lookup fails the job if the run says no head
  repository by then; if it says one still, and a valid listing is without the
  PR and names no other PR that would be handed on, the run ends with a note and
  no recommendation. Beyond that, should the listing leave out the PR that
  started the run and list another on that branch, open now and at the time,
  with the run's head commit now, its head repository named, and nothing else
  that counts (a second candidate or a rival), the lookup hands that other one
  on; the action writes to it as to any PR — nothing to a draft by the time the
  action first reads it, and no recommendation to one closed by then, or to one
  with no files or nobody to recommend, and nothing to one opened by a bot. What
  is written is right for it — the action reads its files and recommends
  reviewers for them — but it is a recommendation that no event of that PR asked
  for, and the PR that started the run gets none from that run. That the listing
  leaves a PR out changes that only where the PR is one that would have kept the
  lookup from handing the other on: a candidate, one that counts as open at the
  time, or a rival — one put after the run by its opening time, whatever its
  state and its head now, or one put before it by its closing time that has the
  run's head commit now. That is, as a rule, the PR that started the run; where
  that one is neither — closed before the run was created, at another head,
  whether the listing has it or not — the other one is handed on on a complete
  listing as well; the PR that started the run being on the listing again by
  itself changes nothing, and only where another PR that counts is left out does
  the listing make the difference. That the listing misses any other was not
  seen; in none of the runs of the two Apache repositories it was tried on,
  read-only and on a laptop, did the listing give two PRs on one branch
  (`CHANGELOG.md`: "The lookup, read-only, on a laptop").

### The tests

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
one candidate is closed since, at another commit, or without a named repository,
nothing is written whatever a rival says. The two are taken from two PRs of one
repository: on one branch, at one head commit, the older one open still and the
later one closed ten seconds after it was opened. Taken as started by the later
one, on a run put 60 seconds after its opening: by its closing time that one is
put before the run, and nothing is written to the older one. Taken as started by
the older one, on a run made hours after the later one was opened and closed:
nothing is written to it either, the later one being at the head commit of the
run still. A PR met twice counts once; met twice and said two ways it fails the
step, and a third page that says a third thing of it as well. Times are read as
times there are — the last day of February by the year, the last second of a day
— and a run created at the 29th of February of a common year, at the 31st of
April, at 24 o'clock, at the 60th minute or at the 60th second fails it, before
the listing is asked for. The step's own jq filters, run by jq, fail on a page
that is not a list, on a number that is not a whole one, and on a field that is
neither a string nor absent. The step is run once more with the real `gh`
against a fake API: it reads the run first and makes the listing after, asks for
the listing once, reads a listing of three pages to the end before it names a
pull request — and names none where a PR closed since is on the last page, and
counts a PR the listing has on two pages once —, and fails when a page cannot be
read, when a page is not a list, when the API will not answer, and on what the
API says of a PR that is not as expected. They also check that the README shows
the files as they are, the vendored form of each as its example shows it, that
every `uses:` in them, the commented-out vendored form included, names a commit
— the checkout of that form the one `action.yml` uses —, and that the action is
told the PR of the event (the Inputs table of the README).
