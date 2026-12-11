"""Who acts for each approval operation, in each credential mode."""

import sys
from pathlib import Path

import httpx
import pytest

PLUGIN = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PLUGIN))

from tests.test_open_platform_client import FakeOpenPlatform  # noqa: E402
from tools import approval_api, feishu_api_utils  # noqa: E402


@pytest.fixture
def fake(monkeypatch):
    feishu_api_utils._token_cache.clear()
    platform = FakeOpenPlatform(feishu_api_utils.API_HOST)
    monkeypatch.setattr(httpx, "request", platform.request)
    platform.on("GET", "/open-apis/authen/v1/user_info", {"open_id": "ou_me"})
    platform.on("GET", "/open-apis/approval/v4/instances/I1", {"approval_code": "AC", "form": "[]"})
    return platform


def user_client():  # what "Each user signs in" yields: app credentials + the user's token
    return approval_api.ApprovalClient("cli_app", "secret", user_access_token="u-token")


def app_client():
    return approval_api.ApprovalClient("cli_app", "secret")


def oauth_client():
    return approval_api.ApprovalClient.from_credentials({"access_token": "u-token"})


def test_signed_in_user_approves_as_themselves(fake):
    fake.on("POST", "/open-apis/approval/v4/tasks/pass", {})
    user_client().approve("I1", "T1", "ok", user="ou_someone_else")
    call = fake.api_calls()[-1]
    assert call["headers"]["Authorization"] == "Bearer u-token"
    assert call["json"] == {"instance_code": "I1", "task_id": "T1", "comment": "ok"}


def test_create_uses_app_token_with_the_signed_in_applicant(fake):
    fake.on("POST", "/open-apis/approval/v4/instances", {"instance_code": "I2"})
    assert user_client().create_instance("AC", '[{"id": "w1", "type": "input", "value": "x"}]', applicant="ou_other") == {"instance_code": "I2"}
    call = fake.api_calls()[-1]
    assert call["headers"]["Authorization"] == "Bearer t-1"
    assert call["json"]["open_id"] == "ou_me"  # never the model-chosen ou_other


def test_app_identity_needs_the_person(fake):
    fake.on("POST", "/open-apis/approval/v4/tasks/reject", {})
    with pytest.raises(ValueError, match="open_id"):
        app_client().reject("I1", "T1")
    app_client().reject("I1", "T1", "no", user="ou_boss")
    call = fake.api_calls()[-1]
    assert call["json"] == {"approval_code": "AC", "instance_code": "I1", "task_id": "T1", "user_id": "ou_boss", "comment": "no"}
    assert call["headers"]["Authorization"] == "Bearer t-1"


def test_oauth_cannot_create(fake):
    with pytest.raises(ValueError, match="OAuth"):
        oauth_client().create_instance("AC", "[]")
    fake.on("POST", "/open-apis/approval/v4/tasks/forward", {})
    with pytest.raises(ValueError):
        oauth_client().transfer("I1", "T1", "not-an-open-id")
    oauth_client().transfer("I1", "T1", "ou_next")
    assert fake.api_calls()[-1]["json"]["transfer_user_id"] == "ou_next"


def test_list_tasks_and_withdraw(fake):
    fake.on("GET", "/open-apis/approval/v4/tasks/query", {"tasks": []})
    fake.on("POST", "/open-apis/approval/v4/instances/recall", {})
    user_client().list_tasks("todo")
    assert fake.api_calls()[-1]["params"]["user_id"] == "ou_me" and fake.api_calls()[-1]["params"]["topic"] == "1"
    user_client().cancel_instance("I1")
    assert fake.api_calls()[-1]["path"].endswith("/instances/recall")
    with pytest.raises(ValueError, match="status"):
        user_client().list_tasks("nope")
