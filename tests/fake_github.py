# SPDX-License-Identifier: Apache-2.0
"""An in-process stand-in for the GitHub REST + GraphQL API, used by the tests.

It speaks just enough of the API for the recommender, records every request
(method, path, JSON body — never headers) and lets a test script failures.
The real `gh` CLI talks to it through a shim (see `fake_gh`), so what gets
exercised is the CLI's own field serialization, pagination and error output.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

def _error(status: int, message: str) -> dict:
    """Body of a GitHub error answer."""
    return {"message": message, "documentation_url": "https://docs.github.com/rest",
            "status": str(status)}


def _sha_of(commit: dict) -> str:
    """The SHA of a commit the test gave none: taken from its author, email and
    date, so that it is the same from one request to the next and another for
    another commit — the first of a branch changes when one is put before it."""
    return hashlib.sha1(json.dumps([commit.get("login"), commit.get("email"), commit.get("date")]).encode()
                        ).hexdigest()


NOT_AN_ARRAY = 'For \'properties/reviewers\', "%s" is not an array.'
NOT_COLLABORATOR = ("Reviews may only be requested from collaborators. One or more of the users "
                      "or teams you specified is not a collaborator ")   # GitHub's wording, space included
READ_ONLY = "Resource not accessible by integration"
HEAD_SHA = "1234567890abcdef1234567890abcdef12345678"   # head commit of the pull request under test

ROUTES = [
    ("GET", r"^/repos/[^/]+/[^/]+/pulls$", "open_prs"),
    ("GET", r"^/repos/[^/]+/[^/]+/actions/runs/(\d+)$", "run"),
    ("GET", r"^/repos/[^/]+/[^/]+/pulls/(\d+)/files$", "pull_files"),
    ("GET", r"^/repos/[^/]+/[^/]+/pulls/(\d+)/reviews$", "reviews"),
    ("GET", r"^/repos/[^/]+/[^/]+/pulls/(\d+)$", "pull"),
    ("POST", r"^/repos/[^/]+/[^/]+/pulls/(\d+)/requested_reviewers$", "request_reviewers"),
    ("GET", r"^/repos/[^/]+/[^/]+/commits$", "commits"),
    ("GET", r"^/repos/[^/]+/[^/]+/issues/(\d+)/comments$", "comments"),
    ("POST", r"^/repos/[^/]+/[^/]+/issues/(\d+)/comments$", "new_comment"),
    ("PATCH", r"^/repos/[^/]+/[^/]+/issues/comments/(\d+)$", "edit_comment"),
    ("DELETE", r"^/repos/[^/]+/[^/]+/issues/comments/(\d+)$", "remove_comment"),
    ("POST", r"^/graphql$", "graphql"),
]


class FakeGitHub:
    """Scriptable state + request log. Start with `start()`, stop with `stop()`."""

    def __init__(self) -> None:
        # pull request under review
        self.pull: dict = {}
        self.pull_files: list[str] = []
        # a login as requested -> as GitHub lists it: "BobHu" for "bobhu". Unlisted logins come back as asked.
        self.requested_as: dict[str, str] = {}
        # default-branch commits: {"login": str ("" when not linked), "email": str, "date": iso}
        self.commits: list[dict] = []
        # commits reachable from one ref, keyed by what the `sha` parameter asks
        # for; any other ref answers 404, as it does on GitHub
        self.commits_by_ref: dict[str, list[dict]] = {}
        # where each branch is at, by name: what GraphQL answers as the target of a
        # pull request made to it. None for a branch that is there and has no tip
        # to read; a branch not in it is gone since, or not to be read
        self.tips: dict[str, str | None] = {}
        # fields of the pull request's answer as a test gives them, in place of
        # those the fake would answer: any JSON, for one that comes back in
        # another shape than the API's
        self.pull_node: dict = {}
        # merged PRs, GraphQL node shape
        self.merged: list[dict] = []
        self.merged_files: dict[int, list[str]] = {}   # for PRs with more than 100 files
        # the pull requests of the repository, as a listing gives them: whatever its
        # filters say, all of these are listed, a page at a time
        self.open_prs: list[dict] = []
        self.runs: dict[int, dict] = {}                   # workflow runs by number, REST shape
        self.comments: list[dict] = []
        self.next_comment_id = 100
        self.reviews: list[dict] = []                     # {"login", "state"} as the reviews API lists them
        self.token_login = "github-actions"
        # Called before each read of the files of the pull request: a test changes the pull
        # request here, as one changes while the action is at work.
        self.on_files = None
        # Called before each page of the reviews of the pull request is read, for the same purpose.
        self.on_reviews = None
        # Called before each reading of the pull request — one GraphQL request, for the
        # pull request and for where the branch it targets is at.
        self.on_pr = None
        # Called before each page of the listing of the pull requests is cut: a
        # test changes the listing here, as one changes while its pages are read.
        self.on_listing_page = None
        # What a page of that listing answers instead of the pull requests: any
        # JSON, for a page that comes back well and is not a list.
        self.listing_as: dict[int, object] = {}
        # failure scripts
        self.reject_reviewers: dict[str, int] = {}      # login -> HTTP status
        self.comment_status = 200
        self.delete_status = 200
        # (what "<method> <path with its query>" must contain, status, for how many requests)
        self.fail_queue: list[tuple[str, int, int]] = []
        self.drop_answer = ""        # path substring: a write to it is done, but not answered
        self.drop_after = 0          # ... the (drop_after + 1)-th one: those before are answered
        self.query_status = None     # (text of a GraphQL query) -> status to answer instead, or None
        # What a GraphQL query is answered instead: (text of the query, body) -> (status, any JSON), or None
        # to answer as the API would — for an answer with errors, or one in another shape.
        self.graphql_as = None
        self.silent_on_author = False   # comments come back without viewerDidAuthor
        self.requests: list[tuple[str, str, object]] = []  # (method, path, parsed body | None)

    # ---------- lifecycle ----------
    def start(self) -> str:
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                body = json.loads(raw) if raw else None
                fake.requests.append((self.command, self.path, body))
                status, payload, link = fake.route(self.command, self.path, body)
                if fake.drop_answer and self.command != "GET" and fake.drop_answer in self.path:
                    if fake.drop_after:
                        fake.drop_after -= 1
                    else:
                        # Carried out, but the client is left without an answer, as
                        # when the connection drops after GitHub did the work.
                        fake.drop_answer = ""
                        self.close_connection = True
                        return
                data = b"" if status == 204 else json.dumps(payload).encode("utf-8")   # 204 has no body
                self.send_response(status)
                if status != 204:
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                if link:
                    self.send_header("Link", link)
                self.end_headers()
                if data:
                    self.wfile.write(data)

            do_GET = do_POST = do_PATCH = do_DELETE = _handle

            def log_message(self, *args):  # keep the test output clean
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self.base

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    # ---------- request log helpers ----------
    def calls(self, method: str, part: str = "") -> list[tuple[str, object]]:
        """(path, body) of the requests with this method whose path contains `part`."""
        return [(path, body) for m, path, body in self.requests if m == method and part in path]

    def writes(self) -> list[tuple[str, str]]:
        return [(m, path) for m, path, _ in self.requests if m != "GET"]

    # ---------- routing ----------
    def route(self, method: str, path: str, body) -> tuple[int, object, str]:
        parsed = urlparse(path)
        query = parse_qs(parsed.query)
        for verb, pattern, name in ROUTES:
            m = re.match(pattern, parsed.path)
            if m and verb == method:
                # With the query: a page of a listing is told from another by it.
                queued = self._pop_failure(method, parsed.path + (f"?{parsed.query}" if parsed.query else ""))
                if queued:
                    return queued, _error(queued, f"injected {queued}"), ""
                return getattr(self, "_" + name)(m, parsed, query, body or {})
        return 404, _error(404, "Not Found"), ""

    def _pop_failure(self, method: str, path: str) -> int | None:
        """The status queued for the next request whose "<method> <path>" holds `part`."""
        for i, (part, status, times) in enumerate(self.fail_queue):
            if part in f"{method} {path}" and times > 0:
                if times == 1:
                    self.fail_queue.pop(i)
                else:
                    self.fail_queue[i] = (part, status, times - 1)
                return status
        return None

    def _page(self, items: list, parsed, query) -> tuple[list, str]:
        """One page of `items` plus the `Link: rel="next"` header gh follows."""
        per_page = int((query.get("per_page") or ["30"])[0])
        page = int((query.get("page") or ["1"])[0])
        chunk = items[(page - 1) * per_page: page * per_page]
        if page * per_page < len(items):
            rest = {k: v[0] for k, v in query.items() if k != "page"}
            rest["page"] = str(page + 1)
            return chunk, f'<{self.base}{parsed.path}?{urlencode(rest)}>; rel="next"'
        return chunk, ""

    def _pull(self, m, parsed, query, body):
        return 200, {
            "number": self.pull["number"], "state": self.pull.get("state", "open"),
            "user": {"login": self.pull["user"], "type": self.pull.get("user_type")},
            "created_at": self.pull["created_at"], "draft": self.pull.get("draft", False),
            "changed_files": self.pull["changed_files"],
            "base": {"ref": self.pull.get("base_ref", "main")},
            "head": {"sha": self.pull.get("head_sha", HEAD_SHA)},
            "requested_reviewers": self._listed_reviewers(),
        }, ""

    def _listed_reviewers(self) -> list[dict]:
        return [{"login": self.requested_as.get(r, r)} for r in self.pull["requested_reviewers"]]

    def _pull_request(self) -> dict:
        """The pull request as one GraphQL request answers for it: itself, and
        where the branch it targets is at."""
        pull = self.pull
        state = {"open": "OPEN", "closed": "CLOSED", "merged": "MERGED"}.get(pull.get("state", "open"),
                                                                             pull.get("state"))
        base = pull.get("base_ref", "main")
        if base not in self.tips:
            base_ref = None            # gone since, or not to be read with this token
        else:
            tip = self.tips[base]
            base_ref = {"name": base, "target": None if tip is None else {"oid": tip}}
        return {
            "state": state,
            "isDraft": pull.get("draft", False),
            "createdAt": pull["created_at"],
            "changedFiles": pull["changed_files"],
            "author": {"login": pull["user"], "__typename": pull.get("user_type", "User")},
            "baseRef": base_ref,
            "headRefOid": pull.get("head_sha", HEAD_SHA),
            "reviewRequests": {
                "pageInfo": {"hasNextPage": False},
                "nodes": [{"requestedReviewer": r} for r in self._listed_reviewers()],
            },
            **self.pull_node,
        }

    def _pull_files(self, m, parsed, query, body):
        number = int(m.group(1))
        if self.on_files:
            self.on_files()
        mine = self.pull.get("number", number)   # no PR configured: the caller's is "the" PR
        paths = self.merged_files.get(number, self.pull_files if number == mine else [])
        chunk, link = self._page([{"filename": p} for p in paths], parsed, query)
        return 200, chunk, link

    def _reviews(self, m, parsed, query, body):
        if self.on_reviews:
            self.on_reviews()
        chunk, link = self._page(self.reviews, parsed, query)
        return 200, chunk, link

    def _open_prs(self, m, parsed, query, body):
        if self.on_listing_page:
            self.on_listing_page(int((query.get("page") or ["1"])[0]))
        page = int((query.get("page") or ["1"])[0])
        if page in self.listing_as:
            return 200, self.listing_as[page], ""
        chunk, link = self._page(self.open_prs, parsed, query)
        return 200, chunk, link

    def _run(self, m, parsed, query, body):
        number = int(m.group(1))
        if number not in self.runs:
            return 404, _error(404, "Not Found"), ""
        return 200, self.runs[number], ""

    def _request_reviewers(self, m, parsed, query, body):
        reviewers = body.get("reviewers")
        if not isinstance(reviewers, list):       # what GitHub answers a string
            return 422, _error(422, NOT_AN_ARRAY % reviewers), ""
        for login in reviewers:
            if status := self.reject_reviewers.get(login):
                message = READ_ONLY if status == 403 else NOT_COLLABORATOR
                return status, _error(status, message), ""
        self.pull.setdefault("requested_reviewers", []).extend(reviewers)
        return 200, {"requested_reviewers": self._listed_reviewers()}, ""

    def _commits(self, m, parsed, query, body):
        if query.get("sha"):
            ref = query["sha"][0]
            if ref not in self.commits_by_ref:
                return 404, _error(404, "Not Found"), ""
            items = self.commits_by_ref[ref]
        else:
            items = self.commits          # no `sha`: the default branch
        if query.get("since"):
            items = [c for c in items if c["date"] >= query["since"][0]]
        if query.get("until"):
            items = [c for c in items if c["date"] <= query["until"][0]]
        chunk, link = self._page(
            [{"sha": c.get("sha") or _sha_of(c),
              "author": {"login": c["login"], "type": c.get("type", "User")} if c["login"] else None,
              "commit": {"author": {"email": c["email"], "name": c.get("name", c["email"])},
                         "committer": {"date": c["date"]}}}
             for i, c in enumerate(items)], parsed, query)
        return 200, chunk, link

    def _comments(self, m, parsed, query, body):
        chunk, link = self._page(
            [{"id": c["id"], "user": {"login": c["user"]}, "body": c["body"]} for c in self.comments],
            parsed, query)
        return 200, chunk, link

    def _new_comment(self, m, parsed, query, body):
        if self.comment_status != 200:
            return self.comment_status, _error(self.comment_status, READ_ONLY), ""
        comment = {"id": self.next_comment_id, "user": f"{self.token_login}[bot]", "body": body["body"]}
        self.next_comment_id += 1
        self.comments.append(comment)
        return 201, {"id": comment["id"]}, ""

    def _edit_comment(self, m, parsed, query, body):
        """As with a token that may write: the comment of any account can be
        edited — GitHub lets repository writers and the Actions installation
        moderate comments — and one that is gone answers 404."""
        if self.comment_status != 200:
            return self.comment_status, _error(self.comment_status, READ_ONLY), ""
        for c in self.comments:
            if c["id"] == int(m.group(1)):
                c["body"] = body["body"]
                return 200, {"id": c["id"], "user": {"login": c["user"]}, "body": c["body"]}, ""
        return 404, _error(404, "Not Found"), ""

    def _remove_comment(self, m, parsed, query, body):
        if self.delete_status != 200:
            return self.delete_status, _error(self.delete_status, READ_ONLY), ""
        for i, c in enumerate(self.comments):
            if c["id"] == int(m.group(1)):
                del self.comments[i]
                return 204, None, ""
        return 404, _error(404, "Not Found"), ""

    def _graphql(self, m, parsed, query, body):
        text = body.get("query", "")
        if self.query_status and (status := self.query_status(text)):
            return status, _error(status, f"injected {status}"), ""
        if self.graphql_as and (other := self.graphql_as(text, body)) is not None:
            return other[0], other[1], ""
        repository = {}
        if "baseRef {" in text:
            # The pull request, and where the branch it targets is at.
            if self.on_pr:
                self.on_pr()
            repository["pullRequest"] = self._pull_request()
        elif "comments(first: 100" in text:
            # What GitHub says about the author is said for the token that asks.
            mine = {self.token_login.lower(), f"{self.token_login.lower()}[bot]"}
            start = int(body.get("after") or 0)
            nodes = [{"databaseId": c["id"], "body": c["body"], "viewerDidAuthor": c["user"].lower() in mine}
                     for c in self.comments[start: start + 100]]
            if self.silent_on_author:
                for node in nodes:
                    del node["viewerDidAuthor"]
            comments = {
                "pageInfo": {"endCursor": str(start + 100), "hasNextPage": start + 100 < len(self.comments)},
                "nodes": nodes,
            }
            repository["pullRequest"] = {"comments": comments}
        else:
            start = int(body.get("cursor") or 0)
            repository["pullRequests"] = {
                "pageInfo": {"endCursor": str(start + 50), "hasNextPage": start + 50 < len(self.merged)},
                "nodes": self.merged[start: start + 50],     # 50 per page, as the query asks
            }
        return 200, {"data": {"repository": repository}}, ""


def merged_pr(number: int, created: str, author: str, files: list[str],
              reviews: list[tuple[str, str, str]] = (), updated: str | None = None) -> dict:
    """Build one GraphQL pull-request node. `reviews` = (login, state, submittedAt)."""
    return {
        "number": number, "title": f"merged #{number}", "author": {"login": author},
        "createdAt": created, "updatedAt": updated or created, "changedFiles": len(files),
        "files": {"nodes": [{"path": f} for f in files[:100]]},
        "reviews": {"nodes": [{"author": {"login": who}, "state": state, "submittedAt": at}
                              for who, state, at in reviews]},
    }
