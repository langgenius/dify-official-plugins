"""Creating a review with inline comments, and paging through a pull request's files."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests
import yaml

from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError
from tools.github_create_pull_review import GithubCreatePullReviewTool
from tools.github_pull_commits import GithubPullCommitsTool
from tools.github_pull_comments import GithubPullCommentsTool
from tools.github_pull_detail import GithubPullDetailTool
from tools.github_pull_files import GithubPullFilesTool
from tools.github_pull_hunks import GithubPullHunksTool
from tools.github_path_contributors import GithubPathContributorsTool
from tools.github_issues_by_number import GithubIssuesByNumberTool
from tools.github_pull_linked_issues import GithubPullLinkedIssuesTool

PULL = {"owner": "o", "repo": "r", "pull_number": 7}
REVIEW = {**PULL, "event": "COMMENT", "body": "Summary", "commit_id": "abc"}


def response(status, body, links=None):
    return SimpleNamespace(status_code=status, json=lambda: body, links=links or {})


def run(tool_class, parameters, reply):
    """The tool's text output and the request it sent, if any. A list of replies is given one by one."""
    tool = tool_class.__new__(tool_class)
    tool.runtime = SimpleNamespace(credentials={"access_tokens": "t"})
    tool.response_type = ToolInvokeMessage
    replies = {"side_effect": reply} if isinstance(reply, list) else {"return_value": reply}
    with patch.object(requests.Session, "request", **replies) as request:
        message, *variables = tool._invoke(parameters)
    request.variables = {v.message.variable_name: v.message.variable_value for v in variables}
    return message.message.text, request


@pytest.mark.parametrize("as_json", [True, False], ids=["json", "list"])
def test_review_sends_inline_comments(as_json):
    comments = [
        {"path": "a.py", "line": 3, "body": "one"},
        {"path": "b.py", "line": 9, "start_line": 5, "side": "LEFT", "body": "two"},
    ]
    parameters = {**REVIEW, "comments": json.dumps(comments) if as_json else comments}
    text, request = run(GithubCreatePullReviewTool, parameters, response(200, {"id": 1}))

    assert json.loads(text)["inline_comments"] == 2
    assert request.call_args.kwargs["json"] == {
        "event": "COMMENT",
        "body": "Summary",
        "commit_id": "abc",
        "comments": [
            {"path": "a.py", "line": 3, "body": "one", "side": "RIGHT"},
            {"path": "b.py", "line": 9, "start_line": 5, "side": "LEFT", "start_side": "LEFT", "body": "two"},
        ],
    }


# An empty array variable reaches a text parameter as "".
@pytest.mark.parametrize("comments", [None, "", " ", "[]", [], [""], [None]])
def test_review_without_comments_is_sent_as_before(comments):
    _, request = run(GithubCreatePullReviewTool, {**REVIEW, "comments": comments}, response(200, {"id": 1}))
    assert "comments" not in request.call_args.kwargs["json"]


@pytest.mark.parametrize(
    ("comments", "message"),
    [
        ("[{", "not valid JSON"),
        (["[{"], "not valid JSON"),
        ('{"path": "a.py"}', "must be a JSON array"),
        ('["x"]', "comments[0] must be an object"),
        ('[{"line": 1, "body": "x"}]', "comments[0].path is required"),
        ('[{"path": "a.py", "line": 1, "body": " "}]', "comments[0].body is required"),
        ('[{"path": "a.py", "line": 1, "body": "x"}, {"path": "a.py", "body": "x"}]', "comments[1].line is required"),
        ('[{"path": "a.py", "line": true, "body": "x"}]', "comments[0].line must be"),
        ('[{"path": "a.py", "line": 1, "side": "right", "body": "x"}]', "comments[0].side must be"),
        ('[{"path": "a.py", "line": 1, "severity": "P1", "body": "x"}]', "unknown fields: severity"),
    ],
)
def test_review_with_a_bad_comment_is_not_sent(comments, message):
    text, request = run(GithubCreatePullReviewTool, {**REVIEW, "comments": comments}, None)
    assert message in text
    assert request.variables == {"success": False, "url": "", "error": text}
    request.assert_not_called()


def test_review_says_why_github_refused_a_line():
    reply = response(422, {"message": "Unprocessable Entity", "errors": ["Line could not be resolved"]})
    comments = [{"path": "a.py", "line": 999, "body": "x"}]
    text, request = run(GithubCreatePullReviewTool, {**REVIEW, "comments": comments}, reply)
    assert "Line could not be resolved" in text
    assert request.variables == {"success": False, "url": "", "error": text}


def test_review_gives_its_url():
    _, request = run(GithubCreatePullReviewTool, REVIEW, response(200, {"id": 1, "html_url": "https://x/1"}))
    assert request.variables == {"success": True, "url": "https://x/1", "error": ""}


@pytest.mark.parametrize(
    ("parameters", "links", "sent", "next_page"),
    [
        ({}, {}, {"per_page": 30, "page": 1}, None),
        ({"per_page": 100.0, "page": 2.0}, {"next": {"url": "x"}}, {"per_page": 100, "page": 2}, 3),
    ],
    ids=["defaults, last page", "more pages"],
)
def test_files_paging(parameters, links, sent, next_page):
    text, request = run(GithubPullFilesTool, {**PULL, **parameters}, response(200, [{"filename": "a.py"}], links))
    result = json.loads(text)
    assert request.call_args.kwargs["params"] == sent
    assert (result["total_files"], result["page"], result["next_page"]) == (1, sent["page"], next_page)


MORE = {"next": {"url": "x"}}


def test_all_files():
    replies = [response(200, [{"filename": "a.py"}], MORE), response(200, [{"filename": "b.py"}])]
    text, request = run(GithubPullFilesTool, {**PULL, "all_pages": True, "per_page": 5, "page": 9}, replies)
    result = json.loads(text)
    assert [c.kwargs["params"] for c in request.call_args_list] == [
        {"per_page": 100, "page": 1},
        {"per_page": 100, "page": 2},
    ]
    assert [f["filename"] for f in result["files"]] == ["a.py", "b.py"]
    assert (result["total_files"], result["page"], result["next_page"]) == (2, 1, None)


def test_all_files_stops_at_githubs_limit():
    text, request = run(GithubPullFilesTool, {**PULL, "all_pages": True}, response(200, [{"filename": "a.py"}], MORE))
    assert request.call_count == 30
    assert json.loads(text)["next_page"] == 31


def test_all_files_fails_whole_when_a_page_fails():
    replies = [response(200, [{"filename": "a.py"}], MORE), response(500, {"message": "oops"})]
    text, _ = run(GithubPullFilesTool, {**PULL, "all_pages": True}, replies)
    assert "oops" in text
    assert "a.py" not in text


PATCH = """@@ -1,3 +1,3 @@ def f():
 a
-b
+B
 c
@@ -10 +10,2 @@
 x
+y
\\ No newline at end of file"""


def test_review_moves_comments_outside_the_diff_to_the_body():
    inside = [
        {"path": "a.py", "line": 2, "body": "added"},
        {"path": "a.py", "line": 2, "side": "LEFT", "body": "deleted"},
        {"path": "a.py", "line": 11, "start_line": 10, "body": "a range"},
        {"path": "b.py", "line": 1, "body": "on the second page"},
    ]
    outside = [
        {"path": "a.py", "line": 5, "body": "between\nhunks"},
        {"path": "a.py", "line": 10, "start_line": 3, "body": "across hunks"},
        {"path": "big.bin", "line": 1, "body": "no patch"},
        {"path": "c.py", "line": 1, "body": "not changed"},
    ]
    replies = [
        response(200, [{"filename": "a.py", "patch": PATCH}, {"filename": "big.bin"}], MORE),
        response(200, [{"filename": "b.py", "patch": "@@ -0,0 +1 @@\n+z"}]),
        response(200, {"id": 1}),
    ]
    parameters = {**REVIEW, "comments": [*inside, *outside], "move_outside_diff": True}
    text, request = run(GithubCreatePullReviewTool, parameters, replies)

    sent = request.call_args.kwargs["json"]
    assert [c["body"] for c in sent["comments"]] == [c["body"] for c in inside]
    assert sent["body"] == (
        "Summary\n\n- `a.py:5`\n\n  between\n  hunks\n\n- `a.py:3-10`\n\n  across hunks"
        "\n\n- `big.bin:1`\n\n  no patch\n\n- `c.py:1`\n\n  not changed"
    )
    assert json.loads(text)["inline_comments"] == 4


def test_review_is_not_sent_when_the_diff_cannot_be_read():
    parameters = {**REVIEW, "comments": [{"path": "a.py", "line": 1, "body": "x"}], "move_outside_diff": True}
    text, request = run(GithubCreatePullReviewTool, parameters, response(500, {"message": "oops"}))
    assert "oops" in text
    assert [c.kwargs["method"] for c in request.call_args_list] == ["GET"]


def test_review_without_comments_does_not_read_the_diff():
    _, request = run(GithubCreatePullReviewTool, {**REVIEW, "move_outside_diff": True}, response(200, {"id": 1}))
    assert [c.kwargs["method"] for c in request.call_args_list] == ["POST"]


READ_TOOLS = [
    (GithubPullDetailTool, {"pull": {}}),
    (GithubPullFilesTool, {"changed_files": [], "next_page": 0}),
    (GithubPullCommentsTool, {"issue_comments": [], "review_comments": []}),
    (GithubPullLinkedIssuesTool, {"issues": []}),
    (GithubPullCommitsTool, {"commits": []}),
]


@pytest.mark.parametrize(("tool_class", "empty"), READ_TOOLS)
def test_read_tools_report_a_failure_as_variables(tool_class, empty):
    text, request = run(tool_class, PULL, response(404, {"message": "Not Found"}))
    assert "Not Found" in text
    assert request.variables == {"success": False, "error": text, **empty}

    text, request = run(tool_class, {**PULL, "repo": ""}, None)
    assert request.variables == {"success": False, "error": "Please input repo", **empty}


@pytest.mark.parametrize(
    ("tool_class", "parameters"),
    [
        *[(tool_class, {**PULL, "fail_on_error": True}) for tool_class, _ in READ_TOOLS],
        (GithubCreatePullReviewTool, {**REVIEW, "fail_on_error": True}),
        (GithubPullHunksTool, PULL),
    ],
)
def test_a_failure_can_fail_the_node(tool_class, parameters):
    with pytest.raises(InvokeError, match="^Resource not found: Not Found"):
        run(tool_class, parameters, response(404, {"message": "Not Found"}))
    with pytest.raises(InvokeError, match="^Please input repo"):
        run(tool_class, {**parameters, "repo": ""}, None)


def test_detail_gives_the_pull_request_as_a_variable():
    pull = {"number": 7, "title": "T", "head": {"sha": "abc"}, "base": {"sha": "def"}}
    text, request = run(GithubPullDetailTool, PULL, response(200, pull))
    assert request.variables == {"success": True, "pull": json.loads(text), "error": ""}
    assert request.variables["pull"]["head"]["sha"] == "abc"


def test_files_are_a_variable():
    text, request = run(GithubPullFilesTool, PULL, response(200, [{"filename": "a.py"}], MORE))
    assert request.variables == {"success": True, "changed_files": json.loads(text)["files"], "next_page": 2, "error": ""}


def test_comments_of_every_page():
    pages = [response(200, [{"id": 1, "body": "a"}], MORE), response(200, [{"id": 2, "body": "b"}])]
    parameters = {**PULL, "comment_type": "review", "all_pages": True, "per_page": 5}
    text, request = run(GithubPullCommentsTool, parameters, pages)
    assert [c.kwargs["params"] for c in request.call_args_list] == [{"per_page": 100}, {"per_page": 100, "page": 2}]
    assert [c["id"] for c in request.variables["review_comments"]] == [1, 2]
    assert json.loads(text)["total_review_comments"] == 2

    _, request = run(GithubPullCommentsTool, {**PULL, "comment_type": "review"}, pages[0])
    assert request.call_count == 1


def test_comments_fail_whole_when_a_page_fails():
    pages = [response(200, [{"id": 1, "body": "a"}], MORE), response(500, {"message": "oops"})]
    _, request = run(GithubPullCommentsTool, {**PULL, "comment_type": "review", "all_pages": True}, pages)
    assert (request.variables["success"], request.variables["review_comments"]) == (False, [])


def linked(nodes):
    pull = {"closingIssuesReferences": {"nodes": nodes}}
    return response(200, {"data": {"repository": {"pullRequest": pull}}})


def test_linked_issues():
    issue = {"number": 1, "title": "T", "body": "B", "state": "OPEN", "url": "https://x/1"}
    gone = {**issue, "number": 2, "author": None}
    # GitHub gives null for an issue the token cannot read, and for the account of someone who left.
    reply = linked([{**issue, "author": {"login": "ann"}}, None, gone])
    text, request = run(GithubPullLinkedIssuesTool, {**PULL, "pull_number": 7.0}, reply)
    issues = [{**issue, "author": "ann"}, {**gone, "author": ""}]
    assert request.variables == {"success": True, "issues": issues, "error": ""}
    assert json.loads(text) == issues
    sent = request.call_args.kwargs["json"]["variables"]
    assert sent == {"owner": "o", "repo": "r", "number": 7, "limit": 10}


@pytest.mark.parametrize(("limit", "sent"), [(5, 5), (0, 10), (-3, 1), (1000, 100)])
def test_linked_issues_limit(limit, sent):
    _, request = run(GithubPullLinkedIssuesTool, {**PULL, "limit": limit}, linked([]))
    assert request.call_args.kwargs["json"]["variables"]["limit"] == sent


def test_linked_issues_refused_with_status_200():
    refused = response(200, {"data": {"repository": None}, "errors": [{"message": "Could not resolve"}]})
    _, request = run(GithubPullLinkedIssuesTool, PULL, refused)
    assert request.variables == {"success": False, "issues": [], "error": "❌ Could not resolve"}
    with pytest.raises(InvokeError, match="^Could not resolve"):
        run(GithubPullLinkedIssuesTool, {**PULL, "fail_on_error": True}, refused)


PATHS = {"owner": "o", "repo": "r", "paths": "a.py\n\n b/ \na.py"}


def commit(oid, author, files=1, days=0, title="feat: x"):
    """As GitHub gives it: null stands for an account it does not know."""
    date = datetime.now(timezone.utc) - timedelta(days=days)
    user = {"user": author and {"login": author}}
    return {
        "oid": oid,
        "message": f"{title}\n\nchore: not the title",
        "committedDate": date.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "changedFilesIfAvailable": files,
        "author": user,
    }


def histories(*paths):
    found = {f"p{i}": {"nodes": nodes} for i, nodes in enumerate(paths)}
    return response(200, {"data": {"repository": {"object": found}}})


def scores(request):
    return [(p["login"], round(p["score"], 2)) for p in request.variables["people"]]


def test_path_contributors():
    sweep = commit("1", "ann", files=100)
    nobody = {**commit("5", None), "author": None}
    reply = histories(
        [sweep, commit("2", "bob", files=9), commit("3", "Cy", days=364), commit("4", None), nobody],
        [sweep, commit("6", "ann", title="chore: tidy")],
    )
    parameters = {**PATHS, "weights": "0.75\n0.25\n0.75", "ignore_titles": "CHORE"}
    _, request = run(GithubPathContributorsTool, parameters, reply)
    assert request.variables["success"] and request.variables["error"] == ""
    assert scores(request) == [("bob", 0.25), ("Cy", 0.19), ("ann", 0.1)]
    assert [(p["path"], p["weight"], p["read_at"]) for p in request.variables["paths"]] == [
        ("a.py", 0.75, "a.py"),
        ("b/", 0.25, "b/"),
    ]
    (person,) = request.variables["paths"][1]["people"]
    assert (person["login"], round(person["score"], 2), person["commits"]) == ("ann", 0.1, 1)
    sent = request.call_args.kwargs["json"]
    assert sent["variables"] == {"owner": "o", "repo": "r", "ref": "HEAD", "limit": 30, "p0": "a.py", "p1": "b/"}
    assert "$p1: String!" in sent["query"] and "$p2" not in sent["query"]


@pytest.mark.parametrize(
    "slow",
    [requests.Timeout("slow"), response(502, {}), response(200, {"data": None, "errors": [{"message": "Timeout"}]})],
)
def test_path_contributors_does_without_sizes_when_they_take_too_long(slow):
    plain = commit("1", "ann")
    del plain["changedFilesIfAvailable"]
    _, request = run(GithubPathContributorsTool, PATHS, [slow, histories([plain], [])])
    assert scores(request) == [("ann", 1.0)]
    queries = [call.kwargs["json"]["query"] for call in request.call_args_list]
    assert ["changedFilesIfAvailable" in q for q in queries] == [True, False]


def test_path_contributors_asks_for_many_paths_in_parts():
    paths = "\n".join(f"{i}.py" for i in range(7))
    nothing = [[]] * 4
    replies = [
        histories([commit("1", "ann")], *nothing),
        histories([commit("1", "ann")], [commit("2", "ann")]),
    ]
    _, request = run(GithubPathContributorsTool, {**PATHS, "paths": paths}, replies)
    sent = [call.kwargs["json"]["variables"] for call in request.call_args_list]
    assert [[v for k, v in s.items() if k.startswith("p")] for s in sent] == [
        ["0.py", "1.py", "2.py", "3.py", "4.py"],
        ["5.py", "6.py"],
    ]
    assert scores(request) == [("ann", 3.0)]


def test_path_contributors_looks_at_the_folders_around():
    parameters = {
        **PATHS,
        "paths": "w/a/b/c.py\nx/y/z/new.py\nx/y/q.py\ntop.py",
        "logins": "Ann\nbob",
        "look_around": True,
    }
    stranger = commit("9", "eve")
    replies = [
        histories([commit("1", "ann")], [stranger], [stranger], []),
        # x/y/z and x/y; nothing is around top.py.
        histories([commit("2", "bob", files=10_000)], [commit("3", "Bob", files=4)]),
        # x/y again, for x/y/z/new.py.
        histories([commit("3", "Bob", files=4)]),
    ]
    _, request = run(GithubPathContributorsTool, parameters, replies)
    sent = [call.kwargs["json"]["variables"] for call in request.call_args_list]
    assert [[v for k, v in s.items() if k.startswith("p")] for s in sent[1:]] == [["x/y/z", "x/y"], ["x/y"]]
    found = [
        (p["read_at"], [(who["login"], round(who["score"], 3)) for who in p["people"]])
        for p in request.variables["paths"]
    ]
    assert found == [("w/a/b/c.py", [("ann", 1.0)]), ("x/y", [("Bob", 0.125)]), ("x/y", [("Bob", 0.25)]), ("top.py", [])]

    # What the paths say holds when the folders cannot be read.
    refused = response(200, {"data": None, "errors": [{"message": "Timeout"}]})
    _, request = run(GithubPathContributorsTool, parameters, [replies[0], refused, refused])
    assert request.variables["success"] and scores(request) == [("ann", 1.0)]


def test_issues_by_number():
    found = {
        "i0": {"number": 3, "title": "t", "state": "OPEN", "url": "u", "author": {"login": "ann"}},
        "i1": {},
        "i2": None,
        "i3": {"number": 9, "title": "t", "state": "CLOSED", "url": "u", "author": None},
    }
    refused = [{"type": "NOT_FOUND", "message": "Could not resolve to an issue or pull request with the number of 5."}]
    reply = response(200, {"data": {"repository": found}, "errors": refused})
    _, request = run(GithubIssuesByNumberTool, {"owner": "o", "repo": "r", "numbers": "#3, 4\n5\n9\n3"}, reply)
    assert [(i["number"], i["author"]) for i in request.variables["issues"]] == [(3, "ann"), (9, "")]
    sent = request.call_args.kwargs["json"]["variables"]
    assert sent == {"owner": "o", "repo": "r", "n0": 3, "n1": 4, "n2": 5, "n3": 9}


@pytest.mark.parametrize(
    ("numbers", "reply", "error"),
    [
        ("x", [], "Numbers must be whole numbers, one per line"),
        ("1", response(200, {"data": None, "errors": [{"message": "Timeout"}]}), "❌ Timeout"),
    ],
)
def test_issues_by_number_failing(numbers, reply, error):
    _, request = run(GithubIssuesByNumberTool, {"owner": "o", "repo": "r", "numbers": numbers}, reply)
    assert request.variables == {"success": False, "issues": [], "error": error}


def test_issues_by_number_without_numbers_asks_nothing():
    _, request = run(GithubIssuesByNumberTool, {"owner": "o", "repo": "r", "numbers": " "}, [])
    assert request.variables == {"success": True, "issues": [], "error": ""}
    assert not request.called


def test_path_contributors_without_paths_asks_nothing():
    _, request = run(GithubPathContributorsTool, {**PATHS, "paths": " \n"}, [])
    assert request.variables == {"success": True, "people": [], "paths": [], "error": ""}
    assert not request.called


@pytest.mark.parametrize(
    ("changed", "reply", "error"),
    [
        ({"paths": "\n".join(map(str, range(21)))}, [], "Too many paths: 21, at most 20"),
        ({"repo": ""}, [], "Please input repo"),
        ({"weights": "1"}, [], "3 paths but 1 weights"),
        ({"weights": "a"}, [], "Weights must be numbers, one per line"),
        ({"ignore_titles": "("}, [], "Ignored titles is not a regular expression: missing ), unterminated subpattern at position 0"),
        ({"ref": "x"}, response(200, {"data": {"repository": {"object": None}}}), "❌ x is not a commit, branch or tag of o/r"),
        ({}, response(200, {"data": None, "errors": [{"message": "Timeout"}]}), "❌ Timeout"),
    ],
)
def test_path_contributors_failing(changed, reply, error):
    _, request = run(GithubPathContributorsTool, {**PATHS, **changed}, reply)
    assert request.variables == {"success": False, "people": [], "paths": [], "error": error}
    with pytest.raises(InvokeError):
        run(GithubPathContributorsTool, {**PATHS, **changed, "fail_on_error": True}, reply)


def test_commits():
    def item(sha, login, parents=1):
        author = login and {"login": login}
        about = {"message": f"{sha}\n\nmore", "committer": {"date": "2026-01-01T00:00:00Z"}}
        return {"sha": sha, "author": author, "commit": about, "parents": [{}] * parents}

    pages = [
        response(200, [item("a", "ann")], {"next": {"url": "x"}}),
        response(200, [item("b", None, parents=2)]),
    ]
    _, request = run(GithubPullCommitsTool, PULL, pages)
    assert request.variables["commits"] == [
        {"sha": "a", "message": "a\n\nmore", "author": "ann", "date": "2026-01-01T00:00:00Z", "parents": 1},
        {"sha": "b", "message": "b\n\nmore", "author": "", "date": "2026-01-01T00:00:00Z", "parents": 2},
    ]
    assert [call.kwargs["params"]["page"] for call in request.call_args_list] == [1, 2]


def test_hunks():
    # A changed line may look like a header after its "+" or "-".
    tricky = "@@ -1 +1 @@\n-@@ -5 +5 @@\n+@@ -6 +6 @@"
    pages = [
        response(200, [{"filename": "a.py", "status": "modified", "patch": PATCH}, {"filename": "big.bin"}], MORE),
        response(
            200,
            [
                {"filename": "b.diff", "status": "modified", "patch": tricky},
                {"filename": "c.py", "status": "removed", "patch": "@@ -1,2 +0,0 @@\n-x\n-y"},
            ],
        ),
    ]
    text, request = run(GithubPullHunksTool, PULL, pages)
    hunks = request.variables["hunks"]
    assert [(h["path"], h["status"], h["start_line"], h["end_line"]) for h in hunks] == [
        ("a.py", "modified", 1, 3),
        ("a.py", "modified", 10, 11),
        ("b.diff", "modified", 1, 1),
        ("c.py", "removed", 0, 0),
    ]
    assert "\n".join(h["patch"] for h in hunks[:2]) == PATCH
    assert hunks[2]["patch"] == tricky
    assert request.variables["files_without_patch"] == ["big.bin"]
    assert json.loads(text)["hunks"] == hunks


@pytest.mark.parametrize(
    ("exclude", "kept"),
    [
        ("", ["uv.lock", "web/pnpm-lock.yaml", "web/__snapshots__/a.txt", "web/src/b.ts", "old/c.py"]),
        ("*.lock\n*-lock.yaml\n\n __snapshots__ ", ["web/src/b.ts", "old/c.py"]),
        # With a slash, a pattern is matched against the whole path.
        ("web/*", ["uv.lock", "old/c.py"]),
        ("src/*", ["uv.lock", "web/pnpm-lock.yaml", "web/__snapshots__/a.txt", "web/src/b.ts", "old/c.py"]),
    ],
)
def test_hunks_without_excluded_files(exclude, kept):
    paths = ["uv.lock", "web/pnpm-lock.yaml", "web/__snapshots__/a.txt", "web/src/b.ts", "old/c.py"]
    files = [{"filename": path, "patch": "@@ -1 +1 @@\n-a\n+b"} for path in paths]
    _, request = run(GithubPullHunksTool, {**PULL, "exclude": exclude}, response(200, files))
    assert [h["path"] for h in request.variables["hunks"]] == kept


def test_hunks_that_add_lines():
    deletion = "@@ -20,3 +21,2 @@\n a\n-b\n c"
    files = [
        {"filename": "a.py", "status": "modified", "patch": f"{PATCH}\n{deletion}"},
        {"filename": "b.py", "status": "removed", "patch": "@@ -1,2 +0,0 @@\n-x\n-y"},
    ]
    _, request = run(GithubPullHunksTool, {**PULL, "added_only": True}, response(200, files))
    assert [(h["path"], h["start_line"]) for h in request.variables["hunks"]] == [("a.py", 1), ("a.py", 10)]


def test_no_output_has_a_name_dify_reserves():
    """Dify refuses the whole answer of a tool that gives one of these as a variable."""
    tools = Path(__file__).parent.parent / "tools"
    for path in tools.glob("*.yaml"):
        outputs = yaml.safe_load(path.read_text(encoding="utf-8")).get("output_schema", {}).get("properties", {})
        assert not {"json", "text", "files"} & outputs.keys(), path.name
