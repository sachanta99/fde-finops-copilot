"""Number guard for answers: every figure must come from a step result and cite its step.

A figure matches a value at its displayed precision, allowing the usual presentations:
$58.5M / $58,547K / 58,547,000 for 58,547,000; 33.0% for 0.330 or 33.0. Years, quarters,
step ids, page numbers and small counts are not treated as figures.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

from .models import GuardIssue, StepResult

STEP_REF = re.compile(r"\[(S\d+(?:\s*,\s*S\d+)*)\]")
NOT_FIGURES = [
    re.compile(r"\[[^\]]*\]"),
    re.compile(r"\b\d{4}Q[1-4]\b"),
    re.compile(r"\bQ[1-4](?:\s*FY)?\s*\d{2,4}\b", re.I),
    re.compile(r"\bQ[1-4]\b"),
    re.compile(r"\bFY\s?\d{2,4}\b", re.I),
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),
    re.compile(r"\bpages?\s+\d+\b", re.I),
    re.compile(r"\brows?\s+\d+(?:\s*(?:-|to|and)\s*\d+)?\b", re.I),
    re.compile(r"\baccount\s+\d{3,5}\b", re.I),
    re.compile(r"\b\d{4}(?=\s*\()"),  # account numbers written like "4100 (Services revenue)"
    re.compile(r"\b[\w-]+_\d{4}Q[1-4][\w-]*\b"),  # document ids
]
FIGURE = re.compile(
    r"(?P<neg>[-−])?(?P<dollar>\$)?(?P<num>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<dec>\d+))?"
    r"\s?(?P<suffix>%|K\b|M\b|B\b|million\b|billion\b|thousand\b|bn\b|mn\b)?",
    re.I,
)
MULT = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9}
SMALL_COUNT = 31
SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")


def step_values(steps: Iterable[StepResult]) -> list[float]:
    vals: list[float] = []

    def walk(v: Any) -> None:
        if isinstance(v, bool):
            return
        if isinstance(v, int | float):
            vals.append(float(v))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list | tuple):
            for x in v:
                walk(x)

    for s in steps:
        if s.ok:
            walk(s.rows)
            walk(s.value)
    return vals


def extract(text: str) -> list[tuple[str, float, bool, float]]:
    """(text, value, is_percent, tolerance) for each figure in the text."""
    cleaned = text
    for pat in NOT_FIGURES:
        cleaned = pat.sub(" ", cleaned)
    out = []
    for m in FIGURE.finditer(cleaned):
        dec = m.group("dec") or ""
        suffix = (m.group("suffix") or "").lower()
        n = float(m.group("num").replace(",", "") + (f".{dec}" if dec else ""))
        plain = not dec and not suffix and not m.group("dollar")
        if plain and (n <= SMALL_COUNT or 1900 <= n <= 2100):
            continue
        mult = MULT.get(suffix, 1.0)
        tol = 0.5 * 10 ** -len(dec) * mult * 1.0001 + 1e-9
        out.append((m.group(0).strip(), n * mult, suffix == "%", tol))
    return out


def grounded(value: float, is_pct: bool, tol: float, values: list[float]) -> bool:
    for v in values:
        candidates = [abs(v) * 100, abs(v)] if is_pct else [abs(v)]
        if any(abs(value - c) <= tol for c in candidates):
            return True
    return False


def check_answer(text: str, steps: list[StepResult]) -> list[GuardIssue]:
    ids = {s.id for s in steps if s.ok}
    values = step_values(steps)
    issues: list[GuardIssue] = []
    for block in STEP_REF.findall(text):
        for sid in re.findall(r"S\d+", block):
            if sid not in ids:
                issues.append(GuardIssue(kind="unknown_step", detail=f"[{sid}] is not a successful step"))
    for sentence in SENTENCE.split(text):
        figs = extract(sentence)
        if not figs:
            continue
        if not STEP_REF.search(sentence):
            issues.append(
                GuardIssue(kind="uncited", detail=f"No step cited for {figs[0][0]}: {sentence.strip()[:140]}")
            )
        for t, v, pct, tol in figs:
            if not grounded(v, pct, tol, values):
                issues.append(GuardIssue(kind="ungrounded_number", detail=f"{t} is not in any step result"))
    return issues
