"""Paket yapısı ve test altyapısı için temel testler."""

import importlib
from pathlib import Path

from tests.conftest import PROJECT_ROOT, sha256_of


def test_package_importable():
    for mod in ("nl2sql", "nl2sql.db", "nl2sql.safety", "nl2sql.llm"):
        importlib.import_module(mod)


def test_dev_db_present_and_is_sqlite(dev_db_path: Path):
    with dev_db_path.open("rb") as f:
        assert f.read(16) == b"SQLite format 3\x00"


def test_sha256_helper_detects_change(tmp_path: Path):
    """Hash yardımcısı dosya değişikliğini yakalar."""
    p = tmp_path / "x.bin"
    p.write_bytes(b"a")
    h1 = sha256_of(p)
    p.write_bytes(b"b")
    assert sha256_of(p) != h1


def _gitignore_lines() -> set[str]:
    """.gitignore satırları (yorum ve boş satırlar hariç)."""
    text = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
    return {
        ln.strip() for ln in text.splitlines() if ln.strip() and not ln.startswith("#")
    }


def test_private_files_are_gitignored():
    """Gizli ve yerel dosyalar repoya girmez."""
    lines = _gitignore_lines()
    for p in (".env", ".venv/"):
        assert p in lines, f"{p} is missing from .gitignore"


def test_env_example_not_ignored():
    assert "!.env.example" in _gitignore_lines()
