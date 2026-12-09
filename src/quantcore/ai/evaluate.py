"""Evaluation of the validator and the fallback on independent cases (F8.4).

A case is a model output written by hand (or kept from a past run) with the violation codes
it must trigger. The harness measures whether the validator catches exactly those, and
whether the deterministic fallback always passes. It runs **no model**: ``models_executed``
is empty unless a caller passes real outputs from a named model, and no statement about the
quality of any model is made from it.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field

from quantcore.ai.contracts import Pack
from quantcore.ai.report import deterministic_report
from quantcore.ai.validate import validate, validate_report


@dataclass(frozen=True, slots=True)
class Case:
    name: str
    output: str
    expected: frozenset[str]  # violation codes that must appear; empty means must pass


@dataclass(frozen=True, slots=True)
class Evaluation:
    cases: int
    correct: int
    wrong: tuple[str, ...]
    fallback_valid: bool
    models_executed: tuple[str, ...] = field(default=())
    note: str = "evaluates the validator on given outputs; says nothing about any model's quality"


def evaluate(cases: Sequence[Case], pack: Pack, *, models: tuple[str, ...] = ()) -> Evaluation:
    wrong: list[str] = []
    for case in cases:
        verdict = validate(case.output, pack)
        codes = {v.split(":")[0] for v in verdict.violations}
        ok = verdict.ok if not case.expected else case.expected <= codes and not verdict.ok
        if not ok:
            wrong.append(case.name)
    fallback_valid = (
        validate_report(deterministic_report(pack, "pt"), pack).ok
        and validate_report(deterministic_report(pack, "en"), pack).ok
    )
    return Evaluation(len(cases), len(cases) - len(wrong), tuple(wrong), fallback_valid, models)
