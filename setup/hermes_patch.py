"""Opt-in, revision-pinned Hermes identity repair; never patch on agent startup."""
from __future__ import annotations

import argparse
import ast
import base64
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup import management
from setup.install_hermes import managed_script_command

BASE = "c925e8bbc4db34232dd8ecbe2dd31b70af6b33c0"
PATCH_ID = "canonical-api-request-identity-c925e8b-v1"
PATCH_SHA256 = "d5aab9b6c0c8f51db23dead6b53e9efb672e99f1169fabab0e42d4abc702e465"
TARGETS = {
    "gateway/session_api_turn.py": (
        "463e252579b053fb9f02bb201986d502fb9c0bf432faac609ae31852aa67d034",
        "a413e8d4245446fa934d26176718e1161881595f534c78f62c293046ba2d7b27"),
    "gateway/session_ingress.py": (
        "060e9b3a65c876f1a3d4a10c3d2e4fea9251348611530bf60eebec1174ffa732",
        "4f7bb74a85afbaf4b1de117258ae4aa94a3620ae2cdc50f1ca52d724f3d13704"),
}


def digest(content):
    return hashlib.sha256(content).hexdigest()


def _safe(path):
    return management.gate._safe(Path(path).expanduser().absolute())


def _regular(path):
    path = _safe(path)
    info = path.stat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) & 0o002):
        raise ValueError("Hermes patch paths must be regular user-owned files without world write access")
    return path


def _git_environment():
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], env=_git_environment(),
                            capture_output=True, check=False, timeout=30)
    if result.returncode:
        raise ValueError("Cannot verify the selected Hermes Git checkout; no patch was applied")
    return result.stdout


def _directory():
    return _safe(management.state_path().parent / "hermes-patches")


def _state_path(root):
    return _directory() / (digest(os.fsencode(str(root))) + ".json")


def _read(path):
    if not _safe(path).exists():
        return None
    path = _regular(path)
    if stat.S_IMODE(path.stat().st_mode) & 0o077 or path.stat().st_size > 1024 * 1024:
        raise ValueError("Hermes patch ownership record must be private and valid")
    try:
        value = json.loads(path.read_text())
        if (not isinstance(value, dict) or type(value.get("format")) is not int or value.get("format") != 1
                or type(value.get("enabled")) is not bool or type(value.get("owned")) is not bool
                or not isinstance(value.get("homes"), list)
                or any(not isinstance(home, str) for home in value["homes"])
                or not isinstance(value.get("checkout"), str)):
            raise ValueError
    except (ValueError, UnicodeError):
        raise ValueError("Invalid Hermes patch ownership record; inspect it before retrying") from None
    if value["owned"]:
        try:
            if (value.get("patch_id") != PATCH_ID or value.get("patch_sha256") != PATCH_SHA256
                    or set(value["originals"]) != set(TARGETS)):
                raise ValueError
            for name, entry in value["originals"].items():
                if (digest(base64.b64decode(entry["content"], validate=True)) != TARGETS[name][0]
                        or type(entry["mode"]) is not int or not 0 <= entry["mode"] <= 0o777
                        or entry["mode"] & 0o002):
                    raise ValueError
        except (ValueError, KeyError, TypeError):
            raise ValueError("Hermes patch ownership backup is invalid; no core files were changed") from None
    return value


def _atomic(path, content, mode=0o600):
    path = _safe(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".hfp-patch-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _write(path, value):
    management.gate._directory(_directory())
    _atomic(path, (json.dumps(value, sort_keys=True) + "\n").encode())


def _remembered(home):
    directory = _directory()
    if not directory.exists():
        return False
    return any(record["enabled"] and str(home) in record["homes"]
               for path in directory.glob("*.json") if (record := _read(path)))


def selected_checkout(home, launcher):
    result = subprocess.run(
        [str(launcher), "--print-runtime-command", "--module", "stat", "--", "hfp-patch-inspection"],
        env={**os.environ, "HERMES_HOME": str(home)}, check=True, capture_output=True, text=True, timeout=30)
    try:
        command = json.loads(result.stdout)
        if not isinstance(command, list) or command[1:3] != ["-I", "-c"]:
            raise ValueError
        roots = []
        for node in ast.walk(ast.parse(command[3])):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "insert" and isinstance(node.func.value, ast.Attribute)
                    and node.func.value.attr == "path" and isinstance(node.func.value.value, ast.Name)
                    and node.func.value.value.id == "sys" and len(node.args) == 2
                    and isinstance(node.args[0], ast.Constant) and node.args[0].value == 0
                    and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str)):
                candidate = _safe(node.args[1].value)
                if (candidate / "gateway/session_api_turn.py").is_file():
                    roots.append(candidate)
        if len(roots) != 1 or _git(roots[0], "rev-parse", "--show-toplevel").decode().strip() != str(roots[0]):
            raise ValueError
    except (ValueError, TypeError, IndexError, SyntaxError):
        raise ValueError("Hermes patch mode requires a supported launcher selecting an existing Git checkout") from None
    return roots[0]


def _fingerprint(root):
    files = {name: digest(_regular(root / name).read_bytes()) for name in TARGETS}
    if _git(root, "diff", "--cached", "--name-only", "--", *TARGETS).strip():
        raise ValueError("Staged Hermes edits overlap the identity patch; finish or remove those edits first")
    return {"commit": _git(root, "rev-parse", "HEAD").decode().strip(), "files": files}


def _public_accessor(content):
    try:
        return any(isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                   and node.name == "current_api_request_id" for node in ast.parse(content).body)
    except (SyntaxError, ValueError):
        return False


def plan(home, launcher, *, enable=False):
    """Read-only preflight. Missing opt-in does not bootstrap or inspect Hermes."""
    if home is None:
        if enable:
            raise ValueError("--patch-hermes requires a selected local --hermes-home")
        return None
    home = _safe(home)
    if not enable and not _remembered(home):
        return None
    root = selected_checkout(home, launcher)
    record = _read(_state_path(root))
    if record and record["checkout"] != str(root):
        raise ValueError("Hermes patch ownership does not match the selected checkout")
    fingerprint = _fingerprint(root)
    original = {name: pair[0] for name, pair in TARGETS.items()}
    patched = {name: pair[1] for name, pair in TARGETS.items()}
    owned = bool(record and record["owned"] and record.get("patch_id") == PATCH_ID)
    if fingerprint["commit"] == BASE:
        if fingerprint["files"] == original:
            action = "apply"
        elif fingerprint["files"] == patched:
            action = "verify-owned" if owned else "verify-external"
        elif (owned and record.get("phase") in {"applying", "removing", "failed"}
              and all(value in TARGETS[name] for name, value in fingerprint["files"].items())):
            action = "resume"
        else:
            raise ValueError("Local Hermes edits overlap the pinned identity patch; no files were changed")
    else:
        committed = _git(root, "cat-file", "blob", "HEAD:gateway/session_api_turn.py")
        if _public_accessor(committed) and all(
                fingerprint["files"][name] == digest(_git(root, "cat-file", "blob", "HEAD:" + name))
                for name in TARGETS):
            action, owned = "verify-upstream", False
        else:
            raise ValueError("No tested identity patch for this Hermes revision; foreground ask_hermes remains available. Update Hermes Phone's patch support before enabling COMPAT-02")
    return {"format": 1, "home": str(home), "launcher": str(launcher), "checkout": str(root),
            "action": action, "owned": owned, "fingerprint": fingerprint}


@contextmanager
def checkout_custody(root):
    """Use Hermes's own kernel lock, including its supported child-FD custody."""
    path = _regular(root / "hermes_cli/update_lock.py")
    name = "_hfp_native_update_lock_" + digest(os.fsencode(str(root)))
    module = sys.modules.get(name)
    if module is None:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    lock = module.UpdateLock(path=_state_path(root).with_suffix(".unused"), install_root=root)
    try:
        if not lock.acquire_checkout(root):
            raise ValueError("Hermes update owns this checkout; finish it before applying the phone patch")
        yield module.checkout_lock_fds(root)
    finally:
        lock.release()


def _environment(value):
    return {"HOME": str(Path.home()), "PATH": os.environ.get("PATH", os.defpath),
            "HERMES_HOME": value["home"], "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1"}


def _ensure_idle(value, descriptors):
    command = managed_script_command(value["launcher"], Path(__file__).resolve(),
        ["--native-idle", "--home", value["home"]], env=_environment(value))
    result = subprocess.run(command, env=_environment(value), pass_fds=descriptors,
                            capture_output=True, text=True, timeout=120)
    if result.returncode or result.stdout.strip().splitlines()[-1:] != ['{"idle": true}']:
        raise ValueError("Stop the selected Hermes gateway and its profile gateways before changing core patch files")


def _images(repo, root):
    payload = _regular(Path(repo) / "setup/hermes-api-run-identity.patch").read_bytes()
    if digest(payload) != PATCH_SHA256:
        raise ValueError("Bundled Hermes patch checksum is invalid")
    original = {name: _git(root, "cat-file", "blob", BASE + ":" + name) for name in TARGETS}
    if any(digest(content) != TARGETS[name][0] for name, content in original.items()):
        raise ValueError("Hermes patch baseline does not match the tested source")
    with tempfile.TemporaryDirectory(prefix="hfp-identity-images-") as temporary:
        destination = Path(temporary)
        _git(destination, "init", "--quiet")
        for name, content in original.items():
            (destination / name).parent.mkdir(parents=True, exist_ok=True)
            (destination / name).write_bytes(content)
        result = subprocess.run(["git", "apply", "-"], input=payload, env=_git_environment(),
                                cwd=destination, capture_output=True, timeout=30)
        if result.returncode:
            raise ValueError("Bundled Hermes patch cannot reproduce the tested source")
        patched = {name: (destination / name).read_bytes() for name in TARGETS}
    if any(digest(content) != TARGETS[name][1] for name, content in patched.items()):
        raise ValueError("Bundled Hermes patch output checksum is invalid")
    return original, patched


def _verify(repo, value, descriptors):
    with tempfile.TemporaryDirectory(prefix="hfp-patched-identity-") as temporary:
        command = managed_script_command(value["launcher"], Path(repo) / "scripts/check_hermes.py",
            ["--child", "--child-home", temporary, "--require-run-identity"], env=_environment(value))
        result = subprocess.run(command, env=_environment(value), pass_fds=descriptors,
                                stdout=sys.stderr, check=False, timeout=180)
        if result.returncode:
            raise ValueError("Hermes exact-run native verification failed; identity-dependent features must remain disabled")


def apply_and_verify(repo, value):
    """Called only during guarded cutover, after portable dependencies exist."""
    root = _safe(value["checkout"])
    with checkout_custody(root) as descriptors:
        current = plan(value["home"], value["launcher"], enable=True)
        if current["fingerprint"] != value["fingerprint"] or current["checkout"] != str(root):
            raise ValueError("Hermes source changed since patch preflight; rerun the update")
        _ensure_idle(current, descriptors)
        previous = _read(_state_path(root))
        record = {"format": 1, "checkout": str(root), "enabled": True,
                  "homes": sorted(set((previous or {}).get("homes", []) + [current["home"]])),
                  "owned": current["owned"], "patch_id": PATCH_ID, "patch_sha256": PATCH_SHA256,
                  "phase": "verifying", "fingerprint": current["fingerprint"]}
        changing = current["action"] in {"apply", "resume"}
        if changing:
            original, patched = _images(repo, root)
            record.update(owned=True, phase="applying", originals={
                name: {"content": base64.b64encode(content).decode(), "mode": stat.S_IMODE((root / name).stat().st_mode)}
                for name, content in original.items()})
            _write(_state_path(root), record)
            for name, content in patched.items():
                # A retry accepts only the exact original or exact patched bytes.
                if digest(_regular(root / name).read_bytes()) not in TARGETS[name]:
                    raise ValueError("Hermes patch target changed during cutover")
                _atomic(root / name, content, record["originals"][name]["mode"])
            current["fingerprint"] = _fingerprint(root)
        elif previous and previous.get("owned") and current["owned"]:
            record["originals"] = previous.get("originals")
        record.update(phase="verifying", fingerprint=current["fingerprint"])
        _write(_state_path(root), record)
        try:
            _verify(repo, current, descriptors)
            if _fingerprint(root) != current["fingerprint"]:
                raise ValueError("Hermes source changed during native patch verification")
        except BaseException:
            # Roll back only bytes we just installed, without touching user edits.
            if changing:
                for name, entry in record["originals"].items():
                    if digest(_regular(root / name).read_bytes()) == TARGETS[name][1]:
                        _atomic(root / name, base64.b64decode(entry["content"]), entry["mode"])
                fingerprint = _fingerprint(root)
                clean = all(fingerprint["files"][name] == TARGETS[name][0] for name in TARGETS)
                record.update(owned=not clean, phase="failed", fingerprint=fingerprint)
            else:
                record["phase"] = "failed"
            _write(_state_path(root), record)
            raise
        record.update(phase="verified", fingerprint=current["fingerprint"])
        _write(_state_path(root), record)
        current.update(owned=record["owned"], fingerprint=record["fingerprint"], action="verified")
        return current


def verify_current(value):
    if _fingerprint(_safe(value["checkout"])) != value["fingerprint"]:
        raise ValueError("Hermes changed after native patch verification; keep services stopped and retry")


def remove(repo, home, launcher):
    """Release this installation's opt-in; reverse only its exact owned bytes."""
    if home is None or not _remembered(_safe(home)):
        return False
    home = _safe(home)
    root = selected_checkout(home, launcher)
    path = _state_path(root)
    record = _read(path)
    if not record or not record["enabled"] or str(home) not in record["homes"]:
        return False
    if record["checkout"] != str(root):
        raise ValueError("Hermes patch removal ownership differs from the selected checkout")
    with checkout_custody(root) as descriptors:
        record = _read(path)
        if not record or str(home) not in record["homes"]:
            raise ValueError("Hermes patch ownership changed before removal")
        remaining = [item for item in record["homes"] if item != str(home)]
        if remaining:
            record["homes"] = remaining
            _write(path, record)
            return False
        if record["owned"]:
            _ensure_idle({"home": str(home), "launcher": str(launcher)}, descriptors)
            fingerprint = _fingerprint(root)
            committed = {name: digest(_git(root, "cat-file", "blob", "HEAD:" + name)) for name in TARGETS}
            # A later upstream/user commit owns its own accessor. Never reverse
            # a clean committed file merely because an old HFP record exists.
            if committed != fingerprint["files"]:
                if (any(committed[name] != TARGETS[name][0] for name in TARGETS)
                        or any(fingerprint["files"][name] not in TARGETS[name] for name in TARGETS)):
                    raise ValueError("Hermes edits overlap the owned patch; retain the ownership record for manual review")
                record["phase"] = "removing"
                _write(path, record)
                for name, entry in record["originals"].items():
                    current = digest(_regular(root / name).read_bytes())
                    if current not in TARGETS[name]:
                        raise ValueError("Hermes patch target changed during removal")
                    if current != TARGETS[name][0]:
                        _atomic(root / name, base64.b64decode(entry["content"]), entry["mode"])
        record.update(enabled=False, owned=False, phase="removed", homes=[])
        _write(path, record)
        return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--hermes", default="hermes")
    parser.add_argument("--enable", action="store_true")
    parser.add_argument("--native-idle", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.native_idle:
        from gateway.status import live_gateway_pid_for_home
        home = args.home.resolve()
        tree = home.parent.parent if home.parent.name == "profiles" else home
        profiles = tree / "profiles"
        homes = {home, tree}
        if profiles.is_dir():
            homes.update(path for path in profiles.iterdir() if (path / "config.yaml").is_file())
        if any(live_gateway_pid_for_home(path) is not None for path in homes):
            raise ValueError("Hermes gateway is running")
        print(json.dumps({"idle": True}))
    else:
        print(json.dumps(plan(args.home, args.hermes, enable=args.enable)))


if __name__ == "__main__":
    main()
