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
    """The tool's text output and the request it sent, if any."""
    tool = tool_class.__new__(tool_class)
    tool.runtime = SimpleNamespace(credentials={"access_tokens": "t"})
    tool.response_type = ToolInvokeMessage
    with patch.object(requests.Session, "request", return_value=reply) as request:
        (message,) = tool._invoke(parameters)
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
    request.assert_not_called()


def test_review_says_why_github_refused_a_line():
    reply = response(422, {"message": "Unprocessable Entity", "errors": ["Line could not be resolved"]})
    comments = [{"path": "a.py", "line": 999, "body": "x"}]
    text, _ = run(GithubCreatePullReviewTool, {**REVIEW, "comments": comments}, reply)
    assert "Line could not be resolved" in text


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
