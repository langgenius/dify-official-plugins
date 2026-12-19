"""Creating a review with inline comments, and paging through a pull request's files."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests
import yaml
from dify_plugin.entities.tool import ToolInvokeMessage
from dify_plugin.errors.model import InvokeError

from tools.github_code_owners import GithubCodeOwnersTool, Rule
from tools.github_commit_checks import GithubCommitChecksTool
from tools.github_create_pull_review import GithubCreatePullReviewTool
from tools.github_issue_comment import GithubIssueCommentTool
from tools.github_issues_by_number import GithubIssuesByNumberTool
from tools.github_pull_comments import GithubPullCommentsTool
from tools.github_pull_commits import GithubPullCommitsTool
from tools.github_pull_detail import GithubPullDetailTool
from tools.github_pull_files import GithubPullFilesTool
from tools.github_pull_hunks import GithubPullHunksTool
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


OWNERS = {"owner": "o", "repo": "r", "ref": "base", "paths": "api/a.py\n\nweb/b.tsx\napi/tests/t.py\nREADME.md\napi/a.py"}
CODEOWNERS = """
# comment
*               @root
/api/           @Ann @bob  # trailing comment
/api/tests/     @eve
*.tsx           @cy someone@example.com
docs/           @org/docs
"""


def raw(status, text=""):
    return SimpleNamespace(status_code=status, text=text, json=lambda: {"message": "x"}, links={})


def owned(request):
    return [(p["path"], p["owners"]) for p in request.variables["paths"]]


def test_code_owners():
    _, request = run(GithubCodeOwnersTool, OWNERS, [raw(404), raw(200, CODEOWNERS)])
    assert request.variables["file"] == "CODEOWNERS"
    assert owned(request) == [
        ("api/a.py", ["Ann", "bob"]),
        ("web/b.tsx", ["cy"]),
        ("api/tests/t.py", ["eve"]),
        ("README.md", ["root"]),
    ]
    urls = [(call.kwargs["url"], call.kwargs["params"]) for call in request.call_args_list]
    assert urls == [
        ("https://api.github.com/repos/o/r/contents/.github/CODEOWNERS", {"ref": "base"}),
        ("https://api.github.com/repos/o/r/contents/CODEOWNERS", {"ref": "base"}),
    ]


def test_code_owners_of_some_people_fall_back_to_the_rule_before():
    _, request = run(GithubCodeOwnersTool, {**OWNERS, "logins": "@ann, root"}, raw(200, CODEOWNERS))
    assert owned(request) == [
        ("api/a.py", ["Ann"]),
        ("web/b.tsx", ["root"]),
        ("api/tests/t.py", ["Ann"]),
        ("README.md", ["root"]),
    ]


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        ("*.js", "a/b/c.js", True),
        ("/build/logs/", "build/logs/x/y.log", True),
        ("/build/logs/", "x/build/logs/y.log", False),
        ("docs/*", "docs/a.md", True),
        ("docs/*", "docs/a/b.md", False),
        ("apps/", "x/apps/a.js", True),
        ("**/logs", "a/b/logs/x", True),
        ("/a/**/b.py", "a/b.py", True),
        ("/a/**/b.py", "a/x/y/b.py", True),
        ("a?.py", "ab.py", True),
        ("a?.py", "a/.py", False),
        ("api", "api/x.py", True),
        ("/api/tests/*/services/test_trigger*", "api/tests/e2e/services/test_trigger_x.py", True),
        ("my\\ file.txt", "my file.txt", True),
    ],
)
def test_code_owner_patterns(pattern, path, matches):
    assert Rule(pattern, []).matches(path) is matches


def test_code_owners_without_the_file():
    _, request = run(GithubCodeOwnersTool, OWNERS, [raw(404)] * 3)
    assert request.variables["file"] == ""
    assert owned(request)[0] == ("api/a.py", [])


def test_code_owners_without_paths_asks_nothing():
    _, request = run(GithubCodeOwnersTool, {**OWNERS, "paths": " \n"}, [])
    assert request.variables == {"success": True, "file": "", "paths": [], "error": ""}
    assert not request.called


def test_code_owners_failing():
    _, request = run(GithubCodeOwnersTool, OWNERS, raw(403))
    assert not request.variables["success"] and request.variables["paths"] == []
    with pytest.raises(InvokeError):
        run(GithubCodeOwnersTool, {**OWNERS, "fail_on_error": True}, raw(403))
    _, request = run(GithubCodeOwnersTool, {**OWNERS, "paths": "\n".join(map(str, range(3001)))}, [])
    assert request.variables["error"] == "Too many paths: 3001, at most 3000"


CHECKS = {"owner": "o", "repo": "r", "sha": "abc"}


def rollup(nodes, after=None):
    page = {"hasNextPage": after is not None, "endCursor": after}
    found = {"statusCheckRollup": {"contexts": {"pageInfo": page, "nodes": nodes}}}
    return response(200, {"data": {"repository": {"object": found}}})


def check_run(name, conclusion="SUCCESS", status="COMPLETED"):
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion}


def test_commit_checks():
    status = {"__typename": "StatusContext", "context": "ci/x", "state": "SUCCESS"}
    replies = [rollup([check_run("api / test"), None], after="c1"), rollup([check_run("lint", "NEUTRAL"), status])]
    _, request = run(GithubCommitChecksTool, {**CHECKS, "required": "api / *\nci/x"}, replies)
    assert request.variables["state"] == "passed" and request.variables["detail"] == ""
    assert [c["state"] for c in request.variables["checks"]] == ["success", "skipped", "success"]
    assert request.call_args.kwargs["json"]["variables"]["after"] == "c1"


@pytest.mark.parametrize(
    ("nodes", "required", "state", "detail"),
    [
        ([check_run("a", "FAILURE"), check_run("b", None, "IN_PROGRESS")], "", "failed", "failed: `a`"),
        ([check_run("a"), check_run("b", None, "QUEUED")], "", "pending", "still running: `b`"),
        ([check_run("web / test", "SKIPPED")], "web / *", "pending", "did not run: `web / *`"),
        ([check_run("a")], "web / *, b", "pending", "did not run: `web / *`, `b`"),
        (
            [check_run(f"j{i}", "FAILURE") for i in range(7)],
            "",
            "failed",
            "failed: `j0`, `j1`, `j2`, `j3`, `j4` (+2 more)",
        ),
        ([], "", "passed", ""),
    ],
)
def test_commit_checks_state(nodes, required, state, detail):
    _, request = run(GithubCommitChecksTool, {**CHECKS, "required": required}, rollup(nodes))
    assert (request.variables["state"], request.variables["detail"]) == (state, detail)


def test_commit_checks_of_a_commit_without_any():
    nothing = response(200, {"data": {"repository": {"object": {"statusCheckRollup": None}}}})
    _, request = run(GithubCommitChecksTool, CHECKS, nothing)
    assert (request.variables["state"], request.variables["checks"]) == ("passed", [])


def test_commit_checks_failing():
    refused = response(200, {"data": None, "errors": [{"message": "Bad"}]})
    _, request = run(GithubCommitChecksTool, CHECKS, refused)
    assert request.variables == {"success": False, "checks": [], "state": "", "detail": "", "error": "❌ Bad"}


COMMENT = {"owner": "o", "repo": "r", "issue_number": 7, "body": "hi <!-- m -->", "marker": "<!-- m -->"}


def comment(number, body, login="me", kind="User"):
    return {"id": number, "body": body, "user": {"login": login, "type": kind}, "html_url": f"u{number}"}


def test_comment_with_a_marker_updates_its_own():
    theirs = comment(1, "<!-- m --> copied", login="eve")
    mine = comment(2, "old <!-- m -->", login="Me")
    replies = [
        response(200, {"login": "me"}),
        response(200, [theirs, mine]),
        response(200, comment(2, COMMENT["body"])),
    ]
    _, request = run(GithubIssueCommentTool, COMMENT, replies)
    assert request.variables == {"success": True, "url": "u2", "error": ""}
    last = request.call_args.kwargs
    assert (last["method"], last["url"]) == ("PATCH", "https://api.github.com/repos/o/r/issues/comments/2")


def test_comment_with_a_marker_adds_one_when_there_is_none():
    replies = [
        response(200, {"login": "me"}),
        response(200, [comment(1, "<!-- m -->", login="eve")]),
        response(201, comment(3, "x")),
    ]
    _, request = run(GithubIssueCommentTool, COMMENT, replies)
    assert request.call_args.kwargs["method"] == "POST" and request.variables["url"] == "u3"


def test_comment_with_a_marker_leaves_one_that_says_the_same():
    replies = [response(200, {"login": "me"}), response(200, [comment(2, COMMENT["body"])])]
    _, request = run(GithubIssueCommentTool, COMMENT, replies)
    assert request.call_count == 2 and request.variables["url"] == "u2"


def test_comment_as_an_app_updates_its_bot_comment():
    bot = comment(2, "<!-- m -->", "x[bot]", "Bot")
    replies = [response(200, [comment(1, "<!-- m -->"), bot]), response(200, comment(2, "x"))]
    with patch("tools.github_issue_comment.is_github_app", return_value=True):
        _, request = run(GithubIssueCommentTool, COMMENT, replies)
    assert request.call_args.kwargs["url"].endswith("/issues/comments/2")


def test_comment_body_must_hold_its_marker():
    _, request = run(GithubIssueCommentTool, {**COMMENT, "body": "hi"}, [])
    assert request.variables["error"] == "❌ The body must contain the marker, or the comment cannot be found again"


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
