"""Host-Python daemon environments shared by installation and updates (stdlib only)."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from email.parser import Parser
import fcntl
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
import zipfile


sys.dont_write_bytecode = True
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


MIN_PYTHON = (3, 11)
MAX_PYTHON = (3, 13)
PYTHON_RANGE = f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}–{MAX_PYTHON[0]}.{MAX_PYTHON[1]}"
RECORD = "hfp-install.json"
INSTALLATION_EPOCH = 1
DAEMON_UNIT = "hfp-mcp.service"
GATEWAY_UNIT = "hermes-gateway.service"


def validate_version(version):
    if not MIN_PYTHON <= tuple(version[:2]) <= MAX_PYTHON:
        raise ValueError(f"Supported daemon runtime: {PYTHON_RANGE}")


def run(command, **kwargs):
    """Keep build output on stderr so prepare's stdout is just the candidate path."""
    return subprocess.run([str(part) for part in command], check=True, stdout=sys.stderr, **kwargs)


def json_command(command, *, env=None, timeout=30):
    result = subprocess.run(
        [str(part) for part in command], env=env, timeout=timeout,
        capture_output=True, text=True,
    )
    if result.returncode:
        # Configuration and HTTP exceptions may contain credentials; do not echo them.
        raise ValueError(f"Runtime check failed (exit {result.returncode}); run the selected interpreter's diagnostics")
    return json.loads(result.stdout)


def probe_python(executable, *, native=False):
    resolved = shutil.which(str(Path(executable).expanduser()))
    if not resolved:
        raise ValueError(f"Python interpreter not found: {executable}; install it on the host first")
    code = (
        "import sys,json; print(json.dumps({'base_python':sys._base_executable,"
        "'python_version':'.'.join(map(str,sys.version_info[:3]))}))"
    )
    info = json_command([resolved, "-I", "-B", "-c", code])
    validate_version(tuple(map(int, info["python_version"].split("."))))
    # Probe the actual host base, not packages inherited from a caller's venv.
    info["base_python"] = str(Path(info["base_python"]).resolve())
    if native:
        code = (
            "import dbus,dbus.mainloop.glib,gi; from gi.repository import GLib; "
            "assert GLib.MainLoop; import json; print(json.dumps({'native':True}))"
        )
        try:
            json_command([info["base_python"], "-I", "-B", "-c", code])
        except ValueError as exc:
            raise ValueError(
                "D-Bus/GLib bindings are missing for the selected host Python. "
                "Install matching python3-dbus/python3-gi bindings or compatible native builds; "
                "do not copy compiled bindings from another Python minor version."
            ) from exc
    return info


def validate_home(home, launcher):
    if home is None:
        return None, None
    home = Path(home).expanduser().resolve()
    if not (home / "config.yaml").is_file():
        raise ValueError("--hermes-home must name an existing Hermes home")
    executable = shutil.which(str(Path(launcher).expanduser()))
    if not executable:
        raise ValueError("Managed Hermes launcher not found; select it with --hermes")
    return str(home), str(Path(executable).absolute())


def require_current_installation(record):
    """An update cannot carry data across the clean-install boundary."""
    from setup.upgrades import check_epoch
    check_epoch(record.get("installation_epoch"), INSTALLATION_EPOCH)


def _fresh_path(path):
    path = Path(path).expanduser().absolute()
    if ".." in path.parts or any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError("Fresh installation paths must not contain symlinks or traversal")
    return path


def has_hfp_settings(path):
    """Read only known HFP-owned assignments, not unrelated HFP-prefixed keys."""
    path = _fresh_path(path)
    if not path.exists():
        return False
    return bool(re.search(
        r"(?m)^\s*(?:export\s+)?HFP_(?:(?:MCP|HERMES|GEMINI|PHONE|GUEST|AT|ADAPTER|PAIRING)_"
        r"[A-Za-z_0-9]+|FULL_TRANSCRIPTS|RETENTION_DAYS|DEFAULT_REGION|ADMIN_APPROVAL_MODE|PLAYBACK_ROOTS)\s*=",
        path.read_text(),
    ))


def validate_fresh(repo, *, user_home=None, hermes_home=None, keep_config=False, management_file=None,
                   runtime_dir=None):
    """Require empty HFP storage; a current-epoch reset may retain configuration."""
    alias = repo / ".venv"
    if alias.exists() or alias.is_symlink():
        raise ValueError(
            "This installer requires a fresh checkout without .venv. "
            "Use setup/update.py for the new layout, or follow the clean-reinstall instructions "
            "for legacy installs. setup/reset.py --check previews an explicit destructive reset; "
            "--apply discards HFP configuration and data before a fresh installation."
        )
    selected_user = user_home is not None
    user_home = _fresh_path(Path.home() if user_home is None else user_home)
    state_root = _fresh_path(user_home / ".local/state" if selected_user else
                             os.environ.get("XDG_STATE_HOME", user_home / ".local/state"))
    config = _fresh_path(user_home / ".config/hfp-mcp")
    state = _fresh_path(state_root / "hfp-mcp")
    if keep_config:
        from setup import upgrades
        receipt = _fresh_path(management_file or os.environ.get("HFP_MCP_MANAGEMENT_FILE")
                              or state_root / "hfp-mcp-management/state.json")
        try:
            info = receipt.stat()
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != user_home.stat().st_uid
                    or info.st_mode & 0o077):
                raise ValueError
            saved = json.loads(receipt.read_text())
            completed = saved.get("last_operation") or {}
            selected_home = str(_fresh_path(hermes_home)) if hermes_home is not None else None
            if (saved.get("format") != 1 or saved.get("repo") != str(Path(repo).absolute())
                    or saved.get("hermes_home") != selected_home
                    or saved.get("mode") not in {"not-installed", "uninstalled"}
                    or saved.get("admissions_closed") is not True or saved.get("operation")
                    or completed.get("action") not in {"reset", "uninstall"}
                    or completed.get("complete") is not True):
                raise ValueError
        except (OSError, ValueError, TypeError, AttributeError):
            raise ValueError(
                "--keep-config cannot cross the clean-install boundary. Check the saved reset receipt, "
                "checkout and selected Hermes home before retrying."
            ) from None
        require_current_installation(saved)
        manifest = upgrades.local_manifest(repo)
        retained = upgrades.level_of(saved, manifest)
        if saved.get("upgrade") or any(step["scope"] == "config" for step in manifest["steps"][retained:]):
            raise ValueError("Retained settings need migration. Reinstall the matching checkout with "
                             "--keep-config, then run hfp-mcp update.")

    def residual(path, *, allowed=(), empty_ok=True):
        path = _fresh_path(path)
        if not path.exists():
            return
        if path.is_dir():
            children = list(path.iterdir())
            for child in children:
                _fresh_path(child)
            if (empty_ok or children) and not any(p.name not in allowed or not p.is_file() for p in children):
                return
        raise ValueError(
            "HFP configuration or data remains; run a full reset or uninstall --purge "
            "before a clean installation. No files were changed."
        )

    # Former paths are checked only to prevent accidentally retaining old data.
    residual(user_home / ".config/hfp-mcp.env")
    if keep_config:
        if config.exists() and not config.is_dir():
            raise ValueError("The HFP configuration directory must be a directory")
        residual(state, allowed=("control.token",))
    else:
        residual(config)
        residual(state)
    runtime_root = _fresh_path(runtime_dir or (f"/run/user/{user_home.stat().st_uid}" if selected_user else
                               os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{user_home.stat().st_uid}")))
    residual(runtime_root / "hfp-mcp")
    selected_home = hermes_home or os.environ.get("HERMES_HOME") or user_home / ".hermes"
    selected_home = _fresh_path(selected_home)
    homes = [selected_home]
    profiles = _fresh_path(selected_home / "profiles")
    if profiles.exists():
        homes.extend(_fresh_path(p) for p in profiles.iterdir() if not p.name.startswith(".") and p.is_dir())
    for home in homes:
        for relative in ("hfp-phone", "hfp-phone-backups", "plugins/hfp-phone", "plugins/hfp-call-awareness",
                         "skills/communications/phone-call-operations"):
            residual(home / relative, empty_ok=False)
        plugins = _fresh_path(home / "plugins")
        if plugins.exists():
            for path in plugins.glob("hfp-phone.backup-*"):
                residual(path, empty_ok=False)
        scripts = _fresh_path(home / "scripts")
        if scripts.exists():
            for pattern in ("hfp-phone-*.py", "hfp-reminder-*.py"):
                for path in scripts.glob(pattern):
                    residual(path)
        env = _fresh_path(home / ".env")
        if not keep_config and has_hfp_settings(env):
            raise ValueError("HFP profile configuration remains; complete a full reset before installing")


def read_installation(repo):
    alias = repo / ".venv"
    if not alias.is_symlink():
        raise ValueError("Legacy or missing .venv layout; follow the clean-reinstall instructions")
    target = alias.resolve()
    if target.parent != repo.resolve() or not target.name.startswith(".venv-"):
        raise ValueError("The .venv link must select a .venv-<id> directory in this checkout")
    try:
        record = json.loads((target / RECORD).read_text())
    except (OSError, ValueError) as exc:
        raise ValueError("Broken environment: installation record is missing or unreadable; reinstall") from exc
    if (not isinstance(record, dict) or record.get("format") != 1 or not isinstance(record.get("base_python"), str)
            or not isinstance(record.get("python_version"), str)
            or record.get("extras") not in (["daemon"], ["daemon", "gemini-live"])
            or not isinstance(record.get("wheel_sha256"), str)
            or not isinstance(record.get("hermes_home"), (str, type(None)))
            or not isinstance(record.get("hermes_launcher"), (str, type(None)))
            or bool(record.get("hermes_home")) != bool(record.get("hermes_launcher"))):
        raise ValueError("Invalid installation record; reinstall")
    return target, record


def validate_update_lock(repo, descriptor):
    path = Path(repo) / ".hfp-update.lock"
    if path.is_symlink():
        raise ValueError("Refusing a symlinked installation lock")
    info, expected = os.fstat(descriptor), path.stat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or (info.st_dev, info.st_ino) != (expected.st_dev, expected.st_ino)):
        raise ValueError("Invalid inherited installation lock")
    os.set_inheritable(descriptor, False)


def _require_borrowed_lock_held(repo):
    """An explicit marker and matching inode do not prove a parent holds flock."""
    probe = os.open(Path(repo) / ".hfp-update.lock", os.O_RDONLY | os.O_NOFOLLOW)
    try:
        validate_update_lock(repo, probe)
        try:
            fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        # This independent description could acquire the file, so nobody held
        # the supposed parent lock. Release only this probe and refuse adoption.
        fcntl.flock(probe, fcntl.LOCK_UN)
        raise ValueError("The parent installation lock is not held")
    finally:
        os.close(probe)


@contextmanager
def update_lock(repo, *, inherited_fd=None, borrowed_fd=None, handoff=False):
    if inherited_fd is not None and borrowed_fd is not None:
        raise ValueError("Choose one installation lock handoff")
    path = Path(repo) / ".hfp-update.lock"
    if borrowed_fd is not None:
        # sudo and runuser preserve stdin. Duplication retains the parent's
        # locked open-file description without taking ownership of its fd.
        descriptor = os.dup(borrowed_fd)
    elif inherited_fd is None:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    else:
        descriptor = inherited_fd
    try:
        validate_update_lock(repo, descriptor)
        if borrowed_fd is not None:
            _require_borrowed_lock_held(repo)
    except BaseException:
        os.close(descriptor)
        raise
    with os.fdopen(descriptor, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Another installation or update is running") from exc
        try:
            yield handle
        finally:
            # LOCK_UN affects every descriptor for this open-file description,
            # including the outer CLI's lock spanning the privileged installer.
            # A borrower closes only its duplicate; the parent releases its lock.
            # The public install may be interrupted while its privileged child
            # is still exiting. Closing the owner instead keeps a handed-off
            # lock held until the final child descriptor has also been closed.
            if borrowed_fd is None and not handoff:
                fcntl.flock(handle, fcntl.LOCK_UN)


@lru_cache(maxsize=1)
def identity_helpers():
    """Load the dependency-free source helper without importing the daemon."""
    import runpy
    return runpy.run_path(str(Path(__file__).resolve().parents[1] / "src/hfp_mcp/build_identity.py"))


def wheel_identity(wheel):
    """Read the code identity frozen into the installed bytes, never live Git."""
    try:
        with zipfile.ZipFile(wheel) as archive:
            names = archive.namelist()
            stamp = "hfp_mcp/_build_identity.json"
            metadata = [name for name in names if name.startswith("hfp_mcp-")
                        and name.endswith(".dist-info/METADATA")]
            if names.count(stamp) != 1 or len(metadata) != 1:
                raise ValueError("Application wheel has missing or ambiguous identity metadata")
            saved = json.loads(archive.read(stamp))
            headers = Parser().parsestr(archive.read(metadata[0]).decode())
            versions = headers.get_all("Version", [])
        if (not isinstance(saved, dict) or type(saved.get("format")) is not int or saved["format"] != 1
                or len(versions) != 1 or headers.get_all("Name", []) != ["hfp-mcp"]
                or saved.get("version") != versions[0]):
            raise ValueError("Application wheel identity does not match its package version")
        identity = identity_helpers()["normalize_identity"](saved)
        if (not identity.get("version") or not identity.get("content_digest")
                or any(identity.get(key) != saved.get(key) for key in (
                    "version", "commit", "dirty", "content_digest"))):
            raise ValueError("Application wheel identity is invalid")
        return identity
    except (OSError, KeyError, UnicodeError, zipfile.BadZipFile, json.JSONDecodeError):
        raise ValueError("Application wheel identity is unavailable; rebuild from the complete source checkout") from None


def environment_record(info, extras, home, launcher, wheel):
    identity = wheel_identity(wheel)
    return {
        "format": 1, **info, "installation_epoch": INSTALLATION_EPOCH, "extras": extras,
        "hermes_home": home, "hermes_launcher": launcher,
        "package_version": identity["version"], "build_identity": identity,
        "git_commit": identity.get("commit"), "git_dirty": identity.get("dirty"),
        "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
    }


def build_environment(repo, info, extras, home=None, launcher=None):
    """Build at the final path: console scripts and pyvenv.cfg refer to it."""
    from setup import upgrades
    target = upgrades.receipt(upgrades.local_manifest(repo))
    candidate = Path(tempfile.mkdtemp(prefix=".venv-", dir=repo))
    try:
        run([info["base_python"], "-I", "-m", "venv", "--system-site-packages", candidate])
        python = candidate / "bin/python"
        wheels = candidate / "wheels"
        run([python, "-I", "-m", "pip", "wheel", "--disable-pip-version-check", "--no-input",
             "--no-deps", "--wheel-dir", wheels, repo])
        artifacts = list(wheels.glob("hfp_mcp-*.whl"))
        if len(artifacts) != 1:
            raise ValueError("Expected exactly one hfp-mcp application wheel")
        wheel = artifacts[0]
        # Force only our application into this venv; distro native bindings remain
        # eligible to satisfy dependencies without being upgraded or uninstalled.
        run([python, "-I", "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
             "--ignore-installed", "--no-deps", wheel])
        requirement = f"hfp-mcp[{','.join(extras)}] @ {wheel.as_uri()}"
        run([python, "-I", "-m", "pip", "install", "--disable-pip-version-check", "--no-input", requirement])
        check_dependencies(python, extras)
        smoke_environment(python, gemini="gemini-live" in extras)
        record = environment_record(info, extras, home, launcher, wheel)
        if target != upgrades.receipt(upgrades.local_manifest(repo)):
            raise ValueError("Migration registry changed during build. Retry with a stable checkout.")
        record.update(target)
        from setup.management import state_path
        record["management_file"] = str(state_path())
        path = candidate / RECORD
        path.write_text(json.dumps(record, indent=2) + "\n")
        path.chmod(0o600)
        return candidate
    except BaseException:
        shutil.rmtree(candidate)
        raise


def smoke_environment(python, *, gemini):
    code = (
        "import sys,json; from pathlib import Path; import dbus,dbus.mainloop.glib,gi; "
        "from gi.repository import GLib; import hfp_mcp, hfp_mcp.server; "
        "from hfp_mcp.audio.opening import outgoing_opening; "
        "assert Path(hfp_mcp.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()); "
        "assert outgoing_opening().pcm; "
        + ("import google.genai,soxr; " if gemini else "")
        + "print(json.dumps({'smoke':True}))"
    )
    # Server imports and optional providers must never touch real user state.
    with tempfile.TemporaryDirectory(prefix="hfp-smoke-") as directory:
        env = {
            "PATH": os.environ.get("PATH", os.defpath), "HOME": directory,
            "HFP_MCP_ENV_FILE": str(Path(directory) / "absent.env"),
            "HFP_MCP_CONFIG": str(Path(directory) / "absent.yaml"),
            "XDG_STATE_HOME": directory, "XDG_CACHE_HOME": directory,
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        json_command([python, "-I", "-B", "-c", code], env=env)


def dependency_errors(extras, get_distribution=None):
    """Check our dependency closure, not unrelated distro tools visible via site.

    Executed only by a selected venv subprocess: importing this source module
    from the host updater still requires only the standard library.
    """
    from importlib.metadata import PackageNotFoundError, distribution
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    get_distribution = get_distribution or distribution
    pending = [("hfp-mcp", frozenset(extras))]
    seen, errors = set(), set()
    while pending:
        name, enabled = pending.pop()
        identity = (canonicalize_name(name), enabled)
        if identity in seen:
            continue
        seen.add(identity)
        try:
            installed = get_distribution(name)
        except PackageNotFoundError:
            errors.add(f"{name} is missing")
            continue
        for spec in installed.requires or ():
            requirement = Requirement(spec)
            if requirement.marker and not any(
                requirement.marker.evaluate({"extra": extra}) for extra in ("", *enabled)
            ):
                continue
            try:
                dependency = get_distribution(requirement.name)
            except PackageNotFoundError:
                errors.add(f"{name} requires missing {requirement.name}")
                continue
            if not requirement.specifier.contains(dependency.version, prereleases=True):
                errors.add(f"{name} requires {requirement.name}{requirement.specifier}; found {dependency.version}")
            pending.append((requirement.name, frozenset(requirement.extras)))
    return sorted(errors)


def check_dependencies(python, extras):
    code = ("import json,runpy,sys; tools=runpy.run_path(sys.argv[1]); "
            "print(json.dumps(tools['dependency_errors'](sys.argv[2:])))")
    errors = json_command([python, "-I", "-B", "-c", code, Path(__file__).resolve(), *extras])
    if errors:
        raise ValueError("Application dependency validation failed: " + "; ".join(errors))


def activate(repo, candidate):
    if candidate.parent.resolve() != repo.resolve() or not candidate.name.startswith(".venv-"):
        raise ValueError("Candidate must be a final .venv-<id> directory in the checkout")
    if not (candidate / RECORD).is_file() or not (candidate / "bin/python").is_file():
        raise ValueError("Candidate is incomplete")
    alias = repo / ".venv"
    if alias.exists() and not alias.is_symlink():
        raise ValueError("Refusing to replace a legacy .venv directory")
    temporary = repo / (".venv-link-" + uuid.uuid4().hex)
    try:
        temporary.symlink_to(candidate.name, target_is_directory=True)
        os.replace(temporary, alias)
    finally:
        temporary.unlink(missing_ok=True)


def service_state(unit):
    result = subprocess.run(["systemctl", "--user", "show", unit, "--property=ActiveState", "--value"],
                            check=True, capture_output=True, text=True)
    state = result.stdout.strip()
    if state not in {"active", "inactive", "failed", ""}:
        raise ValueError(f"{unit} is {state}; wait for its current operation to finish")
    return state == "active"


def systemctl(action, unit):
    run(["systemctl", "--user", action, unit], timeout=120)


APP_PROBE = '''
import asyncio, json, sys
from urllib.request import Request, urlopen
from hfp_mcp.settings import RuntimeConfig
from hfp_mcp.routing import RoutingConfig
try:
    config, routing = RuntimeConfig.load(), RoutingConfig.load()
    mode, profile = sys.argv[1:3]
    if mode in {'config', 'bridge-config'}:
        from pathlib import Path
        import hfp_mcp
        if not Path(hfp_mcp.__file__).resolve().is_relative_to(Path(sys.prefix).resolve()):
            raise ValueError('application must be installed in this venv, not editable or inherited')
        if mode == 'bridge-config':
            endpoints = [endpoint for endpoint in routing.endpoints.values() if endpoint.profile == profile]
            if not endpoints: raise ValueError('missing configured Hermes endpoint')
            for endpoint in endpoints:
                endpoint.secret()
                endpoint.secret(True)
        result = {'configured_phone': bool(config.device_address), 'routing_enabled': routing.enabled}
    elif mode == 'migration-paths':
        from pathlib import Path
        from hfp_mcp.config_paths import canonical_routing_path, routing_path
        from hfp_mcp.settings import service_environment, xdg_state_path, xdg_runtime_path
        result = {'standard': (config.database_file == xdg_state_path('calls.db')
            and config.bearer_token_file == xdg_state_path('control.token')
            and config.state_file == xdg_runtime_path('state.json')
            and routing_path(service_environment()) == canonical_routing_path())}
    elif mode == 'idle':
        from hfp_mcp.phone_cli import control
        status = control('/v1/phone')
        call_state = control('/v1/state').get('call', {}).get('state')
        terminal = {'completed', 'failed', 'cancelled', 'interrupted', 'uncertain'}
        active = sum(task.get('status') not in terminal
                     for group in status.get('native_phone_tasks', []) for task in group.get('tasks', []))
        unavailable = any(group.get('status') != 'ok' for group in status.get('native_phone_tasks', []))
        firing = any(row.get('status') == 'firing' for row in status.get('scheduled_callbacks', []))
        controller_idle = not status.get('enabled', False) or status.get('state') == 'idle'
        result = {'idle': call_state == 'idle' and controller_idle and not active and not firing,
                  'tasks_unavailable': unavailable}
    else:
        base = (config.daemon_url or f'http://127.0.0.1:{config.port}').rstrip('/').removesuffix('/mcp')
        if mode in {'daemon', 'daemon-live'}:
            path = '/readyz' if mode == 'daemon' and config.device_address else '/healthz'
            with urlopen(Request(base + path), timeout=5) as response:
                result = json.load(response)
            if not result.get('ok'): raise ValueError('daemon not ready')
        else:
            from hfp_mcp.hermes_api import HermesAPI
            async def check():
                endpoints = [endpoint for endpoint in routing.endpoints.values() if endpoint.profile == profile]
                if not endpoints: raise ValueError('missing configured Hermes endpoint for authenticated readiness')
                for endpoint in endpoints:
                    api = HermesAPI(endpoint)
                    try: await asyncio.wait_for(api.check(), timeout=8)
                    finally: await api.close()
            asyncio.run(check())
            result = {'bridge': True}
    print(json.dumps(result))
except Exception as exc:
    print(json.dumps({'error': type(exc).__name__}))
    sys.exit(1)
'''


def app_probe(python, mode, *, home=None):
    profile = Path(home).name if home and Path(home).parent.name == "profiles" else "default"
    return json_command([python, "-I", "-B", "-c", APP_PROBE, mode, profile], timeout=35)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["prepare", "activate"])
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--python", default="/usr/bin/python3")
    parser.add_argument("--with-gemini", action="store_true")
    parser.add_argument("--keep-config", action="store_true")
    parser.add_argument("--hermes-home", type=Path)
    parser.add_argument("--hermes", default="hermes")
    parser.add_argument("--environment", type=Path)
    parser.add_argument("--lock-stdin", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.lock_stdin and (args.action != "prepare" or os.environ.get("HFP_MCP_INSTALL_LOCK_STDIN") != "1"):
        parser.error("The stdin lock handoff requires the managed installer preparation")
    repo = args.repo.resolve()
    try:
        if args.action == "activate":
            if args.environment is None:
                parser.error("activate requires --environment")
            activate(repo, args.environment.absolute())
        else:
            with update_lock(repo, borrowed_fd=0 if args.lock_stdin else None):
                validate_fresh(repo, hermes_home=args.hermes_home, keep_config=args.keep_config)
                info = probe_python(args.python, native=True)
                home, launcher = validate_home(args.hermes_home, args.hermes)
                extras = ["daemon"] + (["gemini-live"] if args.with_gemini else [])
                print(build_environment(repo, info, extras, home, launcher))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Environment preparation failed: {exc}\n")


if __name__ == "__main__":
    main()
