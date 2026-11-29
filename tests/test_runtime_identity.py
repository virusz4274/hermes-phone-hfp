"""Read frozen package identity using mocked archives; never build an artifact."""
import hashlib
import json

import pytest

from setup import runtime


def identity():
    return {"format": 1, "version": "0.1.2.dev1730000000+g" + "b" * 40,
            "commit": "b" * 40, "dirty": False, "source": "git", "content_digest": "c" * 64}


@pytest.fixture
def archive(monkeypatch):
    data = {
        "hfp_mcp/_build_identity.json": json.dumps(identity()).encode(),
        "hfp_mcp-fixture.dist-info/METADATA": (
            "Name: hfp-mcp\nVersion: " + identity()["version"] + "\n").encode(),
    }
    class Archive:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def namelist(self):
            return list(data)
        def read(self, name):
            return data[name]
    monkeypatch.setattr(runtime.zipfile, "ZipFile", lambda unused: Archive())
    return data


def test_wheel_identity_comes_from_frozen_bytes_without_git(archive, monkeypatch):
    monkeypatch.setattr(runtime.subprocess, "run", lambda *a, **k: pytest.fail("identity executed a process"))
    assert runtime.wheel_identity(object()) == identity()


@pytest.mark.parametrize("change", ["missing", "json", "format", "version", "commit", "dirty", "digest", "headers"])
def test_invalid_or_mismatched_identity_cannot_be_recorded(archive, change):
    name = "hfp_mcp/_build_identity.json"
    saved = identity()
    if change == "missing":
        del archive[name]
    elif change == "json":
        archive[name] = b"invalid json"
    elif change == "headers":
        archive["hfp_mcp-fixture.dist-info/METADATA"] += b"Version: 9.9.9\n"
    else:
        saved[{"format": "format", "version": "version", "commit": "commit",
               "dirty": "dirty", "digest": "content_digest"}[change]] = {
            "format": 2, "version": "0.0.0", "commit": "not a revision",
            "dirty": "false", "digest": "unverified",
        }[change]
        archive[name] = json.dumps(saved).encode()
    with pytest.raises(ValueError, match="identity"):
        runtime.wheel_identity(object())


def test_install_record_retains_frozen_identity_when_checkout_moves(monkeypatch):
    saved = identity()
    monkeypatch.setattr(runtime, "wheel_identity", lambda unused: saved)
    monkeypatch.setattr(runtime.subprocess, "run", lambda *a, **k: pytest.fail("record inspected live Git"))
    class Wheel:
        def read_bytes(self):
            return b"fixture bytes; no wheel file exists"
    record = runtime.environment_record({"base_python": "/usr/bin/python3", "python_version": "3.13.5"},
                                        ["daemon"], None, None, Wheel())
    assert record["git_commit"] == saved["commit"]
    assert record["git_dirty"] is False
    assert record["build_identity"] == saved
    assert record["package_version"] == saved["version"]
    assert record["wheel_sha256"] == hashlib.sha256(Wheel().read_bytes()).hexdigest()


def test_server_identity_is_additive_and_protocol_version_is_preserved(monkeypatch):
    from hfp_mcp import server
    saved = identity()
    monkeypatch.setattr(server, "installed_identity", lambda: saved)
    monkeypatch.setattr(server, "package_version", lambda: saved["version"])
    result = server.get_capabilities()
    assert result["build"] == saved
    assert result["version"] == saved["version"]
    assert result["schema_version"] == "hfp.v1"
