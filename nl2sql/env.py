""".env biçimindeki dosyaları okuma.

Yalnızca `AD=değer` satırlarını okur; boş satırlar ve `#` ile başlayanlar atlanır.
`load_dotenv` zaten tanımlı ortam değişkenlerinin üzerine yazmaz.
"""

from __future__ import annotations

import os
from pathlib import Path


def read_env_file(path: str | Path) -> dict[str, str]:
    """Dosyadaki değişkenleri sözlük olarak döndürür; dosya yoksa boş sözlük."""
    path = Path(path)
    if not path.is_file():
        return {}
    values = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export "):]
        name, value = line.split("=", 1)
        name, value = name.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if name:
            values[name] = value
    return values


def load_dotenv(path: str | Path = ".env") -> list[str]:
    """Değişkenleri ortama yükler; yüklenen değişken adlarını döndürür (değerleri değil)."""
    loaded = []
    for name, value in read_env_file(path).items():
        if name not in os.environ:
            os.environ[name] = value
            loaded.append(name)
    return loaded
