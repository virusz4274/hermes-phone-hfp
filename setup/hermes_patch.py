"""Opt-in, compatibility-tested Hermes identity repair; never patch on agent startup."""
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
import time

sys.dont_write_bytecode = True
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup import management
from setup.install_hermes import managed_script_command


REPO = Path(__file__).resolve().parents[1]
PATCH_ID = "canonical-api-request-identity-v2"
PATCH_SHA256 = "d5aab9b6c0c8f51db23dead6b53e9efb672e99f1169fabab0e42d4abc702e465"
TARGETS = ("gateway/session_api_turn.py", "gateway/session_ingress.py")
# Only used to read older private receipts. No revision lookup for new repairs.
LEGACY_RECEIPTS = {
    "canonical-api-request-identity-c925e8b-v1": {
        "gateway/session_api_turn.py": (
            "463e252579b053fb9f02bb201986d502fb9c0bf432faac609ae31852aa67d034",
            "a413e8d4245446fa934d26176718e1161881595f534c78f62c293046ba2d7b27"),
        "gateway/session_ingress.py": (
            "060e9b3a65c876f1a3d4a10c3d2e4fea9251348611530bf60eebec1174ffa732",
            "4f7bb74a85afbaf4b1de117258ae4aa94a3620ae2cdc50f1ca52d724f3d13704"),
    },
    "canonical-api-request-identity-02b10d6-v1": {
        "gateway/session_api_turn.py": (
            "3beb5cc5095cdea4461e31769a126474d2b23053b6a4c5d084bb24c26b574a30",
            "bb8c151bf57539c16c89bd1beebf6534129ed9685c53d569e60cac8ee505bee5"),
        "gateway/session_ingress.py": (
            "0db6d568b92767fe4783e5f60c0d708e9b908aa12bf6ea301751f070f9be163d",
            "44feb4613d50d6c500375336b64fece0e5df0fc5122b551624922ed168885564"),
    },
}


def digest(content):
    return hashlib.sha256(content).hexdigest()


def _safe(path):
    return management.gate._safe(Path(path).expanduser().absolute())


def _regular(path):
    path = _safe(path)
    info = path.stat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) & 0o7002):
        raise ValueError("Hermes patch paths must be regular user-owned files without world write access")
    return path


def _git_environment():
    return {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            "GIT_NO_LAZY_FETCH": "1", "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}


def _git(root, *args, timeout=30):
    result = subprocess.run(["git", "-C", str(root), *args], env=_git_environment(),
                            capture_output=True, check=False, timeout=timeout)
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
        if (not isinstance(value, dict) or type(value.get("format")) is not int or value.get("format") not in (1, 2)
                or type(value.get("enabled")) is not bool or type(value.get("owned")) is not bool
                or not isinstance(value.get("homes"), list)
                or any(not isinstance(home, str) for home in value["homes"])
                or not isinstance(value.get("checkout"), str)):
            raise ValueError
    except (ValueError, UnicodeError):
        raise ValueError("Invalid Hermes patch ownership record; inspect it before retrying") from None
    if value["owned"]:
        try:
            if value["format"] == 1:
                value["targets"] = LEGACY_RECEIPTS[value["patch_id"]]
            elif value["patch_id"] != PATCH_ID:
                raise ValueError
            if (value.get("patch_sha256") != PATCH_SHA256
                    or not isinstance(value["originals"], dict)
                    or set(value["originals"]) != set(TARGETS)
                    or not isinstance(value["targets"], dict) or set(value["targets"]) != set(TARGETS)):
                raise ValueError
            for name, entry in value["originals"].items():
                before, after = value["targets"][name]
                if (digest(base64.b64decode(entry["content"], validate=True)) != before
                        or not isinstance(after, str) or len(after) != 64 or len(bytes.fromhex(after)) != 32
                        or before == after or type(entry["mode"]) is not int or not 0 <= entry["mode"] <= 0o777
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
    data = (json.dumps(value, sort_keys=True) + "\n").encode()
    if len(data) > 1024 * 1024:
        raise ValueError("The Hermes ownership backup exceeds the supported size. Check the selected source.")
    management.gate._directory(_directory())
    _atomic(path, data)


def _remembered(home):
    directory = _directory()
    if not directory.exists():
        return False
    return any(record["enabled"] and str(home) in record["homes"]
               for path in directory.glob("*.json") if (record := _read(path)))


def patch_status(home):
    """Compare the last verified checkout locally without invoking a launcher."""
    disabled = {"state": "not-enabled", "next_action": None}
    if home is None:
        return disabled
    try:
        deadline = time.monotonic() + 0.4
        home = str(_safe(home))
        record = None
        for path in _directory().glob("*.json"):
            if time.monotonic() >= deadline:
                raise TimeoutError
            candidate = _read(path)
            if candidate and candidate["enabled"] and home in candidate["homes"]:
                if record or _state_path(candidate["checkout"]) != path:
                    raise ValueError("Ambiguous Hermes home")
                record = candidate
        if not record:
            return disabled
        root = _safe(record["checkout"])
        files = {}
        for name in TARGETS:
            path = _regular(root / name)
            if path.stat().st_size > 1024 * 1024 or time.monotonic() >= deadline:
                raise ValueError("Hermes identity inspection budget exceeded")
            files[name] = digest(path.read_bytes())
        head = _git(root, "rev-parse", "HEAD", timeout=max(0.001, deadline - time.monotonic()))
        observed = {"commit": head.decode().strip(), "files": files}
        if record.get("phase") == "verified" and observed == record.get("fingerprint"):
            return {"state": "verified", "next_action": None}
        return {"state": "drifted", "next_action":
                "Hermes identity needs verification. Run hfp-mcp update --check before updating."}
    except (ValueError, OSError, subprocess.SubprocessError):
        return {"state": "unknown", "next_action":
                "Cannot verify the Hermes identity patch. Run hfp-mcp update --check."}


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
    try:
        files = {name: digest(_regular(root / name).read_bytes()) for name in TARGETS}
    except FileNotFoundError:
        raise ValueError("This Hermes checkout lacks the required execution modules. "
                         "Check the selected checkout and report incompatible API changes.") from None
    if _git(root, "diff", "--cached", "--name-only", "--", *TARGETS).strip():
        raise ValueError("Staged Hermes edits overlap the identity patch; finish or remove those edits first")
    return {"commit": _git(root, "rev-parse", "HEAD").decode().strip(), "files": files}


def _public_accessor(content):
    """Recognize potential native APIs without executing unselected Hermes code.

    The managed probe must subsequently prove the accessor's actual authority.
    A broken native declaration must never be shadowed by our own function.
    """
    try:
        tree = ast.parse(content)
    except (SyntaxError, ValueError):
        raise ValueError("Cannot inspect Hermes execution identity. Check the selected source.") from None
    names = set()
    functions = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
            functions[node.name] = node
        elif isinstance(node, (ast.ImportFrom, ast.Import)):
            names.update(alias.asname or alias.name for alias in node.names)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(target.id for target in targets if isinstance(target, ast.Name))
    name = "current_api_request_id" if "current_api_request_id" in names else "current_api_run_id"
    if name not in names:
        return False
    if name == "current_api_run_id" and "api_execution" not in names:
        raise ValueError("Hermes run identity lacks its execution context. Check the native API.")
    fn = functions.get(name)
    if fn and not fn.decorator_list:
        args = fn.args
        if (isinstance(fn, ast.AsyncFunctionDef) or len(args.posonlyargs + args.args) > len(args.defaults)
                or None in args.kw_defaults):
            raise ValueError("Hermes identity must be synchronous and callable without arguments. "
                             "Check the native API.")
    return True


def _targets(original, patched):
    return {name: [digest(original[name]), digest(patched[name])] for name in TARGETS}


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
    commit = fingerprint["commit"]
    committed = _committed(root, commit)
    files = fingerprint["files"]
    original = {name: digest(content) for name, content in committed.items()}
    owned = False
    if _public_accessor(committed[TARGETS[0]]):
        if files != original:
            raise ValueError("Local Hermes edits overlap the native identity implementation. Review them first.")
        action = "verify-upstream"
    else:
        # Reconstruct the only acceptable result from this checkout's committed
        # bytes. Neither uncommitted edits nor a prior checkout supply a baseline.
        _, patched = _images(REPO, root, commit, committed=committed)
        targets = _targets(committed, patched)
        owned = bool(record and record["owned"] and
                     all(list(record["targets"][name]) == targets[name] for name in TARGETS))
        if files == original:
            action = "apply"
        elif all(files[name] == targets[name][1] for name in TARGETS):
            action = "verify-owned" if owned else "verify-external"
        elif (owned and record.get("phase") in {"applying", "removing", "failed"}
              and all(files[name] in targets[name] for name in TARGETS)):
            action = "resume"
        else:
            raise ValueError("Local Hermes edits overlap the identity patch. Review them before updating.")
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
            "HERMES_HOME": value["home"], "HERMES_DISABLE_LAZY_INSTALLS": "1",
            "PYTHONDONTWRITEBYTECODE": "1", "HF_HUB_OFFLINE": "1"}


def _ensure_idle(value, descriptors):
    check_routes = "action" in value  # Removal must work even with broken configuration.
    env = _environment(value)
    if check_routes:
        env.update({name: os.environ[name] for name in ("HFP_MCP_ENV_FILE", "HFP_MCP_CONFIG")
                    if name in os.environ})
    command = managed_script_command(value["launcher"], Path(__file__).resolve(),
        ["--native-idle", "--home", value["home"], *(["--check-routes"] if check_routes else [])],
        env=env)
    result = subprocess.run(command, env=env, pass_fds=descriptors,
                            capture_output=True, text=True, timeout=120)
    try:
        response = json.loads(result.stdout.strip().splitlines()[-1])
        if (result.returncode or response["idle"] is not True
                or (check_routes and type(response["classic"]) is not bool)):
            raise ValueError
    except (IndexError, KeyError, TypeError, ValueError):
        message = "Stop the selected Hermes gateway and profile gateways before changing core patch files."
        if check_routes:
            message += " Check caller routes with hfp-mcp route validate."
        raise ValueError(message) from None
    return response.get("classic", False)


def _classic_configured(home, routing):
    profile = home.name if home.parent.name == "profiles" else "default"
    return any(route and "classic" in (route.voice, route.fallback)
               and routing.endpoints[route.endpoint].profile == profile
               for route in (*routing.numbers.values(), routing.default, routing.outbound))


def _committed(root, commit):
    return {name: _git(root, "cat-file", "blob", commit + ":" + name) for name in TARGETS}


def _require_unique_context(payload, original):
    """The checksummed bundle has one hunk per file. Reject ambiguous matches."""
    sections = payload.split(b"diff --git ")[1:]
    for name, section in zip(TARGETS, sections, strict=True):
        lines = section.splitlines(keepends=True)
        if (not lines[0].startswith(b"a/" + name.encode() + b" ")
                or not lines[3].startswith(b"@@ ") or any(line.startswith(b"@@ ") for line in lines[4:])):
            raise ValueError("Unexpected Hermes identity patch layout")
        context = b"\n" + b"".join(line[1:] if line[:1] in (b" ", b"-") else line
                                  for line in lines[4:] if not line.startswith(b"+"))
        source = b"\n" + original[name]
        if source.find(context) < 0 or source.find(context) != source.rfind(context):
            raise ValueError("The identity patch does not apply cleanly. The matching Hermes code is "
                             "missing or ambiguous. Report the compatibility issue.")


def _images(repo, root, commit, *, committed=None):
    """Try only the bundled patch against pristine sources outside the checkout."""
    payload = _regular(Path(repo) / "setup/hermes-api-run-identity.patch").read_bytes()
    if digest(payload) != PATCH_SHA256:
        raise ValueError("Bundled Hermes patch checksum is invalid")
    original = committed if committed is not None else _committed(root, commit)
    _require_unique_context(payload, original)
    with tempfile.TemporaryDirectory(prefix="hfp-identity-images-") as temporary:
        destination = Path(temporary)
        for name, content in original.items():
            (destination / name).parent.mkdir(parents=True, exist_ok=True)
            (destination / name).write_bytes(content)
        result = subprocess.run(["git", "apply", "--no-index", "--no-ignore-whitespace", "--whitespace=nowarn", "-"], input=payload,
                                env=_git_environment(), cwd=destination, capture_output=True, timeout=30)
        if result.returncode:
            raise ValueError("The identity patch does not apply cleanly to this Hermes source. "
                             "Keep your files intact and report the compatibility issue.")
        patched = {name: (destination / name).read_bytes() for name in TARGETS}
    for name, content in patched.items():
        try:
            compile(content, name, "exec", dont_inherit=True)
        except (SyntaxError, ValueError):
            raise ValueError("The proposed Hermes patch failed syntax checks. No source was changed.") from None
        if content == original[name]:
            raise ValueError("Incomplete Hermes patch. No source was changed.")
    if not _public_accessor(patched[TARGETS[0]]):
        raise ValueError("The patch did not supply the Hermes identity interface.")
    return original, patched


def _verify(repo, value, descriptors, *, candidate=None):
    with tempfile.TemporaryDirectory(prefix="hfp-patched-identity-") as temporary:
        home = Path(temporary) / "profile"
        home.mkdir()
        arguments = []
        if candidate:
            staging = Path(temporary) / "candidate"
            for name, content in candidate.items():
                path = staging / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            arguments = ["--identity-candidate", str(staging)]
        arguments += ["--expected-checkout", value["checkout"]]
        command = managed_script_command(value["launcher"], Path(repo) / "scripts/check_hermes.py",
            ["--child", "--child-home", str(home), "--require-run-identity", *arguments,
             *(["--require-classic"] if value.get("require_classic") else [])], env=_environment(value))
        result = subprocess.run(command, env=_environment(value), pass_fds=descriptors,
                                stdout=sys.stderr, check=False, timeout=180)
        if result.returncode or not (home / ".hfp-identity-verified").is_file():
            raise ValueError("Hermes exact-run native verification failed. Inspect the compatibility "
                             "check before enabling identity-dependent features.")


def apply_and_verify(repo, value):
    """Called only during guarded cutover, after portable dependencies exist."""
    root = _safe(value["checkout"])
    with checkout_custody(root) as descriptors:
        current = plan(value["home"], value["launcher"], enable=True)
        if current["fingerprint"] != value["fingerprint"] or current["checkout"] != str(root):
            raise ValueError("Hermes source changed since patch preflight; rerun the update")
        current["require_classic"] = _ensure_idle(current, descriptors)
        previous = _read(_state_path(root))
        commit = current["fingerprint"]["commit"]
        native = current["action"] == "verify-upstream"
        record = {"format": 2, "checkout": str(root), "enabled": True,
                  "homes": sorted(set((previous or {}).get("homes", []) + [current["home"]])),
                  "owned": current["owned"], "patch_id": None if native else PATCH_ID,
                  "patch_sha256": None if native else PATCH_SHA256,
                  "phase": "verifying", "fingerprint": current["fingerprint"]}
        changing = current["action"] in {"apply", "resume"}
        if changing:
            original, patched = _images(repo, root, commit)
            targets = _targets(original, patched)
            # First prove the proposed Python in a disposable profile. No Hermes
            # source or custody receipt changes until the trial succeeds.
            _verify(repo, current, descriptors, candidate=patched)
            if _fingerprint(root) != current["fingerprint"]:
                raise ValueError("Hermes changed during the patch trial. Retry from a stable checkout.")
            record.update(owned=True, phase="applying", targets=targets, originals={
                name: {"content": base64.b64encode(content).decode(), "mode": stat.S_IMODE((root / name).stat().st_mode)}
                for name, content in original.items()})
            _write(_state_path(root), record)
            for name, content in patched.items():
                # A retry accepts only the exact original or exact patched bytes.
                if digest(_regular(root / name).read_bytes()) != current["fingerprint"]["files"][name]:
                    raise ValueError("Hermes patch target changed during cutover")
                _atomic(root / name, content, record["originals"][name]["mode"])
            current["fingerprint"] = _fingerprint(root)
            if (current["fingerprint"]["commit"] != commit or
                    any(current["fingerprint"]["files"][name] != targets[name][1] for name in TARGETS)):
                raise ValueError("Hermes changed during the patch write. Inspect the checkout and retry.")
        elif previous and previous.get("owned") and current["owned"]:
            record.update(originals=previous["originals"], targets=previous["targets"])
        record.update(phase="verifying", fingerprint=current["fingerprint"])
        _write(_state_path(root), record)
        try:
            _verify(repo, current, descriptors)
            if _fingerprint(root) != current["fingerprint"]:
                raise ValueError("Hermes source changed during native patch verification")
        except BaseException:
            # Roll back only bytes we just installed, without touching user edits.
            if changing and _fingerprint(root)["commit"] == commit:
                for name, entry in record["originals"].items():
                    if digest(_regular(root / name).read_bytes()) == targets[name][1]:
                        _atomic(root / name, base64.b64decode(entry["content"]), entry["mode"])
                fingerprint = _fingerprint(root)
                clean = all(fingerprint["files"][name] == targets[name][0] for name in TARGETS)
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
            targets = record["targets"]
            _ensure_idle({"home": str(home), "launcher": str(launcher)}, descriptors)
            fingerprint = _fingerprint(root)
            committed = {name: digest(_git(root, "cat-file", "blob", "HEAD:" + name)) for name in TARGETS}
            # A later upstream/user commit owns its own accessor. Never reverse
            # a clean committed file merely because an old HFP record exists.
            if committed != fingerprint["files"]:
                if (any(committed[name] != targets[name][0] for name in TARGETS)
                        or any(fingerprint["files"][name] not in targets[name] for name in TARGETS)):
                    raise ValueError("Hermes edits overlap the owned patch; retain the ownership record for manual review")
                # A receipt alone cannot authorize removing an arbitrary local
                # edit. Recreate the exact allowed delta from the current commit.
                original, patched = _images(repo, root, fingerprint["commit"])
                derived = _targets(original, patched)
                if any(list(targets[name]) != derived[name] for name in TARGETS):
                    raise ValueError("Hermes ownership backup does not match the bundled patch.")
                record["phase"] = "removing"
                _write(path, record)
                for name, entry in record["originals"].items():
                    current = digest(_regular(root / name).read_bytes())
                    if current not in targets[name]:
                        raise ValueError("Hermes patch target changed during removal")
                    if current != targets[name][0]:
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
    parser.add_argument("--check-routes", action="store_true", help=argparse.SUPPRESS)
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
        result = {"idle": True}
        if args.check_routes:
            # Read selection in the managed process. The proof runs with its own
            # disposable credentials and routes and receives only this boolean.
            from hfp_mcp.routing import RoutingConfig
            routing = RoutingConfig.load()
            result["classic"] = any(
                _classic_configured(profile, routing)
                for profile in homes if profile == home or (profile / "plugins/hfp-phone").is_dir()
            )
        print(json.dumps(result))
    else:
        print(json.dumps(plan(args.home, args.hermes, enable=args.enable)))


if __name__ == "__main__":
    main()
