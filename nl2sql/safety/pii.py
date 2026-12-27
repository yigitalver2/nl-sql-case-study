"""E-posta maskeleme.

Sorgu sonuçlarındaki ve cevaptaki e-posta adreslerini `***` ile değiştirir. Hangi sütundan gelirse gelsin değerin içeriğine bakar; müşteri
isimleri maskelenmez.
"""

from __future__ import annotations

import re

MASK = "***"

EMAIL_RE = re.compile(
    r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}"
)


def mask(value):
    """Metindeki ya da iç içe list/dict içindeki tüm metinlerdeki e-postaları maskeler.

    Girdi değiştirilmez; metin olmayan değerler olduğu gibi döner.
    """
    if isinstance(value, str):
        return EMAIL_RE.sub(MASK, value)
    if isinstance(value, list):
        return [mask(v) for v in value]
    if isinstance(value, dict):
        return {k: mask(v) for k, v in value.items()}
    return value
