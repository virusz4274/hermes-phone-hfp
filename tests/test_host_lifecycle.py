"""Fixed host configuration ownership, using only a disposable injected root."""
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from setup import host_lifecycle as host


SOURCE = Path(__file__).resolve().parents[1]


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    path.chmod(0o644)
    return path


def snapshot(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.fixture
def machine(tmp_path, monkeypatch):
    root, repo, user = tmp_path / "root", tmp_path / "repo", tmp_path / "user"
    user.mkdir()
    write(repo / "pyproject.toml", '[project]\nname = "hfp-mcp"\n')
    write(repo / "setup/bluetooth-policy.conf", (SOURCE / "setup/bluetooth-policy.conf").read_bytes())
    monkeypatch.setattr(host.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_name="hfp-test-user", pw_dir=str(user)))
    write(root / "etc/bluetooth/main.conf", b"[General]\nName=keep-radio\n[Policy]\nAutoEnable=false\nReconnectAttempts=7\n")
    write(root / "etc/wireplumber/wireplumber.conf.d/unrelated.conf", "keep unrelated audio\n")
    def apply(action, **kwargs):
        return host.apply_host(repo, os.getuid(), action, root=root, version=kwargs.pop("version", "0.5"),
                               reload_bus=kwargs.pop("reload_bus", False), **kwargs)
    return SimpleNamespace(root=root, repo=repo, user=user, apply=apply,
                           bluez=root / "etc/bluetooth/main.conf", manifest=root / host.MANIFEST)


@pytest.mark.parametrize(("version", "selected", "other"), [
    ("0.5", "wireplumber05", "wireplumber04"), ("0.4", "wireplumber04", "wireplumber05"),
])
def test_install_release_enable_remove_are_reversible_for_owned_targets(machine, version, selected, other):
    initial_bluez = machine.bluez.read_bytes()
    unrelated = machine.root / "etc/wireplumber/wireplumber.conf.d/unrelated.conf"
    result = machine.apply("install", version=version)
    assert result["state"] == "owned"
    assert (machine.root / host.FILES[selected]).exists()
    assert not (machine.root / host.FILES[other]).exists()
    assert b"AutoEnable=true" in machine.bluez.read_bytes()
    assert host.inspect_host(os.getuid(), root=machine.root)["state"] == "owned"
    machine.apply("release", version=version)
    assert not (machine.root / host.FILES[selected]).exists()
    assert (machine.root / host.FILES["dbus"]).exists()
    assert b"AutoEnable=true" in machine.bluez.read_bytes()
    assert host.inspect_host(os.getuid(), root=machine.root)["state"] == "released"
    machine.apply("enable", version=version)
    assert (machine.root / host.FILES[selected]).exists()
    machine.apply("remove", version=version)
    assert not any((machine.root / name).exists() for name in host.FILES.values())
    assert machine.bluez.read_bytes() == initial_bluez
    assert unrelated.read_text() == "keep unrelated audio\n"
    before = snapshot(machine.root)
    machine.apply("remove", version=version)
    assert snapshot(machine.root) == before


def test_shared_bluez_changes_are_preserved_and_only_owned_key_is_restored(machine):
    machine.apply("install")
    machine.bluez.write_bytes(machine.bluez.read_bytes().replace(b"Name=keep-radio", b"Name=changed-by-user") + b"\n[LE]\nMinConnectionInterval=6\n")
    machine.apply("remove")
    result = machine.bluez.read_bytes()
    assert b"AutoEnable=false" in result and b"Name=changed-by-user" in result
    assert b"ReconnectAttempts=7" in result and b"MinConnectionInterval=6" in result


def test_changed_shared_autoenable_is_retained_with_warning(machine):
    machine.apply("install")
    machine.bluez.write_bytes(machine.bluez.read_bytes().replace(b"AutoEnable=true", b"AutoEnable=False"))
    result = machine.apply("remove")
    assert b"AutoEnable=False" in machine.bluez.read_bytes()
    assert any("retained" in warning for warning in result["warnings"])


def test_exact_legacy_templates_can_be_adopted_but_shared_bluez_origin_is_not_guessed(machine):
    write(machine.root / host.FILES["wireplumber05"], host.WP05)
    machine.bluez.write_bytes(machine.bluez.read_bytes().replace(b"AutoEnable=false", b"AutoEnable=true"))
    original = machine.bluez.read_bytes()
    result = machine.apply("remove")
    assert not (machine.root / host.FILES["wireplumber05"]).exists()
    assert machine.bluez.read_bytes() == original
    assert any("provenance is unknown" in warning for warning in result["warnings"])


def test_unknown_existing_host_file_is_never_overwritten(machine):
    path = write(machine.root / host.FILES["wireplumber05"], "custom audio, not our template\n")
    before = snapshot(machine.root)
    with pytest.raises(ValueError, match="ownership"):
        machine.apply("install")
    assert path.read_text() == "custom audio, not our template\n"
    assert machine.bluez.read_bytes() == before["etc/bluetooth/main.conf"]
    assert not (machine.root / host.FILES["dbus"]).exists()


def test_edited_owned_override_is_unknown_and_refused_without_clobbering(machine):
    machine.apply("install")
    path = machine.root / host.FILES["wireplumber05"]
    path.write_bytes(path.read_bytes() + b"# user edit\n")
    before = snapshot(machine.root)
    assert host.inspect_host(os.getuid(), root=machine.root)["state"] == "unknown"
    with pytest.raises(ValueError, match="edited"):
        machine.apply("release")
    assert snapshot(machine.root) == before


def test_edited_dbus_policy_is_unknown_and_refused_before_audio_changes(machine):
    machine.apply("install")
    path = machine.root / host.FILES["dbus"]
    path.write_bytes(path.read_bytes() + b"<!-- user edit -->\n")
    before = snapshot(machine.root)
    observed = host.inspect_host(os.getuid(), root=machine.root)
    assert observed["state"] == "unknown" and observed["artifacts"]["dbus"]["present"]
    with pytest.raises(ValueError, match="edited"):
        machine.apply("remove")
    assert snapshot(machine.root) == before


def test_symlink_target_and_external_file_are_untouched(machine, tmp_path):
    outside = write(tmp_path / "outside.conf", "never touch this\n")
    target = machine.root / host.FILES["wireplumber05"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        machine.apply("release")
    assert outside.read_text() == "never touch this\n" and target.is_symlink()


def test_ambiguous_bluez_is_rejected_before_applying_host_overrides(machine):
    machine.bluez.write_bytes(b"[Policy]\nAutoEnable=false\nAutoEnable=true\n")
    before = machine.bluez.read_bytes()
    with pytest.raises(ValueError, match="Ambiguous"):
        machine.apply("install")
    assert machine.bluez.read_bytes() == before
    assert not any((machine.root / relative).exists() for relative in host.FILES.values())


def test_failed_dbus_reload_is_journalled_and_retry_does_not_overwrite_later_bluez_edits(machine, monkeypatch):
    calls = []
    def reload(command, **kwargs):
        assert command == ["systemctl", "reload", "dbus.service"]
        calls.append(command)
        return subprocess.CompletedProcess(command, 1 if len(calls) == 1 else 0)
    monkeypatch.setattr(host.subprocess, "run", reload)
    with pytest.raises(ValueError, match="reload failed"):
        machine.apply("install", reload_bus=True)
    record = json.loads(machine.manifest.read_text())
    assert record["pending"] == "install" and record["reload_pending"] is True
    machine.bluez.write_bytes(machine.bluez.read_bytes() + b"# later unrelated change\n")
    machine.apply("install", reload_bus=True)
    assert b"# later unrelated change" in machine.bluez.read_bytes()
    assert json.loads(machine.manifest.read_text())["pending"] is None
    assert json.loads(machine.manifest.read_text())["reload_pending"] is False
    assert len(calls) == 2


def test_interrupted_fixed_file_publication_is_recoverable(machine, monkeypatch):
    actual = host.atomic
    failed = False
    def interrupt(path, data, mode=0o644):
        nonlocal failed
        if Path(path) == machine.root / host.FILES["dbus"] and not failed:
            failed = True
            raise OSError("injected disk failure")
        return actual(path, data, mode)
    monkeypatch.setattr(host, "atomic", interrupt)
    with pytest.raises(OSError):
        machine.apply("install")
    assert json.loads(machine.manifest.read_text())["pending"] == "install"
    machine.apply("install")
    assert all((machine.root / host.FILES[name]).exists() for name in ("wireplumber05", "dbus"))
    assert json.loads(machine.manifest.read_text())["pending"] is None


def test_host_record_is_bound_to_one_service_user(machine):
    machine.apply("install")
    record = json.loads(machine.manifest.read_text())
    record["owner_uid"] = os.getuid() + 1
    machine.manifest.write_text(json.dumps(record))
    before = snapshot(machine.root)
    with pytest.raises(ValueError, match="Another service user"):
        machine.apply("remove")
    assert snapshot(machine.root) == before


def test_inspection_does_not_create_state_for_an_uninstalled_host(tmp_path):
    root = tmp_path / "empty-root"
    root.mkdir()
    assert host.inspect_host(os.getuid(), root=root)["state"] == "released"
    assert not list(root.iterdir())


def test_public_metadata_under_private_installer_umask_does_not_expose_old_backups(machine):
    private = machine.root / "var/lib/hfp-mcp"
    private.mkdir(parents=True, mode=0o700)
    secret = write(private / "old-system-backup", "private backup content\n")
    secret.chmod(0o600)
    original_mask = os.umask(0o077)
    try:
        machine.apply("install")
    finally:
        os.umask(original_mask)
    assert machine.manifest.parent.stat().st_mode & 0o777 == 0o755
    assert machine.manifest.stat().st_mode & 0o777 == 0o644
    assert private.stat().st_mode & 0o777 == 0o700
    assert secret.stat().st_mode & 0o777 == 0o600
    assert secret.read_text() == "private backup content\n"
    assert host.inspect_host(os.getuid(), root=machine.root)["state"] == "owned"
