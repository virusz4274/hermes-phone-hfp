"""Compatibility-tested native repairs preserve user edits and record their own custody."""
from contextlib import contextmanager
import difflib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from setup import hermes_patch as patch


def git(root, *arguments):
    return subprocess.check_output(['git', '-C', str(root), *arguments],
                                   env=patch._git_environment(), stderr=subprocess.PIPE).decode().strip()


@pytest.fixture
def installation(tmp_path, monkeypatch):
    root, repo, home = (tmp_path / name for name in ('hermes checkout', 'phone', 'profile'))
    root.mkdir(); repo.mkdir(); home.mkdir()
    original = {'gateway/session_api_turn.py': b'IDENTITY = None\n',
                'gateway/session_ingress.py': b'PREPARED = {}\n'}
    patched = {'gateway/session_api_turn.py':
               b"IDENTITY = 'canonical'\ndef current_api_request_id():\n    return IDENTITY\n",
               'gateway/session_ingress.py': b"PREPARED = {'admitted_request_id': 'canonical'}\n"}
    # Like the bundled repair, both hunks have real surrounding context and
    # can move when Hermes changes other parts of the same modules.
    for files in (original, patched):
        for name, body in files.items():
            files[name] = b"# module\n# one\n# two\n# three\n" + body + b"# end\n"
    for name, content in original.items():
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        target.chmod(0o640)
    (root / 'unrelated.txt').write_text('owner baseline\n')
    git(root, 'init', '--quiet')
    git(root, 'config', 'user.name', 'Patch tests')
    git(root, 'config', 'user.email', 'patch-tests@example.invalid')
    git(root, 'add', '.')
    git(root, 'commit', '--quiet', '-m', 'Native baseline')
    payload = b''.join(
        f'diff --git a/{name} b/{name}\n'.encode() + b''.join(difflib.diff_bytes(
            difflib.unified_diff, original[name].splitlines(True), patched[name].splitlines(True),
            fromfile=f'a/{name}'.encode(), tofile=f'b/{name}'.encode())) for name in original)
    bundle = repo / 'setup/hermes-api-run-identity.patch'
    bundle.parent.mkdir()
    bundle.write_bytes(payload)
    monkeypatch.setattr(patch.management, 'state_path', lambda: tmp_path / 'management/state.json')
    monkeypatch.setattr(patch, 'REPO', repo)
    monkeypatch.setattr(patch, 'PATCH_SHA256', patch.digest(payload))
    selected_checkout = patch.selected_checkout
    images = patch._images
    monkeypatch.setattr(patch, 'selected_checkout', lambda selected_home, launcher: root)
    events = []
    @contextmanager
    def custody(selected_root):
        assert selected_root == root
        events.append('custody')
        yield ()
    monkeypatch.setattr(patch, 'checkout_custody', custody)
    monkeypatch.setattr(patch, '_ensure_idle', lambda value, descriptors: events.append('idle'))
    def verify(selected_repo, value, descriptors, *, candidate=None):
        events.append('trial' if candidate else 'verify')
    monkeypatch.setattr(patch, '_verify', verify)
    return SimpleNamespace(root=root, repo=repo, home=home, original=original, patched=patched,
                           events=events, selected_checkout=selected_checkout, images=images,
                           bundle=bundle, launcher=str(tmp_path / 'hermes-launcher'))


def contents(site):
    return {name: (site.root / name).read_bytes() for name in site.original}


def file_identity(path):
    value = path.stat()
    # Reading native source is allowed to advance atime, including on relatime
    # mounts when a long suite crosses a timestamp boundary.
    return (value.st_dev, value.st_ino, value.st_mode, value.st_uid, value.st_gid,
            value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def apply(site, *, home=None):
    value = patch.plan(home or site.home, site.launcher, enable=True)
    return patch.apply_and_verify(site.repo, value)


def test_default_without_opt_in_does_not_inspect_or_write(installation, monkeypatch):
    site = installation
    monkeypatch.setattr(patch, 'selected_checkout', lambda *args: pytest.fail('selected Hermes'))
    assert patch.plan(site.home, site.launcher) is None
    assert patch.plan(None, site.launcher) is None
    assert not patch._directory().exists()
    assert contents(site) == site.original
    with pytest.raises(ValueError, match='requires a selected local'):
        patch.plan(None, site.launcher, enable=True)


def test_enabled_preflight_is_read_only(installation):
    site = installation
    before = {name: file_identity(site.root / name) for name in site.original}
    value = patch.plan(site.home, site.launcher, enable=True)
    assert value['action'] == 'apply'
    assert not patch._directory().exists() and not site.events
    assert contents(site) == site.original
    assert {name: file_identity(site.root / name) for name in site.original} == before


def test_shared_writable_ownership_directory_refuses_before_core_changes(installation):
    site = installation
    directory = patch._directory()
    directory.mkdir(parents=True)
    directory.chmod(0o777)
    with pytest.raises(ValueError, match='private and user-owned'):
        apply(site)
    assert contents(site) == site.original
    assert not list(directory.iterdir())


def test_selected_launcher_is_parsed_without_executing_its_code(installation, monkeypatch):
    site = installation
    real_run = subprocess.run
    code = f'import sys\nsys.path.insert(0, {str(site.root)!r})\nraise RuntimeError("must not run")'
    def run(command, **kwargs):
        if command[0] == site.launcher:
            assert kwargs['env']['HERMES_HOME'] == str(site.home)
            return subprocess.CompletedProcess(command, 0, json.dumps([sys.executable, '-I', '-c', code]), '')
        return real_run(command, **kwargs)
    monkeypatch.setattr(subprocess, 'run', run)
    assert site.selected_checkout(site.home, site.launcher) == site.root


@pytest.mark.parametrize('code', [
    'import sys; sys.path.insert(1, "missing")',
    'import sys; sys.path.insert(0, str("dynamic"))',
    'import sys; sys.path.insert(0, ROOT)',
])
def test_selected_launcher_rejects_unknown_runtime_declaration(installation, monkeypatch, code):
    site = installation
    monkeypatch.setattr(subprocess, 'run', lambda command, **kwargs:
                        subprocess.CompletedProcess(command, 0, json.dumps(['python', '-I', '-c', code]), ''))
    with pytest.raises(ValueError, match='supported launcher'):
        site.selected_checkout(site.home, site.launcher)


def test_apply_is_idempotent_and_remembers_each_opted_in_home(installation):
    site = installation
    result = apply(site)
    assert result['owned'] and contents(site) == site.patched
    first = {name: file_identity(site.root / name) for name in site.original}
    record = patch._read(patch._state_path(site.root))
    assert record['phase'] == 'verified' and record['homes'] == [str(site.home)]
    assert patch._state_path(site.root).stat().st_mode & 0o777 == 0o600
    assert patch.plan(site.home, site.launcher)['action'] == 'verify-owned'
    second = site.home.parent / 'other-profile'
    second.mkdir()
    assert patch.plan(second, site.launcher) is None
    apply(site, home=second)
    assert {name: file_identity(site.root / name) for name in site.original} == first
    assert patch._read(patch._state_path(site.root))['homes'] == sorted([str(site.home), str(second)])
    assert site.events == ['custody', 'idle', 'trial', 'verify', 'custody', 'idle', 'verify']
    patch.verify_current(result)


def test_unrelated_worktree_edits_and_stash_are_preserved(installation):
    site = installation
    unrelated = site.root / 'unrelated.txt'
    unrelated.write_text('stashed owner change\n')
    git(site.root, 'stash', 'push', '--quiet', '-m', 'owner stash')
    unrelated.write_text('unstashed owner change\n')
    before = (unrelated.read_bytes(), git(site.root, 'stash', 'list', '--format=%H %gs'))
    apply(site)
    assert (unrelated.read_bytes(), git(site.root, 'stash', 'list', '--format=%H %gs')) == before
    assert contents(site) == site.patched


def test_unrelated_commit_is_eligible_and_owned_repair_survives_another_commit(installation):
    site = installation
    unrelated = site.root / 'unrelated.txt'
    unrelated.write_text('new native revision\n')
    git(site.root, 'commit', '--quiet', '-am', 'Unrelated update')
    apply(site)
    unrelated.write_text('another update\n')
    git(site.root, 'add', 'unrelated.txt')
    git(site.root, 'commit', '--quiet', '-m', 'Unrelated update after patch')
    assert patch.plan(site.home, site.launcher)['action'] == 'verify-owned'
    assert apply(site)['owned']
    assert patch.remove(site.repo, site.home, site.launcher)
    assert contents(site) == site.original


def test_incompatible_source_refuses_before_mutation(installation):
    site = installation
    (site.root / patch.TARGETS[1]).write_text('NEW_INGRESS = None\n')
    git(site.root, 'commit', '--quiet', '-am', 'Incompatible native update')
    before = contents(site)
    with pytest.raises(ValueError, match='does not apply cleanly'):
        patch.plan(site.home, site.launcher, enable=True)
    assert contents(site) == before and not site.events
    assert not patch._directory().exists()


@pytest.mark.parametrize('staged', [False, True])
def test_overlapping_user_changes_are_never_overwritten(installation, staged):
    site = installation
    name = next(iter(site.original))
    target = site.root / name
    target.write_text('# owner edit\n')
    if staged:
        git(site.root, 'add', name)
    before = target.read_bytes()
    with pytest.raises(ValueError, match='overlap'):
        patch.plan(site.home, site.launcher, enable=True)
    assert target.read_bytes() == before and not patch._directory().exists()


def test_target_symlink_is_refused(installation):
    site = installation
    name = next(iter(site.original))
    target = site.root / name
    external = site.home / 'external.py'
    external.write_bytes(site.original[name])
    target.unlink()
    target.symlink_to(external)
    with pytest.raises(ValueError, match='symlink'):
        patch.plan(site.home, site.launcher, enable=True)
    assert external.read_bytes() == site.original[name] and target.is_symlink()


def test_preflight_drift_refuses_before_idle_or_mutation(installation):
    site = installation
    value = patch.plan(site.home, site.launcher, enable=True)
    (site.root / next(iter(site.original))).write_bytes(site.patched[next(iter(site.original))])
    # Even a valid partial image cannot be adopted without our applying journal.
    with pytest.raises(ValueError, match='overlap|changed since'):
        patch.apply_and_verify(site.repo, value)
    assert site.events == ['custody'] and not patch._directory().exists()


def test_interrupted_partial_apply_resumes_only_recorded_images(installation, monkeypatch):
    site = installation
    atomic = patch._atomic
    calls = 0
    def interrupted(path, content, mode=0o600):
        nonlocal calls
        if Path(path).parent == site.root / 'gateway':
            calls += 1
            if calls == 2:
                raise KeyboardInterrupt()
        return atomic(path, content, mode)
    monkeypatch.setattr(patch, '_atomic', interrupted)
    with pytest.raises(KeyboardInterrupt):
        apply(site)
    record = patch._read(patch._state_path(site.root))
    assert record['phase'] == 'applying' and record['owned']
    assert patch.plan(site.home, site.launcher)['action'] == 'resume'
    monkeypatch.setattr(patch, '_atomic', atomic)
    patch.apply_and_verify(site.repo, patch.plan(site.home, site.launcher))
    assert contents(site) == site.patched
    assert patch._read(patch._state_path(site.root))['phase'] == 'verified'


def test_verification_failure_restores_only_the_new_patch(installation, monkeypatch):
    site = installation
    def failure(*args, candidate=None):
        if candidate:
            return
        raise ValueError('native proof failed')
    monkeypatch.setattr(patch, '_verify', failure)
    with pytest.raises(ValueError, match='native proof failed'):
        apply(site)
    assert contents(site) == site.original
    assert all((site.root / name).stat().st_mode & 0o777 == 0o640 for name in site.original)
    record = patch._read(patch._state_path(site.root))
    assert record['phase'] == 'failed' and not record['owned'] and record['enabled']


def test_verification_failure_keeps_new_user_edit(installation, monkeypatch):
    site = installation
    name = next(iter(site.original))
    def failure(*args, candidate=None):
        if candidate:
            return
        (site.root / name).write_bytes(b'# owner changed during native proof\n')
        raise ValueError('native proof failed')
    monkeypatch.setattr(patch, '_verify', failure)
    with pytest.raises(ValueError, match='native proof failed'):
        apply(site)
    assert (site.root / name).read_bytes() == b'# owner changed during native proof\n'
    other = next(key for key in site.original if key != name)
    assert (site.root / other).read_bytes() == site.original[other]
    assert patch._read(patch._state_path(site.root))['owned']


def test_invalid_bundle_checksum_refuses_before_ownership_or_core_writes(installation, monkeypatch):
    site = installation
    monkeypatch.setattr(patch, '_images', site.images)
    site.bundle.write_bytes(site.bundle.read_bytes() + b'corrupt')
    with pytest.raises(ValueError, match='checksum'):
        apply(site)
    assert contents(site) == site.original and not patch._state_path(site.root).exists()


def test_patch_images_use_only_committed_inputs(installation):
    site = installation
    assert site.images(site.repo, site.root, git(site.root, 'rev-parse', 'HEAD')) == (site.original, site.patched)


def test_external_matching_patch_is_verified_without_claiming_ownership(installation):
    site = installation
    for name, content in site.patched.items():
        (site.root / name).write_bytes(content)
    before = {name: file_identity(site.root / name) for name in site.original}
    value = patch.plan(site.home, site.launcher, enable=True)
    assert value['action'] == 'verify-external' and not value['owned']
    result = patch.apply_and_verify(site.repo, value)
    assert not result['owned'] and 'originals' not in patch._read(patch._state_path(site.root))
    assert {name: file_identity(site.root / name) for name in site.original} == before


def test_committed_upstream_accessor_is_verified_without_patching(installation):
    site = installation
    for name, content in site.patched.items():
        (site.root / name).write_bytes(content)
    git(site.root, 'add', '.')
    git(site.root, 'commit', '--quiet', '-m', 'Upstream exact accessor')
    value = patch.plan(site.home, site.launcher, enable=True)
    assert value['action'] == 'verify-upstream' and not value['owned']
    patch.apply_and_verify(site.repo, value)
    assert not patch._read(patch._state_path(site.root))['owned']


def test_ambient_git_overrides_cannot_select_other_checkout(installation, monkeypatch):
    site = installation
    monkeypatch.setenv('GIT_DIR', str(site.home / 'not-a-git-repo'))
    monkeypatch.setenv('GIT_WORK_TREE', str(site.home))
    assert patch.plan(site.home, site.launcher, enable=True)['action'] == 'apply'


@pytest.mark.parametrize('unsafe', ['world-writable', 'hardlink'])
def test_unsafe_native_target_is_refused(installation, unsafe):
    site = installation
    name = next(iter(site.original))
    target = site.root / name
    if unsafe == 'world-writable':
        target.chmod(0o666)
    else:
        os.link(target, site.home / 'linked-target.py')
    with pytest.raises(ValueError, match='regular user-owned'):
        patch.plan(site.home, site.launcher, enable=True)
    assert contents(site) == site.original and not patch._directory().exists()


def test_group_writable_native_modes_survive_apply_and_removal(installation):
    site = installation
    for name in site.original:
        (site.root / name).chmod(0o664)
    apply(site)
    assert all((site.root / name).stat().st_mode & 0o777 == 0o664 for name in site.original)
    assert patch.remove(site.repo, site.home, site.launcher)
    assert contents(site) == site.original
    assert all((site.root / name).stat().st_mode & 0o777 == 0o664 for name in site.original)


def test_drift_during_successful_native_probe_is_not_adopted(installation, monkeypatch):
    site = installation
    name = next(iter(site.original))
    def mutate(*args, candidate=None):
        if candidate:
            return
        (site.root / name).write_bytes(b'# concurrent owner edit\n')
    monkeypatch.setattr(patch, '_verify', mutate)
    with pytest.raises(ValueError, match='changed during native'):
        apply(site)
    assert (site.root / name).read_bytes() == b'# concurrent owner edit\n'
    record = patch._read(patch._state_path(site.root))
    assert record['phase'] == 'failed' and record['owned']


def test_removal_without_opt_in_does_not_inspect_hermes(installation, monkeypatch):
    site = installation
    monkeypatch.setattr(patch, 'selected_checkout', lambda *args: pytest.fail('selected Hermes'))
    assert patch.remove(site.repo, site.home, site.launcher) is False
    assert patch.remove(site.repo, None, site.launcher) is False


def test_removal_restores_only_owned_patch_and_disables_future_reapplication(installation):
    site = installation
    apply(site)
    assert patch.remove(site.repo, site.home, site.launcher)
    assert contents(site) == site.original
    record = patch._read(patch._state_path(site.root))
    assert not record['owned'] and not record['enabled'] and record['phase'] == 'removed'
    assert patch.plan(site.home, site.launcher) is None
    assert patch.remove(site.repo, site.home, site.launcher) is False


def test_shared_checkout_keeps_patch_until_last_opted_in_home_is_removed(installation):
    site = installation
    apply(site)
    second = site.home.parent / 'other-profile'
    second.mkdir()
    apply(site, home=second)
    assert patch.remove(site.repo, site.home, site.launcher) is False
    assert contents(site) == site.patched
    assert patch._read(patch._state_path(site.root))['homes'] == [str(second)]
    assert patch.plan(site.home, site.launcher) is None
    assert patch.plan(second, site.launcher)['action'] == 'verify-owned'
    assert patch.remove(site.repo, second, site.launcher)
    assert contents(site) == site.original


@pytest.mark.parametrize('committed', [False, True])
def test_removal_never_reverses_external_or_committed_upstream_patch(installation, committed):
    site = installation
    for name, content in site.patched.items():
        (site.root / name).write_bytes(content)
    if committed:
        git(site.root, 'add', '.')
        git(site.root, 'commit', '--quiet', '-m', 'Upstream exact accessor')
    apply(site)
    before = {name: file_identity(site.root / name) for name in site.original}
    assert patch.remove(site.repo, site.home, site.launcher)
    assert contents(site) == site.patched
    assert {name: file_identity(site.root / name) for name in site.original} == before


def test_removal_does_not_reverse_owned_patch_that_user_committed(installation):
    site = installation
    apply(site)
    git(site.root, 'add', '.')
    git(site.root, 'commit', '--quiet', '-m', 'Keep the exact accessor in native history')
    before = {name: file_identity(site.root / name) for name in site.original}
    assert patch.remove(site.repo, site.home, site.launcher)
    assert contents(site) == site.patched
    assert {name: file_identity(site.root / name) for name in site.original} == before


def test_removal_refuses_overlapping_user_edit_and_retains_ownership_record(installation):
    site = installation
    apply(site)
    (site.root / next(iter(site.original))).write_bytes(b'# user changed owned patch\n')
    before = contents(site), patch._state_path(site.root).read_bytes()
    with pytest.raises(ValueError, match='overlap'):
        patch.remove(site.repo, site.home, site.launcher)
    assert (contents(site), patch._state_path(site.root).read_bytes()) == before


@pytest.mark.parametrize('operation', ['apply', 'remove'])
def test_partial_owned_patch_can_be_removed_after_interruption(installation, monkeypatch, operation):
    site = installation
    if operation == 'remove':
        apply(site)
    atomic = patch._atomic
    calls = 0
    def interrupted(path, content, mode=0o600):
        nonlocal calls
        if Path(path).parent == site.root / 'gateway':
            calls += 1
            if calls == 2:
                raise KeyboardInterrupt()
        return atomic(path, content, mode)
    monkeypatch.setattr(patch, '_atomic', interrupted)
    with pytest.raises(KeyboardInterrupt):
        if operation == 'apply':
            apply(site)
        else:
            patch.remove(site.repo, site.home, site.launcher)
    assert patch._read(patch._state_path(site.root))['owned']
    monkeypatch.setattr(patch, '_atomic', atomic)
    assert patch.remove(site.repo, site.home, site.launcher)
    assert contents(site) == site.original


@pytest.mark.parametrize('damage', ['content', 'mode', 'keys', 'patch-id', 'patch-checksum'])
def test_corrupt_owned_backup_is_refused_before_native_restoration(installation, damage):
    site = installation
    apply(site)
    path = patch._state_path(site.root)
    record = json.loads(path.read_text())
    first = next(iter(site.original))
    if damage == 'content':
        record['originals'][first]['content'] = 'ZGlmZmVyZW50Cg=='
    elif damage == 'mode':
        record['originals'][first]['mode'] = 0o666
    elif damage == 'keys':
        record['originals'].pop(first)
    elif damage == 'patch-id':
        record['patch_id'] = 'different-repair'
    else:
        record['patch_sha256'] = '0' * 64
    path.write_text(json.dumps(record))
    before = contents(site), path.read_bytes()
    with pytest.raises(ValueError, match='ownership backup'):
        patch.remove(site.repo, site.home, site.launcher)
    assert (contents(site), path.read_bytes()) == before


def test_legacy_receipts_have_complete_hashes():
    from hfp_mcp.hermes_compat import TESTED_HERMES_COMMIT, TESTED_HERMES_COMMITS
    assert TESTED_HERMES_COMMIT in TESTED_HERMES_COMMITS
    for targets in patch.LEGACY_RECEIPTS.values():
        assert set(targets) == set(patch.TARGETS)
        for original, patched in targets.values():
            assert original != patched and len(bytes.fromhex(original)) == len(bytes.fromhex(patched)) == 32
    assert patch.digest((Path(__file__).parents[1] / 'setup/hermes-api-run-identity.patch').read_bytes()) == patch.PATCH_SHA256


def test_new_unlisted_revision_preserves_consent_and_restores_its_own_bytes(installation, monkeypatch):
    site = installation
    apply(site)
    second_home = site.home.parent / 'other-profile'
    second_home.mkdir()
    apply(site, home=second_home)
    old = patch._read(patch._state_path(site.root))
    assert old['patch_id'] == patch.PATCH_ID
    # Simulate an independent Hermes update replacing all tracked files.
    new = {name: b'# new version\n' + data for name, data in site.original.items()}
    patched = {name: b'# new version\n' + data for name, data in site.patched.items()}
    for name, data in new.items():
        (site.root / name).write_bytes(data)
    git(site.root, 'add', '.')
    git(site.root, 'commit', '--quiet', '-m', 'Next native version')
    commit = git(site.root, 'rev-parse', 'HEAD')
    assert patch.patch_status(site.home)['state'] == 'drifted'
    assert old == patch._read(patch._state_path(site.root))
    plan = patch.plan(site.home, site.launcher)
    assert plan['action'] == 'apply' and plan['owned'] is False
    result = patch.apply_and_verify(site.repo, plan)
    record = patch._read(patch._state_path(site.root))
    assert record['patch_id'] == patch.PATCH_ID and record['homes'] == old['homes']
    assert record['fingerprint']['commit'] == commit
    assert record['targets'] != old['targets']
    assert result['owned'] and contents(site) == patched
    assert patch.patch_status(site.home) == {'state': 'verified', 'next_action': None}
    assert patch.remove(site.repo, site.home, site.launcher) is False
    assert patch.remove(site.repo, second_home, site.launcher)
    assert contents(site) == new


def test_patch_status_is_local_read_only_and_tolerates_unavailable_metadata(installation, monkeypatch):
    site = installation
    assert patch.patch_status(None)['state'] == 'not-enabled'
    assert patch.patch_status(site.home)['state'] == 'not-enabled'
    assert not patch._directory().exists()
    apply(site)
    path = patch._state_path(site.root)
    before = file_identity(path)
    monkeypatch.setattr(patch, 'selected_checkout', lambda *args: pytest.fail('inspected launcher'))
    assert patch.patch_status(site.home)['state'] == 'verified'
    (site.root / next(iter(site.original))).write_bytes(b'# user edit\n')
    report = patch.patch_status(site.home)
    assert report['state'] == 'drifted' and 'update --check' in report['next_action']
    assert file_identity(path) == before
    def timeout(*args, **kwargs):
        assert kwargs['timeout'] < 0.5
        raise subprocess.TimeoutExpired('git', kwargs['timeout'])
    monkeypatch.setattr(patch, '_git', timeout)
    assert patch.patch_status(site.home)['state'] == 'unknown'
    path.write_text('truncated')
    assert patch.patch_status(site.home)['state'] == 'unknown'


@pytest.mark.parametrize('route_type', ['outbound', 'default', 'numbers'])
@pytest.mark.parametrize('fallback', [True, False])
def test_classic_requirements_follow_only_routes_on_the_selected_profile(tmp_path, route_type, fallback):
    route = SimpleNamespace(voice='gemini_live' if fallback else 'classic',
                            fallback='classic' if fallback else None, endpoint='me')
    routing = SimpleNamespace(numbers={}, default=None, outbound=None,
                              endpoints={'me': SimpleNamespace(profile='office')})
    setattr(routing, route_type, {'synthetic': route} if route_type == 'numbers' else route)
    assert not patch._classic_configured(tmp_path, routing)
    assert patch._classic_configured(tmp_path / 'profiles/office', routing)
    route.voice, route.fallback = 'gemini_live', None
    assert not patch._classic_configured(tmp_path / 'profiles/office', routing)


def test_shared_patch_checks_classic_only_for_participating_profiles(tmp_path, monkeypatch, capsys):
    from hfp_mcp.routing import RoutingConfig

    home = tmp_path / 'default'
    profile = home / 'profiles/office'
    profile.mkdir(parents=True)
    (profile / 'config.yaml').write_text('model: {}\n')
    route = SimpleNamespace(voice='classic', fallback=None, endpoint='me')
    routing = SimpleNamespace(numbers={}, default=route, outbound=None,
                              endpoints={'me': SimpleNamespace(profile='office')})
    monkeypatch.setattr(RoutingConfig, 'load', lambda: routing)
    monkeypatch.setitem(sys.modules, 'gateway.status', SimpleNamespace(live_gateway_pid_for_home=lambda _: None))
    monkeypatch.setattr(sys, 'argv', ['hermes_patch', '--native-idle', '--home', str(home), '--check-routes'])
    patch.main()
    assert json.loads(capsys.readouterr().out) == {'idle': True, 'classic': False}
    (profile / 'plugins/hfp-phone').mkdir(parents=True)
    patch.main()
    assert json.loads(capsys.readouterr().out) == {'idle': True, 'classic': True}
    monkeypatch.setattr(RoutingConfig, 'load', lambda: pytest.fail('read settings during removal'))
    monkeypatch.setattr(sys, 'argv', ['hermes_patch', '--native-idle', '--home', str(home)])
    patch.main()
    assert json.loads(capsys.readouterr().out) == {'idle': True}


@pytest.mark.parametrize('classic', [False, True])
def test_native_proof_requires_speech_only_when_configured(tmp_path, monkeypatch, classic):
    value = {'home': str(tmp_path), 'launcher': 'hermes', 'action': 'apply', 'checkout': str(tmp_path)}
    monkeypatch.setattr(patch, 'managed_script_command', lambda launcher, script, args, env: args)

    def fake_run(command, **kwargs):
        if '--native-idle' in command:
            assert '--check-routes' in command
            return subprocess.CompletedProcess(command, 0, json.dumps({'idle': True, 'classic': classic}))
        assert '--require-run-identity' in command
        assert ('--require-classic' in command) is classic
        (Path(command[command.index('--child-home') + 1]) / '.hfp-identity-verified').touch()
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, 'run', fake_run)
    value['require_classic'] = patch._ensure_idle(value, ())
    assert value['require_classic'] is classic
    patch._verify(tmp_path, value, ())


@pytest.mark.parametrize('migrate', [True, False])
def test_legacy_ownership_can_be_reverified_or_removed(installation, monkeypatch, migrate):
    site = installation
    apply(site)
    path = patch._state_path(site.root)
    legacy = json.loads(path.read_text())
    targets = legacy.pop('targets')
    legacy.update(format=1, patch_id='legacy-test-id')
    monkeypatch.setitem(patch.LEGACY_RECEIPTS, 'legacy-test-id', targets)
    path.write_text(json.dumps(legacy))
    before = {name: file_identity(site.root / name) for name in site.original}
    assert patch.plan(site.home, site.launcher)['action'] == 'verify-owned'
    assert json.loads(path.read_text()) == legacy
    if migrate:
        assert apply(site)['owned']
        receipt = patch._read(path)
        assert receipt['format'] == 2 and receipt['targets'] == targets
        assert receipt['homes'] == legacy['homes'] and receipt['originals'] == legacy['originals']
        assert {name: file_identity(site.root / name) for name in site.original} == before
    assert patch.remove(site.repo, site.home, site.launcher)
    assert contents(site) == site.original


@pytest.mark.parametrize('source', [
    'def current_api_request_id(): return None',
    'from elsewhere import native_id as current_api_request_id',
    'api_execution = object()\ndef current_api_run_id(): return None',
])
def test_native_support_bypasses_patch_rendering_and_never_claims_files(installation, monkeypatch, source):
    site = installation
    (site.root / patch.TARGETS[0]).write_text(source + '\n')
    git(site.root, 'commit', '--quiet', '-am', 'Native identity API')
    monkeypatch.setattr(patch, '_images', lambda *a, **kw: pytest.fail('unnecessary patch attempt'))
    before = contents(site)
    plan = patch.plan(site.home, site.launcher, enable=True)
    assert plan['action'] == 'verify-upstream'
    assert not patch.apply_and_verify(site.repo, plan)['owned']
    assert site.events == ['custody', 'idle', 'verify']
    assert patch.remove(site.repo, site.home, site.launcher)
    assert contents(site) == before


@pytest.mark.parametrize('source', [
    'async def current_api_request_id(): return None',
    'def current_api_request_id(*, request): return request',
    'def current_api_run_id(): return None',
])
def test_incompatible_native_contract_is_not_shadowed_by_patch(installation, source):
    site = installation
    (site.root / patch.TARGETS[0]).write_text(source + '\n')
    git(site.root, 'commit', '--quiet', '-am', 'Incompatible native contract')
    before = contents(site)
    with pytest.raises(ValueError, match='Hermes .*identity'):
        apply(site)
    assert not site.events and contents(site) == before


def test_ambiguous_patch_context_is_refused(installation):
    site = installation
    name = patch.TARGETS[1]
    (site.root / name).write_bytes(site.original[name] * 2)
    git(site.root, 'commit', '--quiet', '-am', 'Duplicated ingress contexts')
    with pytest.raises(ValueError, match='ambiguous'):
        apply(site)
    assert not site.events and not patch._directory().exists()


def test_staged_behavior_failure_preserves_checkout_and_previous_receipt(installation, monkeypatch):
    site = installation
    apply(site)
    path = patch._state_path(site.root)
    previous = path.read_bytes()
    for name, original in site.original.items():
        (site.root / name).write_bytes(original)
    before = {name: file_identity(site.root / name) for name in site.original}

    def fail(repo, current, descriptors, *, candidate):
        assert candidate == site.patched and contents(site) == site.original
        assert path.read_bytes() == previous
        raise ValueError('trial failed')
    monkeypatch.setattr(patch, '_verify', fail)
    with pytest.raises(ValueError, match='trial failed'):
        patch.apply_and_verify(site.repo, patch.plan(site.home, site.launcher))
    assert path.read_bytes() == previous
    assert {name: file_identity(site.root / name) for name in site.original} == before


def test_drift_during_staged_verification_is_not_overwritten(installation, monkeypatch):
    site = installation
    name = patch.TARGETS[0]
    def change(repo, current, descriptors, *, candidate):
        (site.root / name).write_bytes(b'# changed while testing\n')
    monkeypatch.setattr(patch, '_verify', change)
    with pytest.raises(ValueError, match='changed during the patch trial'):
        apply(site)
    assert contents(site) == {**site.original, name: b'# changed while testing\n'}
    assert not patch._directory().exists()


def test_trial_requires_completed_behavior_proof_even_if_launcher_returns_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(patch, 'managed_script_command', lambda launcher, script, args, env: args)
    def incomplete(command, **kwargs):
        staging = Path(command[command.index('--identity-candidate') + 1])
        home = Path(command[command.index('--child-home') + 1])
        assert all((staging / name).read_bytes() == b'# proposed\n' for name in patch.TARGETS)
        assert not any(home.iterdir())
        return subprocess.CompletedProcess(command, 0)
    monkeypatch.setattr(subprocess, 'run', incomplete)
    value = {'home': str(tmp_path), 'launcher': 'hermes', 'checkout': str(tmp_path)}
    with pytest.raises(ValueError, match='native verification failed'):
        patch._verify(tmp_path, value, (), candidate={name: b'# proposed\n' for name in patch.TARGETS})


def test_removal_reconstructs_patch_before_trusting_saved_digests(installation):
    site = installation
    apply(site)
    path = patch._state_path(site.root)
    receipt = json.loads(path.read_text())
    name = patch.TARGETS[1]
    (site.root / name).write_bytes(b'# local work\n')
    receipt['targets'][name][1] = patch.digest(b'# local work\n')
    path.write_text(json.dumps(receipt))
    before = contents(site)
    with pytest.raises(ValueError, match='ownership backup'):
        patch.remove(site.repo, site.home, site.launcher)
    assert contents(site) == before


def test_verification_cannot_roll_back_a_newly_committed_change(installation, monkeypatch):
    site = installation
    def commit_during_check(repo, current, descriptors, *, candidate=None):
        if candidate is None:
            git(site.root, 'commit', '--quiet', '-am', 'Retain the changes in Hermes history')
    monkeypatch.setattr(patch, '_verify', commit_during_check)
    with pytest.raises(ValueError, match='changed during native'):
        apply(site)
    assert contents(site) == site.patched
    assert not git(site.root, 'status', '--porcelain')
    assert patch.plan(site.home, site.launcher)['action'] == 'verify-upstream'
