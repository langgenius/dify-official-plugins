"""Run the Dify entry point against a recording Feishu transport."""

from pathlib import Path

import httpx
import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TASKLIST = "11111111-1111-4111-8111-111111111111"
SECTION = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def invoke(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    from tools.create_task import CreateTaskTool

    requests = []

    def record(method, url, **kwargs):
        assert method == "POST"
        assert url == "https://open.feishu.cn/open-apis/task/v2/tasks"
        requests.append(kwargs["json"])
        return httpx.Response(200, json={"code": 0, "data": {"task": {"guid": "t1"}}})

    monkeypatch.setattr(httpx, "request", record)
    tool = CreateTaskTool.from_credentials({"access_token": "local-fixture"})

    def run(**params):
        result, = tool.invoke({"summary": "整理周报", "description": "周五前", **params})
        assert result.message.json_object == {"task": {"guid": "t1"}}

    return run, requests


@pytest.mark.parametrize(
    "params, expected",
    [
        ({}, {}),
        ({"tasklist_guid": " ", "section_guid": ""}, {}),
        ({"tasklist_guid": TASKLIST}, {"tasklists": [{"tasklist_guid": TASKLIST}]}),
        (
            {"tasklist_guid": f" {TASKLIST} ", "section_guid": f" {SECTION} "},
            {"tasklists": [{"tasklist_guid": TASKLIST, "section_guid": SECTION}]},
        ),
    ],
)
def test_tasklist_placement(invoke, params, expected):
    run, requests = invoke
    run(**params)
    assert requests == [{"summary": "整理周报", "description": "周五前", **expected}]


@pytest.mark.parametrize("tasklist", [None, "", "  "])
def test_section_requires_a_tasklist_before_sending(invoke, tasklist):
    run, requests = invoke
    with pytest.raises(ValueError, match="tasklist_guid"):
        run(tasklist_guid=tasklist, section_guid=SECTION)
    assert requests == []


def test_tasklist_options_are_exposed_to_the_agent():
    data = yaml.safe_load((ROOT / "tools/create_task.yaml").read_text(encoding="utf-8"))
    params = {item["name"]: item for item in data["parameters"]}
    for key in ("tasklist_guid", "section_guid"):
        field = params[key]
        assert field["form"] == "llm" and field["type"] == "string"
        assert field["required"] is False
        assert field["label"].keys() == field["human_description"].keys() == params["summary"]["label"].keys()
    assert "tasklist_guid" in params["section_guid"]["llm_description"]
