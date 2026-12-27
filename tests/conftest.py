"""Ortak test fixture'ları.

`_dev_db_must_stay_untouched`: oturum başında ve sonunda ecommerce_dev.db'nin
SHA-256 özetini karşılaştırır; dosya değiştiyse oturum hata verir.
"""

import hashlib
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEV_DB = PROJECT_ROOT / "ecommerce_dev.db"


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.fixture(scope="session")
def dev_db_path() -> Path:
    """Geliştirme veritabanının yolu."""
    if not DEV_DB.exists():
        pytest.skip("ecommerce_dev.db not found")
    return DEV_DB


@pytest.fixture(scope="session", autouse=True)
def _dev_db_must_stay_untouched():
    if not DEV_DB.exists():
        yield
        return
    before = sha256_of(DEV_DB)
    yield
    after = sha256_of(DEV_DB)
    assert before == after, "ecommerce_dev.db was MODIFIED during the test session!"
