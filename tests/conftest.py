import os
import tempfile
from pathlib import Path

import pytest

# Модуль app.main при импорте создаёт приложение — уводим его БД во временную папку,
# чтобы тесты не трогали рабочую data/expim.sqlite3.
os.environ.setdefault("EXPIM_DB", str(Path(tempfile.mkdtemp()) / "import.sqlite3"))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402


@pytest.fixture()
def client(tmp_path):
    """Приложение на свежей БД с данными задания."""
    with TestClient(create_app(tmp_path / "test.sqlite3")) as c:
        yield c
