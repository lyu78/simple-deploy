"""Функции deploy для application artifacts в Windows runner-е."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from simple_deploy.core.commands import run_or_raise
from simple_deploy.core.env import require_value
from simple_deploy.core.job_logging import job_log
from simple_deploy.core.ssh import scp_file, sh_quote, ssh_command
from simple_deploy.release.artifacts import Artifact
from simple_deploy.release.actions_roles import ActionsRolesArtifact


def management_commands(env: dict[str, str], runtime: dict) -> list[str]:
    """Возвращает runtime-команды или sync, fake-миграцию и кэш Gunicorn."""
    configured = runtime.get("management_commands", [])
    if configured:
        return configured
    manage_py = require_value(env, "APP_MANAGE_PY_PATH")
    gunicorn_conf = PurePosixPath(manage_py).with_name("gunicorn.conf.py")
    return [
        f"python {sh_quote(manage_py)} sync_action_role",
        f"python {sh_quote(manage_py)} migrate --fake",
        f"python -m py_compile {sh_quote(gunicorn_conf)}",
    ]


def remote_clean_unpack_command(artifact: Artifact) -> str:
    """Собирает удаленную команду очистки и распаковки artifact-а."""
    target = artifact.extract_path.rstrip("/")
    if target in {"", "/"}:
        raise RuntimeError(
            f"Unsafe extract path for {artifact.name}: {artifact.extract_path}"
        )
    return (
        "set -e; "
        f"target={sh_quote(target)}; "
        f"archive={sh_quote(artifact.remote_archive)}; "
        'case "$target" in ""|"/") '
        'echo "unsafe extract path: $target"; exit 20;; esac; '
        'test -d "$target"; '
        'find "$target" -mindepth 1 -maxdepth 1 ! -name ".env" '
        "-exec rm -rf -- {} +; "
        'tar -xzf "$archive" -C "$target" --strip-components=1'
    )


def upload_app_artifacts(
    env: dict[str, str], artifacts: list[Artifact], remote_dir: str
) -> None:
    """Создает release-каталог и загружает application artifacts."""
    app_user = require_value(env, "APP_VM_USER")
    app_host = require_value(env, "APP_VM_HOST")
    job_log(f"RUN create remote release dir: {remote_dir}")
    run_or_raise(
        "create remote release dir",
        ssh_command(
            env, app_user, app_host, f"mkdir -p {sh_quote(remote_dir)}", "APP"
        ),
    )
    for artifact in artifacts:
        job_log(
            f"RUN upload {artifact.name}: "
            f"{artifact.local_path} -> {artifact.remote_archive}"
        )
        run_or_raise(
            f"upload {artifact.name}",
            scp_file(
                env,
                artifact.local_path,
                app_user,
                app_host,
                artifact.remote_archive,
            ),
        )


def backup_app_artifacts(
    env: dict[str, str],
    runtime: dict,
    build_version: str,
    artifacts: list[Artifact],
) -> None:
    """Создает tar.gz backup application-каталогов перед распаковкой."""
    if not runtime.get("backup_enabled", False):
        return

    app_user = require_value(env, "APP_VM_USER")
    app_host = require_value(env, "APP_VM_HOST")
    backup_base = env.get(
        "BACKUP_ROOT_BASE", "/tmp/simple-deploy-backups"
    ).rstrip("/")
    backup_root = f"{backup_base}/{build_version}"
    job_log(f"RUN create backup root: {backup_root}")
    run_or_raise(
        "create backup root",
        ssh_command(
            env, app_user, app_host, f"mkdir -p {sh_quote(backup_root)}", "APP"
        ),
    )
    for artifact in artifacts:
        extract_path = artifact.extract_path.rstrip("/")
        backup_parent = str(PurePosixPath(extract_path).parent)
        backup_name = PurePosixPath(extract_path).name
        backup_archive = f"{backup_root}/{artifact.name}.tar.gz"
        command = (
            f"test -d {sh_quote(artifact.extract_path)} && "
            f"tar -czf {sh_quote(backup_archive)} "
            f"-C {sh_quote(backup_parent)} {sh_quote(backup_name)}"
        )
        job_log(f"RUN backup {artifact.name}: {artifact.extract_path}")
        run_or_raise(
            f"backup {artifact.name}",
            ssh_command(env, app_user, app_host, command, "APP", timeout=120),
        )


def unpack_app_artifact(env: dict[str, str], artifact: Artifact) -> None:
    """Распаковывает один application artifact на APP VM."""
    command = remote_clean_unpack_command(artifact)
    job_log(
        f"RUN unpack {artifact.name}: "
        f"{artifact.remote_archive} -> {artifact.extract_path}"
    )
    run_or_raise(
        f"unpack {artifact.name}",
        ssh_command(
            env,
            require_value(env, "APP_VM_USER"),
            require_value(env, "APP_VM_HOST"),
            command,
            "APP",
            timeout=120,
        ),
    )


def actions_roles_install_command(artifact: ActionsRolesArtifact) -> str:
    """Устанавливает два проверенных JSON в существующий каталог fixtures.

    Каталог назначения не создаётся и сохраняется. Проверка SHA256 предшествует
    распаковке; файлы уже проверены локальным resolver-ом. Baseline не меняется.
    Локаль sha256sum фиксируется в C для стабильного ответа OK в логе.
    """
    target = sh_quote(artifact.extract_path)
    archive = sh_quote(artifact.remote_archive)
    filenames = " ".join(sh_quote(name) for name in artifact.filenames)
    checks = " ".join(
        f"test -f {sh_quote(str(PurePosixPath(artifact.extract_path) / name))}; "
        f"test -r {sh_quote(str(PurePosixPath(artifact.extract_path) / name))};"
        for name in artifact.filenames
    )
    return (
        "set -e; "
        f"test -d {target}; test -w {target}; test -x {target}; "
        f"printf '%s  %s\\n' {sh_quote(artifact.sha256)} {archive} | LC_ALL=C sha256sum -c -; "
        f"tar -xzf {archive} --no-same-owner --no-same-permissions "
        f"-C {target} -- {filenames}; "
        f"{checks}"
    )


def install_actions_roles_artifact(
    env: dict[str, str], artifact: ActionsRolesArtifact
) -> None:
    """Размещает JSON выбранного релиза до Django management-команд."""
    job_log(f"RUN install actions/roles: {artifact.extract_path}")
    run_or_raise(
        "install actions/roles",
        ssh_command(
            env,
            require_value(env, "APP_VM_USER"),
            require_value(env, "APP_VM_HOST"),
            actions_roles_install_command(artifact),
            "APP",
            timeout=120,
        ),
    )


def run_service_steps(env: dict[str, str], runtime: dict, phase: str) -> None:
    """Выполняет service steps заданной фазы на APP VM."""
    steps = []
    for step in runtime.get("service_steps", []):
        if step.get("phase", "after_migrate") == phase:
            steps.append(step)
    if not steps:
        job_log(f"SKIP service steps {phase}: empty")
        return
    for step in steps:
        label = step.get("name") or step["command"]
        command = step["command"]
        job_log(f"RUN service {phase}: {label}")
        result = ssh_command(
            env,
            require_value(env, "APP_VM_USER"),
            require_value(env, "APP_VM_HOST"),
            command,
            "APP",
            timeout=120,
        )
        run_or_raise(f"service {phase}: {label}", result)


def deploy_summary_lines(
    build_version: str, release_dir: Path, artifacts: list[Artifact]
) -> list[str]:
    """Формирует строки summary после deploy application artifacts."""
    lines = [
        f"build_version: {build_version}",
        f"release_dir: {release_dir}",
    ]
    for artifact in artifacts:
        lines.append(
            f"{artifact.name}: "
            f"{artifact.local_path} -> {artifact.extract_path}"
        )
    return lines


__all__ = [
    "management_commands",
    "remote_clean_unpack_command",
    "upload_app_artifacts",
    "backup_app_artifacts",
    "unpack_app_artifact",
    "actions_roles_install_command",
    "install_actions_roles_artifact",
    "run_service_steps",
    "deploy_summary_lines",
]
