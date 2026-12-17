import os
from contextlib import chdir
from pathlib import Path

import pytest
from dify_plugin import DifyPluginEnv
from dify_plugin.core.plugin_registration import PluginRegistration


def pytest_addoption(parser):
    parser.addoption("--live", choices=("anonymous", "authenticated", "all"))


def pytest_configure(config):
    if (
        config.getoption("--live") in {"authenticated", "all"}
        and not os.getenv("ANYSEARCH_API_KEY", "").strip()
    ):
        raise pytest.UsageError("Set ANYSEARCH_API_KEY for authenticated tests.")


@pytest.fixture(scope="session")
def plugin():
    with chdir(Path(__file__).resolve().parents[1]):
        return PluginRegistration(DifyPluginEnv())


@pytest.fixture
def provider(plugin):
    return plugin.get_tool_provider_cls("anysearch")()


@pytest.fixture
def invoke(plugin):
    def run(name, parameters, credentials=None):
        config, tool = plugin.tools_mapping["anysearch"][2][name]
        instance = tool.from_credentials(credentials or {})
        first, *variables, last = instance.invoke(parameters)
        data = first.message.json_object
        assert set(data) == set(config.output_schema["properties"])
        assert {
            item.message.variable_name: item.message.variable_value for item in variables
        } == data
        return data, last.message.text

    return run
