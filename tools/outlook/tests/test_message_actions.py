import base64
import copy
import json
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import requests
import yaml
from dify_plugin.file.file import File

from tools import graph_client
from tools.add_attachment_to_draft import AddAttachmentToDraftTool
from tools.forward_message import ForwardMessageTool
from tools.graph_client import GraphAuthError, GraphContext
from tools.mail_client import (
    DIRECT_UPLOAD_LIMIT,
    MAX_ATTACHMENT_SIZE,
    UPLOAD_CHUNK_SIZE,
    MailError,
    upload_attachment,
)
from tools.reply_all_message import ReplyAllMessageTool
from tools.reply_message import ReplyMessageTool


def recipient(address, name=None):
    return {"emailAddress": {"address": address, **({"name": name} if name else {})}}


DRAFT = {
    "id": "draft/id+=",
    "subject": "RE: Proposal",
    "conversationId": "original-conversation",
    "webLink": "https://outlook.office.com/mail/draft",
    "isDraft": True,
    "toRecipients": [recipient("reply-to@contoso.com", "Reply address")],
    "ccRecipients": [recipient("copied@contoso.com")],
    "body": {"contentType": "html", "content": "<p>Reply</p><hr>Original HTML and quoted headers"},
}
CASES = [
    (ReplyMessageTool, "createReply"),
    (ReplyAllMessageTool, "createReplyAll"),
    (ForwardMessageTool, "createForward"),
]
GRAPH = GraphContext(
    "graph-bearer-token", "https://graph.microsoft.com/v1.0", "https://graph.microsoft.com/v1.0/me"
)
SIGNED_UPLOAD = "https://outlook.office.com/AttachmentSessions('session')?authtoken=upload-secret"
LOCATION = "https://outlook.office.com/api/v2.0/Users('u')/Messages('d')/Attachments('attachment%2Fid%2B%3D')"


def response(payload=None, status=200, headers=None):
    result = requests.Response()
    result.status_code = status
    result._content = json.dumps(payload).encode() if payload is not None else b""
    result.headers.update(headers or {})
    return result


def file_of_size(size):
    file = File(
        url="https://files.example/report.pdf",
        type="document",
        size=size,
        filename="report.pdf",
        extension=".pdf",
        mime_type="application/pdf",
    )
    file._blob = b"x" * size
    return file


def invoke(cls, parameters, credentials=None, storage=None):
    tool = cls.__new__(cls)
    tool.runtime = SimpleNamespace(
        credentials=credentials or {"access_token": "graph-bearer-token"}, user_id="chat-user"
    )
    if storage is not None:
        tool.session = SimpleNamespace(storage=storage)
    tool.create_text_message = lambda text: ("text", text)
    tool.create_json_message = lambda data: ("json", data)
    tool.create_variable_message = lambda name, value: ("var", name, value)
    messages = list(tool.invoke(dict(parameters)))
    out = {m[1]: m[2] for m in messages if m[0] == "var"}
    if cls in (ReplyMessageTool, ReplyAllMessageTool, ForwardMessageTool):
        for name in ("draft_id", "subject", "conversation_id", "web_link", "error"):
            assert isinstance(out[name], str), name
        for name in ("sent", "success"):
            assert isinstance(out[name], bool), name
        for name in ("to", "cc"):
            assert isinstance(out[name], list) and all(isinstance(v, str) for v in out[name])
        assert next(m[1] for m in messages if m[0] == "json") == out
    return out, messages


@pytest.fixture
def graph_calls(monkeypatch):
    calls = []

    def install(answer):
        def request(method, url, **kwargs):
            calls.append((method, url, kwargs))
            return answer(method, url, **kwargs)

        for method in ("get", "post", "patch", "put", "delete"):
            monkeypatch.setattr(
                requests, method, lambda url, _method=method, **kw: request(_method, url, **kw)
            )
        return calls

    install(lambda *a, **k: pytest.fail("Unexpected HTTP request"))
    return install


@pytest.mark.parametrize("cls,action", CASES)
@pytest.mark.parametrize("mode", ["oauth", "service_principal", "per_user"])
@pytest.mark.parametrize("send", [False, True])
def test_native_draft_and_send_with_each_authorization(
    cls, action, mode, send, graph_calls, monkeypatch
):
    credentials = {"access_token": "oauth-token"}
    expected_token, mailbox = "oauth-token", "me"
    params = {"message_id": "source/id+=", "comment": "Accepted"}
    if send:
        params["send"] = True
    if mode == "service_principal":
        credentials = {
            "tenant_id": "tenant",
            "client_id": "app",
            "client_secret": "secret",
            "mailbox": "default@contoso.com",
        }
        monkeypatch.setattr(graph_client, "acquire_app_token", lambda *a: "app-token")
        params["mailbox"] = "team+sales@contoso.com"
        expected_token, mailbox = "app-token", "users/team%2Bsales@contoso.com"
    elif mode == "per_user":
        credentials = {"auth_mode": "per_user", "client_id": "app", "client_secret": "secret"}

        def user_token(credentials, tool):
            assert tool.runtime.user_id == "chat-user"
            return "user-token"

        monkeypatch.setattr(graph_client, "user_access_token", user_token)
        expected_token = "user-token"
    expected_payload = {"comment": "<p>Accepted</p>"}
    if action == "createForward":
        params["to_recipients"] = "recipient@contoso.com"
        expected_payload["toRecipients"] = [recipient("recipient@contoso.com")]
    native_draft = copy.deepcopy(DRAFT)
    if action == "createForward":
        native_draft.update(
            subject="FW: Proposal",
            conversationId="forward-conversation",
            toRecipients=expected_payload["toRecipients"],
            ccRecipients=[],
        )

    def answer(method, url, **kw):
        assert kw["headers"]["Authorization"] == f"Bearer {expected_token}"
        assert method == "post"
        if url.endswith("/send"):
            assert (
                url == f"https://graph.microsoft.com/v1.0/{mailbox}/messages/draft%2Fid%2B%3D/send"
            )
            assert "json" not in kw
            return response(status=202)
        assert (
            url == f"https://graph.microsoft.com/v1.0/{mailbox}/messages/source%2Fid%2B%3D/{action}"
        )
        assert kw["json"] == expected_payload
        return response(native_draft, 201)

    calls = graph_calls(answer)
    out, messages = invoke(cls, params, credentials)
    assert out["success"] is True and out["sent"] is send and out["error"] == ""
    assert out["draft_id"] == DRAFT["id"]
    assert out["subject"] == native_draft["subject"]
    assert out["conversation_id"] == native_draft["conversationId"]
    assert out["to"] == [r["emailAddress"]["address"] for r in native_draft["toRecipients"]]
    assert out["cc"] == [r["emailAddress"]["address"] for r in native_draft["ccRecipients"]]
    assert out["web_link"] == DRAFT["webLink"]
    assert next(m[1] for m in messages if m[0] == "json") == out
    assert len(calls) == (2 if send else 1)


@pytest.mark.parametrize(
    "body_type,comment,expected",
    [
        (
            "text",
            '<hi> & "you"\r\nnext\r\n \r\nlast',
            "<p>&lt;hi&gt; &amp; &quot;you&quot;<br>next</p><p>last</p>",
        ),
        ("html", "<p>Hello <strong>team</strong></p>", "<p>Hello <strong>team</strong></p>"),
        (None, "Hello\nteam", "<p>Hello<br>team</p>"),
        ("", "Hello\nteam", "<p>Hello<br>team</p>"),
        (" TEXT ", "Hello\nteam", "<p>Hello<br>team</p>"),
        (" HTML ", "<p>Hello</p>", "<p>Hello</p>"),
    ],
)
def test_comment_preserves_formatting_without_replacing_original_body(
    body_type, comment, expected, graph_calls
):
    def answer(method, url, **kw):
        assert kw["json"] == {"comment": expected}
        return response(DRAFT, 201)

    calls = graph_calls(answer)
    out, _ = invoke(
        ReplyMessageTool, {"message_id": "source", "comment": comment, "body_type": body_type}
    )
    assert out["success"] and not out["sent"]
    assert len(calls) == 1


def test_append_recipients_preserves_native_lists_and_quoted_body(graph_calls):
    expected_to = DRAFT["toRecipients"] + [recipient("new@contoso.com", "New")]
    expected_cc = DRAFT["ccRecipients"] + [recipient("extra@contoso.com")]

    def answer(method, url, **kw):
        if method == "post":
            return response(DRAFT, 201)
        assert method == "patch"
        assert kw["json"] == {"toRecipients": expected_to, "ccRecipients": expected_cc}
        return response({**DRAFT, **kw["json"]})

    calls = graph_calls(answer)
    out, _ = invoke(
        ReplyAllMessageTool,
        {
            "message_id": "source",
            "comment": "Hello",
            "additional_to": "REPLY-TO@contoso.com, copied@contoso.com, New <new@contoso.com>, ",
            "additional_cc": "NEW@contoso.com,, extra@contoso.com, EXTRA@contoso.com",
        },
    )
    assert out["success"] and out["to"] == ["reply-to@contoso.com", "new@contoso.com"]
    assert out["cc"] == ["copied@contoso.com", "extra@contoso.com"]
    assert len(calls) == 2


@pytest.mark.parametrize("cls,action", CASES)
@pytest.mark.parametrize(
    "bad",
    [
        {"message_id": None},
        {"message_id": " "},
        {"comment": ""},
        {"comment": []},
        {"body_type": "markdown"},
        {"body_type": False},
        {"send": "false"},
        {"send": "true"},
        {"send": 1},
        {"send": None},
        {"additional_to": "invalid"},
        {"additional_to": "a@@contoso.com"},
        {"additional_to": "a@contoso.com; b@contoso.com"},
        {"additional_cc": "a@contoso.com\nBcc: hidden@contoso.com"},
        {"attachments": "not a file list"},
        {"attachments": {}},
        {"attachments": False},
        {"attachments": [{"filename": "report.pdf"}]},
    ],
)
def test_invalid_parameters_do_not_create_or_send(cls, action, bad, graph_calls):
    out, _ = invoke(
        cls,
        {"message_id": "source", "comment": "Hello", "to_recipients": "to@contoso.com", **bad},
    )
    assert not out["success"] and not out["sent"] and out["error"]
    assert out["draft_id"] == ""


def test_forward_requires_recipients(graph_calls):
    out, _ = invoke(ForwardMessageTool, {"message_id": "source", "comment": "Hello"})
    assert not out["success"] and "recipients" in out["error"]


@pytest.mark.parametrize("cls,action", CASES)
def test_unsigned_user_gets_sign_in_link_without_creating_a_draft(
    cls, action, graph_calls, monkeypatch
):
    def need_sign_in(*a, **kw):
        raise GraphAuthError("Sign in to Microsoft: https://login.example.com/signin")

    monkeypatch.setattr(graph_client, "user_access_token", need_sign_in)
    out, messages = invoke(
        cls,
        {"message_id": "source", "comment": "Hello", "to_recipients": "to@contoso.com"},
        {"auth_mode": "per_user", "client_id": "app", "client_secret": "secret"},
    )
    assert not out["success"] and out["draft_id"] == ""
    assert "https://login.example.com/signin" in out["error"]


@pytest.mark.parametrize("cls,action", CASES)
@pytest.mark.parametrize(
    "stage,status", [("create", 404), ("patch", 429), ("attachment", 403), ("send", 403)]
)
def test_failure_stops_pipeline_and_returns_existing_draft(cls, action, stage, status, graph_calls):
    def answer(method, url, **kw):
        current = (
            "send"
            if url.endswith("/send")
            else "attachment"
            if url.endswith("/attachments")
            else "patch"
            if method == "patch"
            else "create"
        )
        if current == stage:
            return response({"error": {"code": "GraphError", "message": "Request failed"}}, status)
        assert current != "send", "A failed earlier step must prevent sending"
        return response({**DRAFT, **(kw.get("json") or {})}, 201 if method == "post" else 200)

    calls = graph_calls(answer)
    out, _ = invoke(
        cls,
        {
            "message_id": "source",
            "comment": "Hi",
            "to_recipients": "to@contoso.com",
            "send": True,
            "additional_to": "extra@contoso.com",
            "attachments": [file_of_size(3)],
        },
    )
    assert not out["success"] and not out["sent"] and str(status) in out["error"]
    assert out["draft_id"] == ("" if stage == "create" else DRAFT["id"])
    assert len(calls) == ["create", "patch", "attachment", "send"].index(stage) + 1


@pytest.mark.parametrize("cls,action", CASES)
@pytest.mark.parametrize("stage", ["create", "send"])
@pytest.mark.parametrize("status", [None, 408, 500, 502, 503, 504])
def test_timeout_reports_unknown_result_without_retrying_or_exposing_credentials(
    cls, action, stage, status, graph_calls
):
    def answer(method, url, **kw):
        if stage == "create" or url.endswith("/send"):
            detail = f"Secret URL {SIGNED_UPLOAD} and graph-bearer-token"
            if status is None:
                raise requests.Timeout(detail)
            return response({"error": {"code": "Timeout", "message": detail}}, status)
        return response(DRAFT, 201)

    calls = graph_calls(answer)
    out, messages = invoke(
        cls,
        {"message_id": "source", "comment": "Hi", "send": True, "to_recipients": "to@contoso.com"},
    )
    assert not out["success"] and not out["sent"]
    assert "unknown" in out["error"]
    assert "Sent Items" in out["error"] if stage == "send" else "Drafts" in out["error"]
    assert "upload-secret" not in str(messages) and "graph-bearer-token" not in str(messages)
    assert out["draft_id"] == ("" if stage == "create" else DRAFT["id"])
    assert len(calls) == (1 if stage == "create" else 2)


@pytest.mark.parametrize("cls,action", CASES)
@pytest.mark.parametrize("attachments", [[], None, [None], [""]])
def test_empty_workflow_inputs_keep_draft_defaults(cls, action, attachments, graph_calls):
    calls = graph_calls(lambda *a, **kw: response(DRAFT, 201))
    out, _ = invoke(
        cls,
        {
            "message_id": "source",
            "comment": "Hi",
            "body_type": "",
            "additional_to": " \t",
            "additional_cc": ", ,",
            "attachments": attachments,
            "to_recipients": "to@contoso.com",
        },
    )
    assert out["success"] and not out["sent"] and len(calls) == 1
    assert out["to"] == ["reply-to@contoso.com"] and out["cc"] == ["copied@contoso.com"]


def test_forward_deduplicates_primary_recipients_and_ignores_empty_fragments(graph_calls):
    expected = [recipient("a@contoso.com", "First"), recipient("b@contoso.com")]

    def answer(method, url, **kw):
        assert url.endswith("/createForward") and kw["json"]["toRecipients"] == expected
        return response({**DRAFT, "toRecipients": expected}, 201)

    calls = graph_calls(answer)
    out, _ = invoke(
        ForwardMessageTool,
        {
            "message_id": "source",
            "comment": "Hi",
            "to_recipients": "First <a@contoso.com>,, A@contoso.com, b@contoso.com, ",
        },
    )
    assert out["success"] and out["to"] == ["a@contoso.com", "b@contoso.com"]
    assert len(calls) == 1


@pytest.mark.parametrize("cls", [cls for cls, _ in CASES] + [AddAttachmentToDraftTool])
def test_sdk_storage_failure_still_returns_typed_error_outputs(cls, graph_calls, failing_storage):
    out, messages = invoke(
        cls,
        {
            "message_id": "source",
            "comment": "Hi",
            "to_recipients": "to@contoso.com",
            "send": True,
            "draft_id": "draft",
            "file_to_attach": [file_of_size(3)],
        },
        {
            "auth_mode": "per_user",
            "client_id": "app",
            "client_secret": "secret",
            "redirect_uri": "https://dify.example/callback",
        },
        storage=failing_storage,
    )
    assert not out["success"] and "sign-in storage" in out["error"]
    assert "private-storage-detail" not in str(messages)
    if cls is AddAttachmentToDraftTool:
        assert out["attachments"] == [] and out["count"] == 0
    else:
        assert not out["sent"] and out["draft_id"] == ""


def test_send_waits_for_every_attachment(graph_calls):
    attachments = [file_of_size(2), file_of_size(3)]
    uploaded = []

    def answer(method, url, **kw):
        if url.endswith("/attachments"):
            uploaded.append(base64.b64decode(kw["json"]["contentBytes"]))
            return response({"id": f"attachment-{len(uploaded)}", "size": len(uploaded[-1])}, 201)
        if url.endswith("/send"):
            assert uploaded == [b"xx", b"xxx"]
            return response(status=202)
        return response(DRAFT, 201)

    calls = graph_calls(answer)
    out, _ = invoke(
        ReplyMessageTool,
        {"message_id": "source", "comment": "Hi", "send": True, "attachments": attachments},
    )
    assert out["success"] and out["sent"] and len(calls) == 4


@pytest.mark.parametrize("host", ["graph.microsoft.us", "dod-graph.microsoft.us"])
def test_government_cloud_rejects_large_file_before_creating_draft(host, graph_calls):
    out, _ = invoke(
        ReplyMessageTool,
        {
            "message_id": "source",
            "comment": "Hi",
            "attachments": [file_of_size(DIRECT_UPLOAD_LIMIT)],
        },
        {"access_token": "user-token", "graph_base_url": f"https://{host}"},
    )
    assert not out["success"] and out["draft_id"] == "" and "does not support" in out["error"]


def test_oversize_metadata_is_rejected_before_reading_or_creating(graph_calls, monkeypatch):
    file = File(
        url="https://files.example/large.pdf",
        type="document",
        filename="large.pdf",
        size=MAX_ATTACHMENT_SIZE + 1,
    )
    monkeypatch.setattr(httpx, "get", lambda *a, **kw: pytest.fail("Oversized file was downloaded"))

    out, _ = invoke(
        ReplyMessageTool,
        {"message_id": "source", "comment": "Hi", "attachments": [file.model_dump(mode="json")]},
    )
    assert not out["success"] and out["draft_id"] == "" and "25 MB" in out["error"]


@pytest.mark.parametrize(
    "size,large",
    [
        (0, False),
        (3_000_000, False),
        (3 * 1024 * 1024 - 1, False),
        (3 * 1024 * 1024, True),
        (MAX_ATTACHMENT_SIZE, True),
    ],
)
def test_attachment_upload_boundaries_and_byte_ranges(size, large, graph_calls):
    next_offset = 0

    def answer(method, url, **kw):
        nonlocal next_offset
        if method == "post":
            assert kw["headers"]["Authorization"] == "Bearer graph-bearer-token"
            if not large:
                assert url.endswith("/messages/draft%2Fid%2B%3D/attachments")
                assert base64.b64decode(kw["json"]["contentBytes"]) == b"x" * size
                return response({"id": "small", "name": "report.pdf", "size": size}, 201)
            assert url.endswith("/attachments/createUploadSession")
            assert kw["json"]["AttachmentItem"]["size"] == size
            return response({"uploadUrl": SIGNED_UPLOAD, "nextExpectedRanges": ["0-"]}, 201)
        assert method == "put" and url == SIGNED_UPLOAD
        assert "Authorization" not in kw["headers"] and kw["allow_redirects"] is False
        match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", kw["headers"]["Content-Range"])
        start, end, total = map(int, match.groups())
        assert start == next_offset and total == size
        assert len(kw["data"]) == end - start + 1 == int(kw["headers"]["Content-Length"])
        assert len(kw["data"]) <= UPLOAD_CHUNK_SIZE and kw["data"] == b"x" * len(kw["data"])
        next_offset = end + 1
        if next_offset == size:
            return response(status=201, headers={"Location": LOCATION})
        return response({"nextExpectedRanges": [f"{next_offset}-"]})

    graph_calls(answer)
    result = upload_attachment(GRAPH, DRAFT["id"], file_of_size(size))
    assert result["id"] == ("attachment/id+=" if large else "small")
    assert result["name"] == "report.pdf" and result["size"] == size
    if large:
        assert next_offset == size


@pytest.mark.parametrize(
    "upload_response",
    [
        response({"nextExpectedRanges": ["0-"]}),
        response({"nextExpectedRanges": ["invalid"]}),
        response({"nextExpectedRanges": []}),
        response({"nextExpectedRanges": {}}),
        response({"nextExpectedRanges": None}),
        response(),
        response({"error": SIGNED_UPLOAD}, 403),
        response(status=201, headers={"Location": LOCATION}),
    ],
)
def test_bad_upload_progress_fails_without_looping_or_leaking_url(upload_response, graph_calls):
    def answer(method, url, **kw):
        if url.endswith("/createReply"):
            return response(DRAFT, 201)
        if method == "post":
            assert url.endswith("/createUploadSession"), "Failed uploads must prevent sending"
            return response({"uploadUrl": SIGNED_UPLOAD}, 201)
        return upload_response

    calls = graph_calls(answer)
    out, messages = invoke(
        ReplyMessageTool,
        {
            "message_id": "source",
            "comment": "Hi",
            "send": True,
            "attachments": [file_of_size(DIRECT_UPLOAD_LIMIT)],
        },
    )
    assert not out["success"] and not out["sent"] and out["error"]
    assert out["draft_id"] == DRAFT["id"] and out["web_link"] == DRAFT["webLink"]
    assert "upload-secret" not in str(messages) and len(calls) == 3


def test_partial_attachment_failure_keeps_progress_and_reports_failure(graph_calls):
    def answer(method, url, **kw):
        if kw["json"]["size"] == 2:
            return response({"id": "first", "name": "report.pdf", "size": 2}, 201)
        return response({"error": {"message": "denied"}}, 403)

    calls = graph_calls(answer)
    out, messages = invoke(
        AddAttachmentToDraftTool,
        {
            "draft_id": "draft",
            "file_to_attach": [file_of_size(2), file_of_size(3), file_of_size(4)],
        },
    )
    assert out["attachments"] == [{"id": "first", "name": "report.pdf", "size": 2}]
    assert out["count"] == 1 and not out["success"] and "403" in out["error"]
    assert len(calls) == 2


@pytest.mark.parametrize(
    "filename,name,expected",
    [
        ("report.pdf", " ", "report.pdf"),
        ("dir/", "", "attachment.pdf"),
        ("report.pdf", " folder/renamed.pdf ", "renamed.pdf"),
    ],
)
def test_attachment_names_are_nonempty_file_names(
    filename, name, expected, graph_calls, monkeypatch
):
    file = file_of_size(3)
    file.filename = filename
    monkeypatch.setattr(
        httpx,
        "get",
        lambda url, **kw: httpx.Response(200, content=b"xxx", request=httpx.Request("GET", url)),
    )

    def answer(method, url, **kw):
        assert kw["json"]["name"] == expected
        return response({"id": "attachment", "name": expected, "size": 3}, 201)

    graph_calls(answer)
    out, _ = invoke(
        AddAttachmentToDraftTool,
        {
            "draft_id": "draft",
            "file_to_attach": [file.model_dump(mode="json")],
            "attachment_name": name,
        },
    )
    assert out["success"] and out["attachments"][0]["name"] == expected


def test_add_large_sdk_files_in_china_does_not_retain_completed_downloads(graph_calls, monkeypatch):
    files = [
        File(
            url=f"https://files.example/{index}",
            type="document",
            filename=f"report-{index}.pdf",
            size=DIRECT_UPLOAD_LIMIT,
        )
        for index in range(3)
    ]

    def download(url, **kwargs):
        assert all(file._blob is None for file in files)
        return httpx.Response(
            200, content=b"x" * DIRECT_UPLOAD_LIMIT, request=httpx.Request("GET", url)
        )

    def answer(method, url, **kw):
        if method == "post":
            assert url == (
                "https://microsoftgraph.chinacloudapi.cn/v1.0/me/messages/draft/"
                "attachments/createUploadSession"
            )
            assert kw["json"]["AttachmentItem"]["name"] == "renamed.pdf"
            return response({"uploadUrl": SIGNED_UPLOAD}, 201)
        assert method == "put" and "Authorization" not in kw["headers"]
        if kw["headers"]["Content-Range"].startswith("bytes 0-"):
            return response({"nextExpectedRanges": [str(UPLOAD_CHUNK_SIZE)]})
        return response(status=201, headers={"Location": LOCATION})

    monkeypatch.setattr(httpx, "get", download)
    calls = graph_calls(answer)
    out, _ = invoke(
        AddAttachmentToDraftTool,
        {"draft_id": "draft", "file_to_attach": files, "attachment_name": "renamed.pdf"},
        {"access_token": "user-token", "graph_base_url": "https://microsoftgraph.chinacloudapi.cn"},
    )
    assert out["success"] and out["count"] == 3 and len(calls) == 9
    assert all(file._blob is None for file in files)


def test_actual_file_size_is_checked_even_when_metadata_is_wrong(graph_calls):
    file = file_of_size(MAX_ATTACHMENT_SIZE + 1)
    file.size = 1
    with pytest.raises(MailError, match="25 MB"):
        upload_attachment(GRAPH, "draft", file)


@pytest.mark.parametrize(
    "upload_url",
    [
        "http://outlook.office.com/upload",
        "https://user:upload-secret@outlook.office.com/upload",
        "https://upload-secret＠outlook.office.com/upload",
    ],
)
def test_upload_url_validation_hides_credentials(upload_url, graph_calls):
    calls = graph_calls(lambda *a, **kw: response({"uploadUrl": upload_url}, 201))
    with pytest.raises(MailError) as error:
        upload_attachment(GRAPH, "draft", file_of_size(DIRECT_UPLOAD_LIMIT))
    assert "upload-secret" not in str(error.value) and len(calls) == 1


def test_file_read_failure_keeps_draft_and_does_not_expose_download_url(graph_calls, monkeypatch):
    file = File(
        url="https://files.example.com/file?token=file-secret",
        type="document",
        filename="report.pdf",
        size=3,
    )
    monkeypatch.setattr(
        httpx, "get", lambda url, **kw: httpx.Response(404, request=httpx.Request("GET", url))
    )

    calls = graph_calls(lambda *a, **kw: response(DRAFT, 201))
    out, messages = invoke(
        ReplyMessageTool,
        {
            "message_id": "source",
            "comment": "Hi",
            "send": True,
            "attachments": [file.model_dump(mode="json")],
        },
    )
    assert not out["success"] and not out["sent"] and out["draft_id"] == DRAFT["id"]
    assert "Could not read" in out["error"] and "file-secret" not in str(messages)
    assert len(calls) == 1


def test_partial_patch_response_keeps_original_draft_id_and_updated_recipients(graph_calls):
    def answer(method, url, **kw):
        if method == "post":
            return response({**DRAFT, "ccRecipients": None}, 201)
        assert method == "patch"
        return response({"id": "updated-id"})

    graph_calls(answer)
    out, _ = invoke(
        ReplyAllMessageTool,
        {"message_id": "source", "comment": "Hi", "additional_cc": "extra@contoso.com"},
    )
    assert out["success"] and out["cc"] == ["extra@contoso.com"]
    assert out["draft_id"] == DRAFT["id"]


def test_new_tools_are_registered_with_expected_parameters_and_defaults():
    root = Path(__file__).resolve().parents[1]
    provider = yaml.safe_load((root / "provider/outlook.yaml").read_text())
    for name in ("reply_message", "reply_all_message", "forward_message"):
        assert f"tools/{name}.yaml" in provider["tools"]
        spec = yaml.safe_load((root / f"tools/{name}.yaml").read_text())
        params = {p["name"]: p for p in spec["parameters"]}
        assert params["send"]["type"] == "boolean" and params["send"]["default"] is False
        assert params["body_type"]["default"] == "text"
        assert params["mailbox"]["form"] == "form"
        assert params["message_id"]["required"] and params["comment"]["required"]
        if name == "forward_message":
            assert params["to_recipients"]["required"]
