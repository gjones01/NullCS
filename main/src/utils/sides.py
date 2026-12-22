"""Canonical team-side normalisation.

CS2 emits several spellings for the two sides depending on source: the CS2CD
dataset uses ``ct``/``terrorist``, demoparser2 uses ``CT``/``TERRORIST``, and the
legacy awpy tables use ``ct``/``t``. Counting ``== "t"`` against ``terrorist``
silently produced ``enc_t_n == 0`` for every row (dead side-balance features),
so every consumer must go through :func:`normalize_side`.
"""
from __future__ import annotations

_CT = {"ct", "counter-terrorist", "counterterrorist", "counter_terrorist", "counter terrorist"}
_T = {"t", "terrorist", "terrorists", "terror"}


def normalize_side(value: object) -> str:
    """Return ``"ct"``, ``"t"`` or ``""`` for an arbitrary side spelling."""
    text = str(value or "").strip().lower()
    if text in _CT:
        return "ct"
    if text in _T:
        return "t"
    return ""
