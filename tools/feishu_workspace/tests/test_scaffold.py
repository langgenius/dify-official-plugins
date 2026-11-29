"""The plugin follows the `dify plugin init` scaffold, has four languages and loads the way the runtime loads it."""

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
from dify_plugin import Endpoint
for group_file in manifest["plugins"].get("endpoints", []):
    for endpoint_file in yaml.safe_load(open(group_file, encoding="utf-8"))["endpoints"]:
        load(yaml.safe_load(open(endpoint_file, encoding="utf-8"))["extra"]["python"]["source"], Endpoint)
print("ok")
"""
    result = subprocess.run([sys.executable, "-c", script], cwd=PLUGIN, capture_output=True, text=True)
    assert result.returncode == 0 and result.stdout.strip().endswith("ok"), result.stderr[-2000:]


def test_layout_follows_the_scaffold():
    for rel in ("main.py", "manifest.yaml", "PRIVACY.md", "README.md", "GUIDE.md", ".difyignore", ".gitignore", ".env.example",
                "pyproject.toml", "requirements.txt", ".github/workflows/plugin-publish.yml", "_assets/icon.svg", "_assets/icon-dark.svg"):
        assert (PLUGIN / rel).exists(), rel
    manifest = yaml.safe_load((PLUGIN / "manifest.yaml").read_text(encoding="utf-8"))
    assert list(manifest)[:4] == ["version", "type", "author", "name"]
    # the packager parses created_at as RFC 3339 ("2024-09-20T08:03:44Z"); a space instead of "T" fails packaging
    import re as _re

    assert _re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)", str(manifest["created_at"])), manifest["created_at"]
    assert manifest["privacy"] == "PRIVACY.md" and manifest["resource"]["memory"] == 268435456
    assert "dify-plugin>=0.11.1,<0.12.0" in (PLUGIN / "pyproject.toml").read_text(encoding="utf-8")
    assert "!!!" not in (PLUGIN / "PRIVACY.md").read_text(encoding="utf-8")
    assert not any("一" <= ch <= "鿿" for ch in (PLUGIN / "README.md").read_text(encoding="utf-8"))


def test_every_label_has_four_languages_and_no_unset_required_setting():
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
        for p in data.get("parameters") or []:
            # A secret (the webhook key) is meant to be set by whoever configures the tool; anything else must
            # have a default or be left to the model, or every Agent that adds the tool fails until it is set.
            if p.get("type") != "secret-input":
                assert not (p.get("form") == "form" and p.get("required") and "default" not in p), f"{f.name}: {p['name']}"
