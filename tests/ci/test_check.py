import hashlib
import os
from pathlib import Path
from unittest.mock import patch

import check
import pytest


def test_cli_download_and_cache_are_verified(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    binary = b"pinned cli fixture"
    monkeypatch.setattr(check, "CLI_SHA", hashlib.sha256(binary).hexdigest())
    with patch.object(check.requests, "get") as download:
        response = download.return_value.__enter__.return_value
        response.iter_content.return_value = [b"wrong cli"]
        with pytest.raises(ValueError, match="SHA-256"):
            check.cli()
        response.iter_content.return_value = [binary]
        path = Path(check.cli())
        assert os.access(path, os.X_OK)
        assert path.read_bytes() == binary
        path.write_bytes(b"changed after caching")
        with pytest.raises(ValueError, match="SHA-256"):
            check.cli()


def test_only_live_test_process_receives_test_key(tmp_path, monkeypatch):
    for name in (
        "GITHUB_OUTPUT",
        "GH_TOKEN",
        "MARKET_TOKEN",
        "GEMINI_API_KEY",
        "PYTHONPATH",
        "VIRTUAL_ENV",
    ):
        monkeypatch.setenv(name, "not-for-plugins")
    seen = []

    def command(args, *, env, **kwargs):
        assert "not-for-plugins" not in env.values()
        seen.append((args, env.get("GEMINI_API_KEY")))
        if args[1:3] == ("-m", "pytest"):
            (tmp_path / "result.xml").write_text("<testsuite><testcase/></testsuite>")

    monkeypatch.setattr(check.subprocess, "run", command)
    monkeypatch.setattr(check, "cli", lambda: "dify")
    check.test(
        Path("models/gemini"),
        tmp_path / "test.difypkg",
        tmp_path,
        live=["case"],
        key="live-test",
    )
    assert [args[1:3] for args, key in seen if key] == [("-m", "pytest")]
    assert seen[-1][1] == "live-test"
