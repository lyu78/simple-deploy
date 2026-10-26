"""Проверки версии портала при повторном использовании frontend-архивов."""

from contextlib import ExitStack
import pytest

from simple_deploy.application.requests import DeployRequest
from simple_deploy.processes.deploy import deploy
from simple_deploy.release.manifest import (
    release_frontend_version,
    write_release_manifest_file,
)


def write_reuse(root, version, source, embedded=None):
    reuse = {"source_build_version": source}
    if embedded is not None:
        reuse["embedded_build_version"] = embedded
    write_release_manifest_file(
        root / version, {"artifacts": {"frontend_reuse": reuse}}
    )


def test_regular_and_legacy_releases(tmp_path):
    assert release_frontend_version(tmp_path / "1.2.3", "1.2.3") == "1.2.3"
    write_release_manifest_file(tmp_path / "1.2.3", {"artifacts": {}})
    assert release_frontend_version(tmp_path / "1.2.3", "1.2.3") == "1.2.3"


def test_reuse_chain_and_missing_original(tmp_path):
    write_reuse(tmp_path, "1.2.3", "1.2.2")
    assert release_frontend_version(tmp_path / "1.2.3", "1.2.3") == "1.2.2"
    write_reuse(tmp_path, "1.2.2", "1.2.1")
    assert release_frontend_version(tmp_path / "1.2.3", "1.2.3") == "1.2.1"


def test_embedded_version_does_not_require_source_release(tmp_path):
    write_reuse(tmp_path, "1.2.3", "1.2.2", "1.2.1")
    assert release_frontend_version(tmp_path / "1.2.3", "1.2.3") == "1.2.1"


@pytest.mark.parametrize("source", ["../outside", "", None, "C:/outside"])
def test_invalid_source_version_is_rejected(tmp_path, source):
    write_reuse(tmp_path, "1.2.3", source)
    with pytest.raises(RuntimeError, match="Некорректная версия frontend"):
        release_frontend_version(tmp_path / "1.2.3", "1.2.3")


def test_reuse_cycle_is_rejected(tmp_path):
    write_reuse(tmp_path, "1.2.3", "1.2.2")
    write_reuse(tmp_path, "1.2.2", "1.2.3")
    with pytest.raises(RuntimeError, match="Цикл frontend_reuse"):
        release_frontend_version(tmp_path / "1.2.3", "1.2.3")


@pytest.mark.parametrize("app_only", [False, True])
@pytest.mark.parametrize("reuse", [False, True])
@pytest.mark.parametrize("wrong_version", [False, True])
def test_deploy_checks_frontend_version_and_records_release(
    tmp_path, app_only, reuse, wrong_version
):
    """Оба режима проверяют frontend, а state фиксируют для текущего релиза."""
    from unittest.mock import patch

    release_dir = tmp_path / "1.2.3"
    if reuse:
        write_reuse(tmp_path, "1.2.3", "1.2.2")
    expected = "1.2.2" if reuse else "1.2.3"
    env = {
        "APP_VM_USER": "deploy",
        "APP_VM_HOST": "app.example.local",
        "REMOTE_TMP_ROOT": "/tmp/deploy",
        "DEV_DOMAIN": "dev.example.local",
    }
    runtime = {"maintenance_stub_enabled": False, "data_sql_enabled": False}
    prefix = "simple_deploy.processes.deploy."
    with ExitStack() as stack:
        for name, value in {
            "load_env": env,
            "load_runtime_config": (runtime, []),
            "resolve_release_dir": ("1.2.3", release_dir),
            "resolve_artifacts": [],
            "management_commands": [],
        }.items():
            stack.enter_context(patch(prefix + name, return_value=value))
        for name in (
            "cleanup_db_data_update_leftovers", "require_artifact",
            "resolve_db_schema_artifact", "upload_app_artifacts",
            "backup_app_artifacts", "run_service_steps", "unpack_app_artifact",
            "run_db_schema_summary", "run_db_maintenance", "deploy_summary_lines",
            "send_outlook_success_email",
        ):
            stack.enter_context(patch(prefix + name))
        marked = stack.enter_context(patch(prefix + "mark_contour_applied"))
        failed = stack.enter_context(patch(prefix + "mark_contour_failed_best_effort"))
        log = stack.enter_context(patch(prefix + "job_log"))
        # Выполняем настоящую проверку версии с подменой только HTTP-ответа.
        module = "simple_deploy.processes.healthcheck."
        response = stack.enter_context(patch(module + "request.urlopen"))
        response.return_value.__enter__.return_value.status = 200
        stack.enter_context(patch(
            module + "read_http_text",
            return_value="0.0.0" if wrong_version else expected,
        ))
        request = DeployRequest(build_version="1.2.3", app_only=app_only)
        if wrong_version:
            with pytest.raises(RuntimeError, match="portal version check failed"):
                deploy(request)
            marked.assert_not_called()
            failed.assert_called_once()
            assert any("FAIL deploy:" in c.args[0] for c in log.call_args_list)
        else:
            deploy(request)
            marked.assert_called_once_with(request.contour, "1.2.3", release_dir)
            failed.assert_not_called()
