"""The plugin loads the way the runtime loads it, and every text has four languages."""

import subprocess
import sys
from pathlib import Path

import yaml

PLUGIN = Path(__file__).resolve().parents[1]
LANGS = {"en_US", "zh_Hans", "ja_JP", "ko_KR"}


def test_plugin_classes_load():
    script = """
import yaml
from dify_plugin import Tool, ToolProvider
from dify_plugin.core.utils.class_loader import load_single_subclass_from_source
def load(source, parent):
    return load_single_subclass_from_source(module_name=source[:-3].replace("/", "."), script_path=source, parent_type=parent)
manifest = yaml.safe_load(open("manifest.yaml", encoding="utf-8"))
for provider_file in manifest["plugins"]["tools"]:
    provider = yaml.safe_load(open(provider_file, encoding="utf-8"))
    load(provider["extra"]["python"]["source"], ToolProvider)
    for tool_file in provider["tools"]:
        load(yaml.safe_load(open(tool_file, encoding="utf-8"))["extra"]["python"]["source"], Tool)
print("ok")
"""
    result = subprocess.run([sys.executable, "-c", script], cwd=PLUGIN, capture_output=True, text=True)
    assert result.returncode == 0 and result.stdout.strip().endswith("ok"), result.stderr[-2000:]


def test_every_text_has_four_languages():
    def walk(node, where):
        if isinstance(node, dict):
            if isinstance(node.get("en_US"), str):
                assert set(node) == LANGS and all(node[k] for k in LANGS), f"{where}: {sorted(node)}"
            for v in node.values():
                walk(v, where)
        elif isinstance(node, list):
            for v in node:
                walk(v, where)

    for f in [PLUGIN / "manifest.yaml", *PLUGIN.glob("provider/*.yaml"), *PLUGIN.glob("tools/*.yaml")]:
        data = yaml.safe_load(f.read_text(encoding="utf-8"))
        walk(data, f.name)
