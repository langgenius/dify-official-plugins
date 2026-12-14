"""Creating a review with inline comments, and paging through a pull request's files."""

import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests

from dify_plugin.entities.tool import ToolInvokeMessage
from tools.github_create_pull_review import GithubCreatePullReviewTool
from tools.github_pull_files import GithubPullFilesTool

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
