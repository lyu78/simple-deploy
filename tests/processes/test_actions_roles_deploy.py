"""Проверки выбора JSON-архивов, установки файлов и порядка full/app-only deploy."""

from contextlib import ExitStack
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools-ci"))
sys.path.insert(0, str(ROOT / "tools-ci" / "builder"))

from src.build_actions_roles import create_actions_roles_archives  # noqa: E402
from simple_deploy.application.requests import DeployRequest  # noqa: E402
from simple_deploy.core.commands import CommandResult  # noqa: E402
from simple_deploy.core.env import to_git_bash_path  # noqa: E402
from simple_deploy.processes.app_deploy import actions_roles_install_command  # noqa: E402
from simple_deploy.processes.deploy import deploy  # noqa: E402
from simple_deploy.release.actions_roles import (  # noqa: E402
    ROLE_FILES,
    SOURCE_FIXTURES_DIR,
    actions_roles_release_path,
    resolve_actions_roles_artifact,
)
from simple_deploy.release.artifacts import Artifact  # noqa: E402
from simple_deploy.release.manifest import (  # noqa: E402
    build_release_manifest,
    write_release_manifest_file,
)


@pytest.fixture
def release_case(tmp_path):
    """Готовит настоящий release bundle с тремя парами JSON без серверных операций."""
    source = tmp_path / "source"
    fixtures = source / SOURCE_FIXTURES_DIR
    fixtures.mkdir(parents=True)
    for filename in ("action.json", *ROLE_FILES.values()):
        (fixtures / filename).write_text(
            json.dumps([{"fields": {"name": filename}}]), encoding="utf-8"
        )
    release = tmp_path / "1.2.3"
    metadata = create_actions_roles_archives(source, release, "1.2.3")
    repo = {"branch": "dev", "commit_sha": "abc123"}
    manifest = build_release_manifest(
        "1.2.3", repo, repo, {"actions_roles": metadata}
    )
    write_release_manifest_file(release, manifest)
    env = {
        "APP_VM_USER": "deploy",
        "APP_VM_HOST": "app.example.local",
        "APP_WORKDIR": "/opt/example",
        "APP_MANAGE_PY_PATH": "code/manage.py",
        "APP_VENV_ACTIVATE_PATH": "/opt/example/venv/bin/activate",
        "REMOTE_TMP_ROOT": "/tmp/releases",
        "DEV_DOMAIN": "dev.example.local",
    }
    return release, manifest, env


@pytest.mark.parametrize("contour", list(ROLE_FILES))
def test_resolver_selects_only_the_requested_pair(release_case, contour):
    """Каждый контур выбирает собственный архив с неизменёнными именами JSON."""
    release, _, env = release_case
    artifact = resolve_actions_roles_artifact(env, "1.2.3", release, contour)
    assert artifact.filenames == ("action.json", ROLE_FILES[contour])
    assert (
        artifact.local_path.name == f"actions_roles_{contour}_r_1.2.3.tar.gz"
    )
    assert artifact.extract_path == "/opt/example/fixtures/app_users/short"


@pytest.mark.parametrize(
    "change",
    [
        "missing",
        "wrong_contour",
        "wrong_name",
        "scope",
        "files",
        "checksum",
        "version",
    ],
)
def test_invalid_declared_artifact_fails_locally(release_case, change):
    """Объявленный пакет нельзя пропустить или заменить пакетом другого контура."""
    release, manifest, env = release_case
    group = manifest["artifacts"]["actions_roles"]
    entry = group["contours"]["test"]
    if change == "missing":
        (release / entry["archive"]).unlink()
    elif change == "wrong_contour":
        entry["contour"] = "prod"
    elif change == "wrong_name":
        entry["archive"] = "../outside.tar.gz"
    elif change == "scope":
        group["scope"] = "shared"
    elif change == "files":
        entry["files"] = {"action.json": "unknown"}
    elif change == "checksum":
        entry["sha256"] = "bad"
    else:
        manifest["build_version"] = "another-release"
    write_release_manifest_file(release, manifest)
    with pytest.raises(RuntimeError):
        resolve_actions_roles_artifact(env, "1.2.3", release, "test")


@pytest.mark.parametrize(
    "member_name,member_type",
    [
        ("../action.json", tarfile.REGTYPE),
        ("fixtures/action.json", tarfile.REGTYPE),
        ("action.json", tarfile.SYMTYPE),
        ("role_local.json", tarfile.REGTYPE),
    ],
)
def test_archive_layout_is_validated_even_with_matching_archive_hash(
    release_case, member_name, member_type
):
    """Вложенные пути, ссылки и неправильные файлы не проходят локальную проверку."""
    release, manifest, env = release_case
    entry = manifest["artifacts"]["actions_roles"]["contours"]["test"]
    path = release / entry["archive"]
    with tarfile.open(path, "w:gz") as archive:
        for filename, kind in (
            (member_name, member_type),
            ("role_test_codm.json", tarfile.REGTYPE),
        ):
            info = tarfile.TarInfo(filename)
            info.type = kind
            info.size = 2 if kind == tarfile.REGTYPE else 0
            info.linkname = "outside" if kind == tarfile.SYMTYPE else ""
            archive.addfile(info, io.BytesIO(b"[]") if info.size else None)
    entry["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    write_release_manifest_file(release, manifest)
    with pytest.raises(RuntimeError, match="ровно два JSON"):
        resolve_actions_roles_artifact(env, "1.2.3", release, "test")


def test_json_checksum_inside_archive_is_checked(release_case):
    """Контрольные суммы JSON проверяются отдельно от SHA256 архива."""
    release, manifest, env = release_case
    manifest["artifacts"]["actions_roles"]["contours"]["dev"]["files"][
        "action.json"
    ] = "bad"
    write_release_manifest_file(release, manifest)
    with pytest.raises(RuntimeError, match="SHA256 JSON"):
        resolve_actions_roles_artifact(env, "1.2.3", release, "dev")


def test_legacy_release_without_metadata_keeps_existing_flow(tmp_path):
    """Релиз без новой секции не требует JSON и новых настроек пути."""
    assert resolve_actions_roles_artifact({}, "1.2.3", tmp_path, "dev") is None
    (tmp_path / "actions_roles_dev_r_1.2.3.tar.gz").write_bytes(b"orphan")
    with pytest.raises(RuntimeError, match="не описаны"):
        resolve_actions_roles_artifact({}, "1.2.3", tmp_path, "dev")


@pytest.mark.parametrize(
    "workdir,manage,target",
    [
        (
            "/opt/example",
            "code/manage.py",
            "/opt/example/fixtures/app_users/short",
        ),
        (
            "/opt/example/code",
            "manage.py",
            "/opt/example/fixtures/app_users/short",
        ),
        (
            "/different/workdir",
            "/opt/example/code/manage.py",
            "/opt/example/fixtures/app_users/short",
        ),
        (
            "/opt/example/code",
            "../code/manage.py",
            "/opt/example/fixtures/app_users/short",
        ),
    ],
)
def test_target_is_the_fixtures_directory_in_backend_root(
    workdir, manage, target
):
    """JSON направляются в fixtures корня backend по абсолютному или относительному manage.py."""
    assert (
        actions_roles_release_path(
            {"APP_WORKDIR": workdir, "APP_MANAGE_PY_PATH": manage}
        )
        == target
    )


@pytest.mark.parametrize(
    "manage", ["relative/manage.py", "/code/manage.py", "/manage.py"]
)
def test_unsafe_target_is_rejected(manage):
    """Относительный путь назначения и корень файловой системы запрещены."""
    with pytest.raises(RuntimeError, match="Небезопасный"):
        actions_roles_release_path(
            {"APP_WORKDIR": "relative", "APP_MANAGE_PY_PATH": manage}
        )


@pytest.mark.parametrize("corrupt", [False, True])
def test_real_shell_installs_only_two_files_or_rejects_changed_upload(
    release_case, tmp_path, corrupt
):
    """Настоящие tar/sha256sum сохраняют соседние файлы; плохой upload не применяется."""
    if os.name == "nt":
        git = shutil.which("git")
        candidates = (
            []
            if git is None
            else [
                Path(git).parents[level] / "bin/bash.exe" for level in (1, 2)
            ]
        )
        bash = next((path for path in candidates if path.is_file()), None)
    else:
        executable = shutil.which("bash")
        bash = Path(executable) if executable else None
    if bash is None:
        pytest.skip(
            "Для локальной проверки shell-команды нужен существующий Bash"
        )
    release, _, env = release_case
    artifact = resolve_actions_roles_artifact(env, "1.2.3", release, "test")
    backend = tmp_path / "target with spaces"
    target = backend / SOURCE_FIXTURES_DIR
    code = backend / "code"
    code.mkdir(parents=True)
    target.mkdir(parents=True)
    (code / "manage.py").write_text("code", encoding="utf-8")
    (target / "unrelated.txt").write_text("keep", encoding="utf-8")
    (target / "role_prod_codm.json").write_text(
        "keep other contour", encoding="utf-8"
    )
    for filename in artifact.filenames:
        (target / filename).write_text("old", encoding="utf-8")
    if corrupt:
        artifact.local_path.write_bytes(b"changed after upload validation")
    remote = replace(
        artifact,
        remote_archive=to_git_bash_path(artifact.local_path),
        extract_path=to_git_bash_path(target),
    )
    shell_env = os.environ.copy()
    if os.name == "nt":
        shell_env["PATH"] = (
            str(bash.parent.parent / "usr/bin")
            + os.pathsep
            + shell_env["PATH"]
        )
    result = subprocess.run(
        [
            str(bash),
            "--noprofile",
            "--norc",
            "-c",
            actions_roles_install_command(remote),
        ],
        capture_output=True,
        text=True,
        env=shell_env,
    )
    assert (result.returncode != 0) == corrupt, result.stdout + result.stderr
    assert (code / "manage.py").read_text() == "code"
    assert not (backend / "action.json").exists()
    assert (target / "unrelated.txt").read_text() == "keep"
    assert (target / "role_prod_codm.json").read_text() == "keep other contour"
    assert not (target / "fixtures").exists()
    for filename in artifact.filenames:
        if corrupt:
            assert (target / filename).read_text() == "old"
        else:
            assert isinstance(
                json.loads((target / filename).read_text()), list
            )


@pytest.mark.parametrize("app_only", [False, True])
@pytest.mark.parametrize("contour", list(ROLE_FILES))
def test_deploy_uploads_and_installs_pair_before_management(
    release_case, app_only, contour
):
    """Full и app-only доставляют выбранную пару до migrate, services и baseline."""
    release, _, env = release_case
    artifacts = [
        Artifact(
            name,
            release / (name + ".tar.gz"),
            "/tmp/" + name,
            "/opt/example/" + name,
        )
        for name in ("backend", "frontend")
    ]
    prefix = "simple_deploy.processes.deploy."
    events = []
    with ExitStack() as stack:
        for name, value in {
            "load_env": env,
            "load_runtime_config": (
                {
                    "healthcheck_enabled": False,
                    "maintenance_stub_enabled": False,
                },
                [],
            ),
            "resolve_release_dir": ("1.2.3", release),
            "resolve_artifacts": artifacts,
            "resolve_db_schema_artifact": None,
            "management_commands": [
                "python code/manage.py sync_action_role",
                "python code/manage.py migrate --fake",
            ],
        }.items():
            stack.enter_context(patch(prefix + name, return_value=value))
        for name in (
            "cleanup_db_data_update_leftovers",
            "backup_app_artifacts",
            "run_db_schema_summary",
            "run_db_maintenance",
            "send_outlook_success_email",
            "mark_contour_failed_best_effort",
        ):
            stack.enter_context(patch(prefix + name))
        upload = stack.enter_context(patch(prefix + "upload_app_artifacts"))
        install = stack.enter_context(
            patch(
                prefix + "install_actions_roles_artifact",
                side_effect=lambda *_: events.append("install-json"),
            )
        )
        stack.enter_context(
            patch(
                prefix + "unpack_app_artifact",
                side_effect=lambda _, artifact: events.append(
                    "unpack-" + artifact.name
                ),
            )
        )
        stack.enter_context(
            patch(
                prefix + "run_service_steps",
                side_effect=lambda _, __, phase: events.append(phase),
            )
        )
        stack.enter_context(
            patch(
                prefix + "ssh_command",
                side_effect=lambda *_args, **_kwargs: events.append(
                    "management"
                )
                or CommandResult(0, "", ""),
            )
        )
        stack.enter_context(
            patch(
                prefix + "mark_contour_applied",
                side_effect=lambda *_: events.append("baseline"),
            )
        )
        deploy(
            DeployRequest(
                build_version="1.2.3", contour=contour, app_only=app_only
            )
        )
    assert upload.call_args.args[1][-1].filenames == (
        "action.json",
        ROLE_FILES[contour],
    )
    install.assert_called_once()
    assert events.index("unpack-backend") < events.index("install-json")
    assert (
        events.index("install-json")
        < events.index("after_unpack")
        < events.index("management")
        < events.index("baseline")
    )


def test_missing_json_archive_stops_before_any_remote_steps(release_case):
    """Отсутствие объявленного архива обнаруживается до DB cleanup и upload."""
    release, manifest, env = release_case
    (
        release
        / manifest["artifacts"]["actions_roles"]["contours"]["dev"]["archive"]
    ).unlink()
    prefix = "simple_deploy.processes.deploy."
    with ExitStack() as stack:
        for name, value in {
            "load_env": env,
            "load_runtime_config": ({"healthcheck_enabled": False}, []),
            "resolve_release_dir": ("1.2.3", release),
            "resolve_artifacts": [],
        }.items():
            stack.enter_context(patch(prefix + name, return_value=value))
        cleanup = stack.enter_context(
            patch(prefix + "cleanup_db_data_update_leftovers")
        )
        upload = stack.enter_context(patch(prefix + "upload_app_artifacts"))
        marked = stack.enter_context(patch(prefix + "mark_contour_applied"))
        failed = stack.enter_context(
            patch(prefix + "mark_contour_failed_best_effort")
        )
        with pytest.raises(RuntimeError, match="Не найден архив"):
            deploy(DeployRequest(build_version="1.2.3"))
    cleanup.assert_not_called()
    upload.assert_not_called()
    marked.assert_not_called()
    failed.assert_called_once()
