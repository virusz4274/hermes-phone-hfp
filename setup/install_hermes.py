#!/usr/bin/env python3
"""Install the optional phone plugin into an EXISTING Hermes home. No restart."""

import argparse
import hashlib
import json
import os
import re
import runpy
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from setup import upgrades
from setup.config_paths import environment_path, routing_path
from setup.runtime import INSTALLATION_EPOCH, has_hfp_settings, require_current_installation


def managed_script_command(launcher, script: Path, arguments, *, env):
    """Keep Hermes's complete bootstrap, then execute a source installer/check."""
    resolved = subprocess.run(
        [str(launcher), "--print-runtime-command", "--module", "stat", "--",
         str(script), *arguments],
        env=env, check=True, capture_output=True, text=True,
    )
    command = json.loads(resolved.stdout)
    if (not isinstance(command, list) or not all(isinstance(arg, str) for arg in command)
            or len(command) < 5 or command[1:3] != ["-I", "-c"]):
        raise ValueError("Unsupported managed Hermes launcher command")
    # stat is a silent stdlib module. Let the published command bootstrap and
    # lease its dependencies unchanged before running our file (runpy's own
    # command-line interface accepts module names, not filesystem paths).
    command[3] += "; sys.argv = sys.argv[1:]; runpy.run_path(sys.argv[0], run_name='__main__')"
    return command


def validate_preserved_config(home=None, *, phone_config=None, service_env=None,
                              expected_uid=None):
    """Validate an existing shared routing selection without changing any file.

    The host preflight can call this stdlib-only helper before preparing a new
    environment. Full routing/runtime validation belongs to that environment.
    """
    expected_uid = os.getuid() if expected_uid is None else expected_uid

    def existing(path, *, private=False):
        path = Path(os.path.abspath(Path(path).expanduser()))
        if any(part.is_symlink() for part in (path, *path.parents)):
            raise ValueError("--keep-config requires regular configuration paths without symlinks")
        try:
            info = path.stat()
        except OSError:
            raise ValueError("--keep-config requires existing readable configuration files") from None
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != expected_uid
                or not info.st_mode & stat.S_IRUSR
                or (private and stat.S_IMODE(info.st_mode) & 0o077)):
            raise ValueError("--keep-config requires configuration owned by the service user and private environment files")
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            raise ValueError("--keep-config requires readable UTF-8 configuration files") from None
        return path, text

    service_env = service_env or environment_path()
    files = [existing(service_env, private=True)]
    if home is not None:
        home = Path(home).expanduser()
        existing(home / "config.yaml")
        files.append(existing(home / ".env", private=True))

    def selected_path(value):
        if (not isinstance(value, (str, os.PathLike)) or not str(value)
                or any(char in str(value) for char in ("\x00", "\n", "\r"))):
            raise ValueError("--keep-config requires an explicit HFP_MCP_CONFIG path in each environment")
        selected = Path(value).expanduser()
        if not selected.is_absolute() or ".." in selected.parts:
            raise ValueError("--keep-config requires absolute routing paths without traversal")
        return selected

    selections = []
    for _, text in files:
        values = {}
        for line in text.splitlines():
            key, sep, raw = line.strip().removeprefix("export ").partition("=")
            key = key.strip()
            if not key.startswith("HFP_"):
                continue
            if not sep or not re.fullmatch(r"HFP_[A-Za-z_0-9]+", key):
                raise ValueError("--keep-config found an invalid HFP environment assignment")
            try:
                parsed = shlex.split(raw, comments=True)
            except ValueError:
                raise ValueError("--keep-config found an invalid or multiline HFP environment assignment") from None
            if len(parsed) > 1:
                raise ValueError("--keep-config found an invalid HFP environment assignment")
            value = parsed[0] if parsed else ""
            if key in values and values[key] != value:
                raise ValueError("--keep-config found conflicting HFP environment assignments")
            values[key] = value
        selections.append(selected_path(values.get("HFP_MCP_CONFIG")))
    if phone_config is not None:
        selections.append(selected_path(phone_config))
    if os.getenv("HFP_MCP_CONFIG") is not None:
        selections.append(selected_path(os.environ["HFP_MCP_CONFIG"]))
    if len(set(selections)) != 1:
        raise ValueError("--keep-config found different routing paths; reconcile them before installation")
    selected, _ = existing(selections[0])
    return selected


def configure_phone(home: Path, example: Path, *, phone_config=None, service_env=None):
    """Choose one routing file, seed it without caller grants, and connect both envs."""
    home = home.expanduser().resolve()
    if not (home / "config.yaml").is_file():
        raise ValueError("Choose an existing Hermes home")
    service_env = (
        Path(service_env or environment_path())
        .expanduser()
        .resolve()
    )
    hermes_env = home / ".env"

    def configured_path(content):
        paths = []
        for line in content.splitlines():
            key, separator, value = line.strip().removeprefix("export ").partition("=")
            if separator and key.strip() == "HFP_MCP_CONFIG":
                parsed = shlex.split(value, comments=True)
                if len(parsed) != 1:
                    raise ValueError("HFP_MCP_CONFIG must contain one path")
                paths.append(Path(parsed[0]).expanduser().resolve())
        if len(set(paths)) > 1:
            raise ValueError(
                "Conflicting HFP_MCP_CONFIG assignments; choose --phone-config explicitly"
            )
        return paths[-1] if paths else None

    contents = {
        path: path.read_text() if path.exists() else ""
        for path in (service_env, hermes_env)
    }
    configured = (
        []
        if phone_config
        else [configured_path(content) for content in contents.values()]
    )
    inherited = os.getenv("HFP_MCP_CONFIG")
    if inherited:
        configured.append(Path(inherited).expanduser().resolve())
    candidates = {path for path in configured if path}
    if phone_config is None and len(candidates) > 1:
        raise ValueError(
            "Daemon and Hermes use different routing paths; select --phone-config /absolute/path explicitly"
        )
    selected = (
        Path(phone_config).expanduser().resolve()
        if phone_config
        else (next(iter(candidates)) if candidates else routing_path())
    )
    if any(char in str(selected) for char in ("\n", "\r", "\x00")):
        raise ValueError("Invalid routing path")
    # Quoted assignment supports spaces in either environment-file format.
    value = str(selected).replace("\\", "\\\\").replace('"', '\\"')
    assignment = f'HFP_MCP_CONFIG="{value}"\n'
    if not selected.exists():
        selected.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        template = example.read_text()
        # Keep the illustrative route visible, but never authorize a sample number.
        before, route = template.split("  numbers:\n", 1)
        number_lines, after = route.split("  # No default:", 1)
        template = (
            before
            + "  numbers: {}\n  # Add your real number here using this structure:\n  # numbers:\n"
        )
        template += "".join(
            line if not line.strip() or line.lstrip().startswith("#") else "  # " + line[2:]
            for line in number_lines.splitlines(keepends=True)
        )
        template += "  # No default:" + after
        fd = os.open(selected, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            stream.write(template)
    elif not selected.is_file():
        raise ValueError("Routing path must be a file")

    backup = home / "hfp-phone-backups" / ("routing-path-" + str(time.time_ns()))
    for path, original in contents.items():
        lines = original.splitlines(keepends=True)
        updated = "".join(
            line
            for line in lines
            if line.strip().removeprefix("export ").partition("=")[0].strip()
            != "HFP_MCP_CONFIG"
        )
        if updated and not updated.endswith("\n"):
            updated += "\n"
        updated += assignment
        if updated == original:
            continue
        if path.exists():
            backup.mkdir(parents=True, exist_ok=True, mode=0o700)
            saved = backup / ("daemon.env" if path == service_env else "hermes.env")
            shutil.copy2(path, saved)
            saved.chmod(0o600)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temporary = tempfile.mkstemp(prefix=".hfp-env-", dir=path.parent)
        try:
            with os.fdopen(fd, "w") as stream:
                stream.write(updated)
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
    return selected


def identity_tools(root):
    return runpy.run_path(str(Path(root) / "src/hfp_mcp/build_identity.py"))


def validate_source(root, expected):
    tools = identity_tools(root)
    observed = tools["source_identity"](root)
    if expected is not None and any(observed.get(key) != expected.get(key)
                                    for key in ("version", "commit", "dirty", "content_digest")):
        raise ValueError("Phone plugin source differs from the prepared daemon; retry from one stable checkout")
    return observed


def daemon_identity(root, record, *, home=None):
    try:
        value = json.loads(Path(record).read_text())
    except (OSError, ValueError, UnicodeError):
        raise ValueError("Prepared daemon identity record could not be read") from None
    if not isinstance(value, dict):
        raise ValueError("Prepared daemon identity record must be a mapping")
    require_current_installation(value)
    manifest = upgrades.local_manifest(root)
    if upgrades.level_of(value, manifest) != len(manifest["steps"]):
        raise ValueError("Prepared daemon has a different migration level")
    if home is not None and value.get("hermes_home") != str(home) and not _publishing_profile(root, home, manifest):
        raise ValueError("Prepared daemon selects a different Hermes home; use one matched installation")
    raw = value.get("build_identity") if isinstance(value, dict) else None
    tools = identity_tools(root)
    normalized = tools["normalize_identity"](raw)
    if (not isinstance(raw, dict) or type(raw.get("format")) is not int or raw["format"] != 1 or not normalized["version"]
            or not normalized["content_digest"]
            or any(raw.get(key) != normalized[key] for key in ("version", "commit", "dirty", "content_digest"))):
        raise ValueError("Prepared daemon identity is missing or invalid; prepare a current daemon environment")
    return normalized


def verify_copy(original, copied, root, staged_root, tools, exclusions):
    """Reject a changed/mixed copy before associating it with source identity."""
    def signature(folder, base):
        result = {}
        for path in folder.rglob("*"):
            relative = path.relative_to(base)
            if (tools["_excluded"](relative, exclusions)
                    or relative.as_posix() == "src/hfp_mcp/" + tools["STAMP_NAME"]):
                continue
            if path.is_symlink():
                raise ValueError("Phone plugin source copy contains a symlink")
            if path.is_file():
                result[path.relative_to(folder).as_posix()] = (
                    hashlib.sha256(path.read_bytes()).hexdigest(), bool(path.stat().st_mode & 0o100))
        return result
    if signature(original, root) != signature(copied, staged_root):
        raise ValueError("Phone plugin source changed while its portable snapshot was copied")


def validate_snapshot(root, staged, expected):
    """A staged tree must still match the frozen stamp before PM sees it."""
    observed = identity_tools(root)["source_identity"](staged)
    if observed["source"] != "archive" or any(observed[key] != expected[key]
                                                for key in ("version", "commit", "dirty")):
        raise ValueError("Staged phone plugin changed after its identity was frozen; retry from stable source")
    return observed


def stage_plugin(source: Path, destination: Path, *, expected_identity=None):
    """Make a frozen portable snapshot for a future PM publication."""
    root = source.resolve().parent
    tools = identity_tools(root)
    identity = validate_source(root, expected_identity)
    metadata = tomllib.loads((root / "pyproject.toml").read_text())
    build = metadata["tool"]["hatch"]["build"]
    exclusions = build.get("exclude", [])
    def ignored(directory, names):
        relative = Path(directory).relative_to(root)
        return {name for name in names if (relative / name).as_posix() == "src/hfp_mcp/" + tools["STAMP_NAME"]
                or tools["_excluded"](relative / name, exclusions)}
    shutil.copytree(source, destination, ignore=ignored)
    verify_copy(source, destination, root, destination, tools, exclusions)
    shutil.copytree(root / "src/hfp_mcp", destination / "src/hfp_mcp", ignore=ignored)
    verify_copy(root / "src/hfp_mcp", destination / "src/hfp_mcp", root, destination, tools, exclusions)
    project = metadata["project"]
    # PM receives a static portable version and bundled frozen identity. It does
    # not need this checkout, Git, daemon extras or our custom metadata hooks.
    portable = {key: project[key] for key in (
        "name", "description", "readme", "license", "license-files", "requires-python", "dependencies",
    )}
    portable["version"] = identity["version"]
    sections = {
        "build-system": metadata["build-system"], "project": portable,
        "tool.hatch.build": {key: build[key] for key in ("ignore-vcs", "exclude") if key in build},
        "tool.hatch.build.targets.wheel": build["targets"]["wheel"],
        "tool.hatch.build.targets.wheel.force-include": {
            "src/hfp_mcp/" + tools["STAMP_NAME"]: "hfp_mcp/" + tools["STAMP_NAME"],
        },
    }
    text = "\n\n".join(
        f"[{name}]\n" + "\n".join(f"{json.dumps(key)} = {json.dumps(value)}" for key, value in values.items())
        for name, values in sections.items()
    )
    (destination / "pyproject.toml").write_text(text + "\n")
    for name in ("README.md", "LICENSE"):
        shutil.copy2(root / name, destination / name)
        if (root / name).read_bytes() != (destination / name).read_bytes():
            raise ValueError("Phone plugin packaging input changed while it was copied")
    manifest = destination / "plugin.yaml"
    if not manifest.is_file() or not (destination / "__init__.py").is_file():
        raise ValueError("Incomplete phone plugin source")
    content = manifest.read_text()
    assignment = "version: " + json.dumps(identity["version"])
    if re.search(r"^version:.*$", content, flags=re.MULTILINE):
        content = re.sub(r"^version:.*$", assignment, content, flags=re.MULTILINE)
    else:
        content = content.rstrip() + "\n" + assignment + "\n"
    manifest.write_text(content)
    frozen = tools["freeze_identity"](destination, identity, retarget=True)
    (destination / "src/hfp_mcp" / tools["STAMP_NAME"]).write_text(json.dumps(frozen, sort_keys=True) + "\n")
    validate_source(root, identity)
    validate_snapshot(root, destination, identity)
    return identity


def _publishing_profile(root, home, manifest):
    from setup import management
    state = management.read_state() or {}
    pending = state.get("upgrade") or {}
    return (state.get("repo") == str(root) and state.get("admissions_closed") is True
            and (state.get("operation") or {}).get("action") == "update"
            and pending.get("phase") == "publishing" and pending.get("target") == upgrades.receipt(manifest)
            and str(home) in pending.get("profiles", []))


def require_current_plugin(home: Path, *, prepared_daemon=False):
    """Existing plugin data needs a clean-install receipt before publication."""
    owned = [home / "hfp-phone", home / "hfp-phone-backups",
             home / "plugins/hfp-phone", home / "plugins/hfp-call-awareness"]
    owned.extend((home / "plugins").glob("hfp-phone.backup-*"))
    for pattern in ("hfp-phone-*.py", "hfp-reminder-*.py"):
        owned.extend((home / "scripts").glob(pattern))
    has_data = any(path.exists() or path.is_symlink() for path in owned)
    has_settings = has_hfp_settings(home / ".env")
    if not has_data and (not has_settings or prepared_daemon):
        # A prepared current daemon already passed the fresh-data guard. Its
        # installer pins the shared management path before publishing the plugin.
        return
    path = home / "plugins/.install-metadata.json"
    try:
        if path.is_symlink():
            raise ValueError
        metadata = json.loads(path.read_text())
        record = metadata.get("hfp-phone", {}) if isinstance(metadata, dict) else {}
        current = isinstance(record, dict) and record.get("installer") == "hfp-mcp"
    except (OSError, UnicodeError, ValueError):
        current = False
    if not current:
        raise ValueError(
            "This HFP plugin requires a clean installation. Run hfp-mcp reset --check, "
            "then reset --apply without --keep-config before installing again. "
            "Existing HFP configuration and data have not been changed."
        )
    upgrades.check_epoch(record.get("installation_epoch"), INSTALLATION_EPOCH)
    return record


def check_plugin_level(root, home, manifest, *, prepared_daemon=False):
    """Standalone publication cannot skip the operator's migration window."""
    from setup import management
    current = require_current_plugin(home, prepared_daemon=prepared_daemon)
    target = len(manifest["steps"])
    publishing = prepared_daemon and _publishing_profile(root, home, manifest)
    if current is not None and upgrades.level_of(current, manifest) != target and not publishing:
        raise ValueError("Existing plugin data needs the guarded hfp-mcp update before publication.")
    state = management.read_state() or {}
    if state.get("upgrade") and not publishing:
        raise ValueError("Finish hfp-mcp update before publishing plugins separately.")
    if not prepared_daemon and state.get("repo") == str(root) and state.get("mode") in ("enabled", "disabled"):
        if upgrades.level_of(state, manifest) != target:
            raise ValueError("Update the matched daemon before publishing this plugin.")


def publish_plugin(home: Path, staged: Path):
    """PM owns code publication and the corresponding dependency generation."""
    from pm import sync_venv
    from pm.plugin_inputs import StagedUpdate
    from pm.store import tree_digest

    destination = home / "plugins/hfp-phone"
    metadata_path = home / "plugins/.install-metadata.json"
    previous = json.loads(metadata_path.read_text()) if metadata_path.exists() else {}
    # This generated local payload is updated by this installer, not git-pulled
    # independently of the matching supporting package.
    record = {"installer": "hfp-mcp", "revision": tree_digest(staged),
              "installation_epoch": INSTALLATION_EPOCH, **upgrades.receipt(upgrades.local_manifest(staged))}
    sync_venv(explicit=True, plugins=StagedUpdate({
        "staged": str(staged), "target": str(destination),
        "old_metadata": previous, "new_metadata": {**previous, "hfp-phone": record},
        "target_digest": tree_digest(destination) if destination.exists() else None,
    }))


def select_plugin(home: Path, plugins: dict):
    from pm import sync_venv
    from pm.plugin_inputs import Selection

    sync_venv(explicit=True, plugins=Selection({
        "home": str(home), "enabled": plugins["enabled"],
        "disabled": plugins.get("disabled", []),
    }))


def install_plugin(home: Path, source: Path, *, daemon_record=None):
    import yaml

    home = home.expanduser().resolve()
    config_path = home / "config.yaml"
    if not config_path.is_file():
        raise ValueError(
            "Choose an existing Hermes home; this installer does not create profiles"
        )
    root = source.resolve().parent
    expected = daemon_identity(root, daemon_record, home=home) if daemon_record is not None else None
    check_plugin_level(root, home, upgrades.local_manifest(root), prepared_daemon=expected is not None)
    config = yaml.safe_load(config_path.read_text()) or {}
    if not isinstance(config, dict):
        raise ValueError("Hermes config must be a YAML mapping")
    plugins = config.setdefault("plugins", {})
    if not isinstance(plugins, dict):
        raise ValueError("Hermes plugins config must be a mapping")
    enabled = plugins.get("enabled", [])
    disabled = plugins.get("disabled", [])
    entries = plugins.get("entries", {})
    if (
        not isinstance(enabled, list)
        or not isinstance(disabled, list)
        or not isinstance(entries, dict)
    ):
        raise ValueError("Invalid Hermes plugin lists or entries")
    plugins["enabled"] = [
        name for name in enabled if name not in {"hfp-phone", "hfp-call-awareness"}
    ] + ["hfp-phone"]
    if "disabled" in plugins:
        plugins["disabled"] = [
            name for name in disabled if name not in {"hfp-phone", "hfp-call-awareness"}
        ]
    observed = validate_source(root, expected)
    destination = home / "plugins" / "hfp-phone"
    backup_root = home / "hfp-phone-backups" / str(time.time_ns())
    backup_root.mkdir(mode=0o700, parents=True)
    backup_root.parent.chmod(0o700)
    shutil.copy2(config_path, backup_root / "config.yaml")
    (backup_root / "config.yaml").chmod(0o600)
    # Backups are outside discovery. Leave the live target in place so PM can
    # compare-and-swap it and preserve its selection if dependency resolution fails.
    obsolete = [destination.parent / "hfp-call-awareness"]
    obsolete.extend(destination.parent.glob("hfp-phone.backup-*"))
    for old in [destination, *obsolete]:
        if old.exists():
            shutil.copytree(old, backup_root / old.name)
    with tempfile.TemporaryDirectory(prefix=".hfp-install-", dir=home) as staging:
        staged = Path(staging) / "hfp-phone"
        stage_plugin(source, staged, expected_identity=observed)
        validate_source(root, observed)
        validate_snapshot(root, staged, observed)
        publish_plugin(home, staged)
        select_plugin(home, plugins)
        # Selection writes enabled/disabled lists transactionally. Read its
        # resulting config before changing only this plugin's obsolete settings.
        current = yaml.safe_load(config_path.read_text()) or {}
        current_plugins = current.setdefault("plugins", {})
        current_entries = current_plugins.setdefault("entries", {})
        current_entries.pop("hfp-call-awareness", None)
        # Adapter settings are not part of the API plugin's configuration.
        current_entries["hfp-phone"] = {"allow_tool_override": False}
        prepared_config = Path(staging) / "config.yaml"
        prepared_config.write_text(yaml.safe_dump(current, sort_keys=False))
        prepared_config.chmod(0o600)
        prepared_config.replace(config_path)
        for old in obsolete:
            if old.exists():
                shutil.rmtree(old)

    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--home",
        required=True,
        type=Path,
        help="Existing Hermes home (default or named profile)",
    )
    parser.add_argument(
        "--hermes", default="hermes", help="Managed Hermes launcher (default: hermes on PATH)"
    )
    parser.add_argument("--python", help=argparse.SUPPRESS)
    parser.add_argument("--managed-child", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--daemon-record", type=Path, help=argparse.SUPPRESS)
    parser.add_argument(
        "--keep-config", action="store_true",
        help="Require existing consistent environment/routing files and leave their bytes unchanged",
    )
    parser.add_argument(
        "--phone-config",
        type=Path,
        help="Routing YAML path; defaults to an existing setting or ~/.config/hfp-mcp/routing.yaml",
    )
    args = parser.parse_args()
    if args.python:
        parser.error("--python is no longer supported; use --hermes with a managed Hermes launcher")
    if not (args.home.expanduser() / "config.yaml").is_file():
        parser.error("--home must name an existing Hermes profile")
    root = Path(__file__).resolve().parents[1]
    home = args.home.expanduser().resolve()
    selected = None
    if args.keep_config:
        try:
            selected = validate_preserved_config(home, phone_config=args.phone_config)
        except ValueError as exc:
            parser.error(str(exc))
    if not args.managed_child:
        launcher = str(Path(args.hermes).expanduser()) if "/" in args.hermes else args.hermes
        arguments = ["--managed-child", "--home", str(home)]
        if args.daemon_record:
            arguments.extend(["--daemon-record", str(args.daemon_record.expanduser().resolve())])
        if args.phone_config:
            arguments.extend(["--phone-config", str(args.phone_config.expanduser().resolve())])
        if args.keep_config:
            arguments.append("--keep-config")
        env = {**os.environ, "HERMES_HOME": str(home)}
        try:
            command = managed_script_command(launcher, Path(__file__).resolve(), arguments, env=env)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            parser.error(f"Managed Hermes with --print-runtime-command support is required; check --hermes ({exc})")
        subprocess.run(command, env=env, check=True)
        return
    try:
        from pm import sync_venv
        from pm.plugin_inputs import Selection, StagedUpdate
    except ImportError as exc:
        parser.error(f"Managed Hermes with plugin publication support is required: {exc}")
    print(install_plugin(home, root / "hermes_phone_plugin", daemon_record=args.daemon_record))
    print("Phone routing config:", selected if args.keep_config else configure_phone(
        home, root / "setup/phone.example.yaml", phone_config=args.phone_config,
    ))
    print(
        "Installed without restarting Hermes. Configure API/binding credentials and phone routes, then restart this profile's gateway. See docs/install.md."
    )


if __name__ == "__main__":
    main()
