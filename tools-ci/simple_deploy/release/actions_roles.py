"""Контракт контурных JSON actions/roles и проверка готового release archive.

Источник содержимого deploy — manifest и файлы выбранного релиза. Модуль
только читает локальные данные и вычисляет пути; baseline и сервер не меняет.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import tarfile

from simple_deploy.core.env import require_value
from simple_deploy.core.job_logging import job_log
from simple_deploy.release.artifacts import Artifact
from simple_deploy.release.manifest import load_release_manifest


SOURCE_FIXTURES_DIR = Path("fixtures/app_users/short")
ROLE_FILES = {
    "dev": "role_local.json",
    "test": "role_test_codm.json",
    "prod": "role_prod_codm.json",
}


@dataclass
class ActionsRolesArtifact(Artifact):
    """Проверенный архив с двумя JSON для установки без очистки каталога."""

    filenames: tuple[str, str]
    sha256: str


def actions_roles_filenames(contour: str) -> tuple[str, str]:
    """Возвращает единственную допустимую пару имён JSON для контура."""
    if contour not in ROLE_FILES:
        raise RuntimeError(f"Неизвестный контур actions/roles: {contour}")
    return "action.json", ROLE_FILES[contour]


def actions_roles_archive_name(build_version: str, contour: str) -> str:
    """Строит имя архива без возможности выхода из release directory."""
    actions_roles_filenames(contour)
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", build_version)
        or ".." in build_version
    ):
        raise RuntimeError(
            f"Некорректная версия actions/roles: {build_version!r}"
        )
    return f"actions_roles_{contour}_r_{build_version}.tar.gz"


def _reject_json_constant(value: str) -> None:
    """Отклоняет NaN/Infinity, которые не поддерживаются JSON-потребителем."""
    raise ValueError(f"Недопустимая JSON-константа: {value}")


def validate_fixture_json(data: bytes, filename: str) -> None:
    """Проверяет UTF-8 JSON-массив фикстуры до упаковки или размещения."""
    try:
        value = json.loads(
            data.decode("utf-8"), parse_constant=_reject_json_constant
        )
    except (UnicodeError, ValueError) as exc:
        raise RuntimeError(
            f"Некорректный JSON actions/roles: {filename}"
        ) from exc
    if not isinstance(value, list):
        raise RuntimeError(f"Ожидался JSON-массив actions/roles: {filename}")


def read_source_fixtures(source_repo: Path) -> dict[str, bytes]:
    """Читает все четыре исходных JSON один раз, не изменяя source repo."""
    snapshot = {}
    for filename in ("action.json", *ROLE_FILES.values()):
        path = source_repo / SOURCE_FIXTURES_DIR / filename
        if not path.is_file():
            raise RuntimeError(f"Не найден JSON actions/roles: {path}")
        data = path.read_bytes()
        validate_fixture_json(data, filename)
        snapshot[filename] = data
    return snapshot


def actions_roles_release_path(env: dict[str, str]) -> str:
    """Находит fixtures/app_users/short в корне backend по manage.py.

    Относительный APP_MANAGE_PY_PATH разрешается относительно APP_WORKDIR.
    Корень backend — родитель каталога кода; корень файловой системы запрещён.
    Возвращается абсолютный Linux-путь. Каталог должен существовать на сервере.
    """
    manage_py = PurePosixPath(require_value(env, "APP_MANAGE_PY_PATH"))
    if not manage_py.is_absolute():
        manage_py = (
            PurePosixPath(require_value(env, "APP_WORKDIR")) / manage_py
        )
    code_dir = PurePosixPath(posixpath.normpath(str(manage_py))).parent
    target = str(code_dir.parent)
    if not code_dir.is_absolute() or target in {"", ".", "/", "//"}:
        raise RuntimeError(f"Небезопасный каталог actions/roles: {target}")
    return str(code_dir.parent / SOURCE_FIXTURES_DIR.as_posix())


def resolve_actions_roles_artifact(
    env: dict[str, str], build_version: str, release_dir: Path, contour: str
) -> ActionsRolesArtifact | None:
    """Проверяет manifest, контур, SHA256 и ровно два JSON до remote side effects.

    Старый релиз без секции actions_roles и её архивов сохраняет прежний deploy.
    Объявленная секция делает архив выбранного контура обязательным.
    """
    filenames = actions_roles_filenames(contour)
    manifest = load_release_manifest(release_dir)
    artifacts = (manifest or {}).get("artifacts", {})
    if not isinstance(artifacts, dict):
        raise RuntimeError("Некорректный список artifacts в manifest")
    if "actions_roles" not in artifacts:
        if any(release_dir.glob("actions_roles_*.tar.gz")):
            raise RuntimeError("Архивы actions/roles не описаны в manifest")
        job_log("SKIP actions/roles: старый релиз без контурных JSON-архивов")
        return None

    group = artifacts["actions_roles"]
    if not isinstance(group, dict) or group.get("scope") != "contour_specific":
        raise RuntimeError("Некорректный scope actions/roles в manifest")
    if manifest.get("build_version") != build_version:
        raise RuntimeError(
            "Версия actions/roles manifest не совпадает с релизом"
        )
    contours = group.get("contours")
    entry = contours.get(contour) if isinstance(contours, dict) else None
    if not isinstance(entry, dict) or entry.get("contour") != contour:
        raise RuntimeError(
            f"В manifest нет actions/roles для контура {contour}"
        )
    archive_name = actions_roles_archive_name(build_version, contour)
    if entry.get("archive") != archive_name:
        raise RuntimeError(
            f"Неверный архив actions/roles для контура {contour}"
        )
    file_hashes = entry.get("files")
    if not isinstance(file_hashes, dict) or set(file_hashes) != set(filenames):
        raise RuntimeError(
            f"Неверный состав actions/roles в manifest: {contour}"
        )
    archive_path = release_dir / archive_name
    if not archive_path.is_file():
        raise RuntimeError(f"Не найден архив actions/roles: {archive_path}")
    checksum = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    if entry.get("sha256") != checksum:
        raise RuntimeError(
            f"Не совпадает SHA256 actions/roles: {archive_name}"
        )
    try:
        with tarfile.open(archive_path, "r:gz") as archive:
            members = archive.getmembers()
            if sorted(member.name for member in members) != sorted(
                filenames
            ) or any(not member.isfile() for member in members):
                raise RuntimeError(
                    f"В архиве должны быть ровно два JSON: {archive_name}"
                )
            for member in members:
                with archive.extractfile(member) as file:
                    data = file.read()
                validate_fixture_json(data, member.name)
                if (
                    hashlib.sha256(data).hexdigest()
                    != file_hashes[member.name]
                ):
                    raise RuntimeError(
                        f"Не совпадает SHA256 JSON: {member.name}"
                    )
    except (tarfile.TarError, OSError) as exc:
        raise RuntimeError(
            f"Повреждён архив actions/roles: {archive_name}"
        ) from exc
    remote_dir = (
        f"{require_value(env, 'REMOTE_TMP_ROOT').rstrip('/')}/{build_version}"
    )
    artifact = ActionsRolesArtifact(
        name="actions_roles",
        local_path=archive_path,
        remote_archive=f"{remote_dir}/actions_roles_{contour}.tar.gz",
        extract_path=actions_roles_release_path(env),
        filenames=filenames,
        sha256=checksum,
    )
    job_log(
        f"RESOLVE actions/roles {contour}: {archive_name} -> {artifact.extract_path}"
    )
    return artifact
