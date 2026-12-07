"""Упаковывает снимок source JSON в три контурных архива release bundle."""

import hashlib
import io
from pathlib import Path
import tarfile

from simple_deploy.release.actions_roles import (
    ROLE_FILES,
    actions_roles_archive_name,
    actions_roles_filenames,
    read_source_fixtures,
)


def create_actions_roles_archives(
    source_repo: Path, release_dir: Path, build_version: str
) -> dict[str, object]:
    """Создаёт три архива по два JSON и возвращает metadata для manifest.

    Все исходные файлы читаются и проверяются до записи архивов. В tar попадают
    именно прочитанные байты с исходными именами; baseline не меняется.
    """
    snapshot = read_source_fixtures(source_repo)
    archive_names = {
        contour: actions_roles_archive_name(build_version, contour)
        for contour in ROLE_FILES
    }
    release_dir.mkdir(parents=True, exist_ok=True)
    contours = {}
    for contour, archive_name in archive_names.items():
        archive_path = release_dir / archive_name
        filenames = actions_roles_filenames(contour)
        with tarfile.open(archive_path, "w:gz") as archive:
            for filename in filenames:
                data = snapshot[filename]
                member = tarfile.TarInfo(filename)
                member.size = len(data)
                member.mode = 0o644
                archive.addfile(member, io.BytesIO(data))
        contours[contour] = {
            "contour": contour,
            "archive": archive_name,
            "sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
            "files": {
                filename: hashlib.sha256(snapshot[filename]).hexdigest()
                for filename in filenames
            },
        }
        print(
            f"Создан архив actions/roles {contour}: {archive_path}", flush=True
        )
    return {"scope": "contour_specific", "contours": contours}
