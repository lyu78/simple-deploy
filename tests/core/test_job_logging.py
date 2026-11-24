"""Проверки записи job log при ограниченной кодировке консоли."""

import io
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from simple_deploy.core.job_logging import job_log_output


def test_job_log_removes_bullet_and_preserves_other_unicode():
    """Кружок удаляется; остальные символы сохраняются в UTF-8 логе."""
    console_bytes = io.BytesIO()
    console = io.TextIOWrapper(console_bytes, encoding="cp1251", write_through=True)
    with tempfile.TemporaryDirectory() as tmp:
        log_path = Path(tmp) / "job.log"
        with patch.object(sys, "stdout", console):
            with job_log_output("test", log_path=log_path, announce=False):
                print("Готово ● ✓", flush=True)
        assert log_path.read_text(encoding="utf-8") == "Готово  ✓\n"
        assert b"\\u25cf" not in console_bytes.getvalue()
        assert b"\\u2713" in console_bytes.getvalue()
