"""Load every class the way the plugin runtime does (one subclass per source file), so a loader error shows up here."""

from pathlib import Path

import pytest
import yaml

from dify_plugin import Endpoint, Tool, ToolProvider
from dify_plugin.core.utils.class_loader import load_single_subclass_from_source

ROOT = Path(__file__).resolve().parents[1]


def _load(source: str, parent):
    return load_single_subclass_from_source(
        module_name=source.removesuffix(".py").replace("/", "."),
        script_path=str(ROOT / source),
        parent_type=parent,
    )


def _provider():
    manifest = yaml.safe_load((ROOT / "manifest.yaml").read_text())
    return yaml.safe_load((ROOT / manifest["plugins"]["tools"][0]).read_text())


def test_provider_class_loads():
    _load(_provider()["extra"]["python"]["source"], ToolProvider)


@pytest.mark.parametrize("tool_yaml", _provider()["tools"])
def test_tool_class_loads(tool_yaml):
    source = yaml.safe_load((ROOT / tool_yaml).read_text())["extra"]["python"]["source"]
    assert issubclass(_load(source, Tool), Tool)


def test_endpoint_classes_load():
    manifest = yaml.safe_load((ROOT / "manifest.yaml").read_text())
    for group in manifest["plugins"]["endpoints"]:
        for endpoint_yaml in yaml.safe_load((ROOT / group).read_text())["endpoints"]:
            source = yaml.safe_load((ROOT / endpoint_yaml).read_text())["extra"]["python"]["source"]
            _load(source, Endpoint)
