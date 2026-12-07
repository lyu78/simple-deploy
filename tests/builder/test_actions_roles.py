"""Файловые проверки трёх контурных архивов и их включения в release manifest."""

from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import sys
import tarfile
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools-ci"))
sys.path.insert(0, str(ROOT / "tools-ci" / "builder"))

from src.build_actions_roles import create_actions_roles_archives  # noqa: E402
from src.build_backend import build_backend  # noqa: E402
from simple_deploy.release.actions_roles import ROLE_FILES, SOURCE_FIXTURES_DIR  # noqa: E402
from simple_deploy.release.manifest import (  # noqa: E402
    build_release_manifest,
    manifest_from_release_bundle,
    release_bundle_from_manifest,
)
from simple_deploy.types.artifact import ArtifactKindEnum, ArtifactScopeEnum  # noqa: E402


@pytest.fixture
def source_repo(tmp_path):
    """Создаёт четыре разных JSON и посторонний файл в source fixtures."""
    repo = tmp_path / "source"
    fixtures = repo / SOURCE_FIXTURES_DIR
    fixtures.mkdir(parents=True)
    for number, filename in enumerate(("action.json", *ROLE_FILES.values())):
        data = [
            {
                "model": "app_users.fixture",
                "pk": number,
                "fields": {"name": filename},
            }
        ]
        (fixtures / filename).write_text(json.dumps(data), encoding="utf-8")
    (fixtures / "user.json.gz").write_bytes(b"unrelated")
    return repo


def test_three_archives_contain_their_original_pairs_and_checksums(
    source_repo, tmp_path
):
    """Каждый пакет содержит два файла своего контура в корне и верные SHA256."""
    release = tmp_path / "release"
    metadata = create_actions_roles_archives(source_repo, release, "1.2.3")
    assert metadata["scope"] == "contour_specific"
    assert set(metadata["contours"]) == set(ROLE_FILES)
    assert len(list(release.iterdir())) == 3
    for contour, role_filename in ROLE_FILES.items():
        entry = metadata["contours"][contour]
        archive_path = release / f"actions_roles_{contour}_r_1.2.3.tar.gz"
        assert entry["archive"] == archive_path.name
        assert entry["contour"] == contour
        assert (
            entry["sha256"]
            == hashlib.sha256(archive_path.read_bytes()).hexdigest()
        )
        with tarfile.open(archive_path, "r:gz") as archive:
            assert archive.getnames() == ["action.json", role_filename]
            for filename in archive.getnames():
                with archive.extractfile(filename) as file:
                    data = file.read()
                assert (
                    data
                    == (
                        source_repo / SOURCE_FIXTURES_DIR / filename
                    ).read_bytes()
                )
                assert (
                    entry["files"][filename]
                    == hashlib.sha256(data).hexdigest()
                )
    assert (
        len({entry["sha256"] for entry in metadata["contours"].values()}) == 3
    )


@pytest.mark.parametrize("filename", ["action.json", *ROLE_FILES.values()])
@pytest.mark.parametrize(
    "bad_data", [None, b"not JSON", b"{}", b"\xff", b"[NaN]"]
)
def test_bad_source_fails_before_any_archive_is_created(
    source_repo, tmp_path, filename, bad_data
):
    """Отсутствующий или повреждённый JSON любого контура останавливает build."""
    path = source_repo / SOURCE_FIXTURES_DIR / filename
    if bad_data is None:
        path.unlink()
    else:
        path.write_bytes(bad_data)
    release = tmp_path / "release"
    with pytest.raises(RuntimeError, match="JSON"):
        create_actions_roles_archives(source_repo, release, "1.2.3")
    assert not release.exists()


def test_unsafe_version_does_not_write_outside_release(source_repo, tmp_path):
    """Версия не может внести компоненты пути в имя архива."""
    with pytest.raises(RuntimeError, match="версия"):
        create_actions_roles_archives(
            source_repo, tmp_path / "release", "../outside"
        )
    assert not (tmp_path / "release").exists()


def test_backend_build_includes_new_archives_from_source(
    source_repo, tmp_path
):
    """Настоящий backend builder включает JSON-упаковку после source pull."""
    env = {
        "BACKEND_SOURCE_REPO_PATH": str(source_repo),
        "BACKEND_TARGET_REPO_PATH": str(tmp_path / "target"),
        "RELEASE_ROOT_WINDOWS": str(tmp_path / "releases"),
        "GIT_BASH_PATH": "unused-bash",
    }
    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, env))
        for name in (
            "check_repo",
            "git_checkout_dev",
            "git_pull",
            "git_checkout_new_branch",
            "sync_source_top_level_items",
            "git_add_commit_push",
            "git_add_commit_local",
        ):
            stack.enter_context(
                patch("src.build_backend." + name, return_value=True)
            )
        stack.enter_context(
            patch(
                "src.build_backend._create_db_migrations_archives",
                return_value={"db_data_sql_enabled": False},
            )
        )
        stack.enter_context(patch("src.build_backend.subprocess.run"))
        result = build_backend("1.2.3", "release/1.2.3")
    assert result["db_data_sql_enabled"] is False
    assert (
        len(
            list(
                (tmp_path / "releases" / "1.2.3").glob(
                    "actions_roles_*.tar.gz"
                )
            )
        )
        == 3
    )
    assert set(result["actions_roles"]["contours"]) == set(ROLE_FILES)


def test_manifest_preserves_separate_contour_specific_artifact(
    source_repo, tmp_path
):
    """Manifest и доменная модель сохраняют тип, scope и metadata JSON-архивов."""
    metadata = create_actions_roles_archives(
        source_repo, tmp_path / "release", "1.2.3"
    )
    backend = {"db_data_sql_enabled": False, "actions_roles": metadata}
    repo = {"branch": "dev", "commit_sha": "abc123"}
    manifest = build_release_manifest("1.2.3", repo, repo, backend)
    assert manifest["artifacts"]["backend_db"] == {
        "db_data_sql_enabled": False
    }
    assert manifest["artifacts"]["actions_roles"] == metadata
    assert backend["actions_roles"] is metadata
    bundle = release_bundle_from_manifest(manifest)
    artifact = next(
        a for a in bundle.artifacts if a.artifact_id == "actions_roles"
    )
    assert artifact.kind == ArtifactKindEnum.ACTIONS_ROLES
    assert artifact.scope == ArtifactScopeEnum.CONTOUR_SPECIFIC
    assert manifest_from_release_bundle(bundle) == manifest
