"""Parameter space of an optimization (F6.1): discrete, typed, constrained, fingerprinted.

Every parameter is an ordered set of canonical text values, so a point has an exact,
hashable identity (numbers are decimal text, never floats). Numeric ranges are *ordinal*
(neighbours are adjacent values, used by the sensitivity analysis of F6.2); categorical
choices are not. Constraints are declarative (order between two numeric parameters, or a
forbidden combination), so the space, constraints included, has one fingerprint.
"""

import hashlib
import itertools
import random
from collections.abc import Iterator, Mapping
from decimal import Decimal, InvalidOperation
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from quantcore.risk.contracts import Text

SPACE_VERSION = "1"
MAX_VALUES_PER_PARAMETER = 10_000
ENUMERATION_LIMIT = 200_000
_Frozen = ConfigDict(frozen=True, extra="forbid", strict=True)

type Point = tuple[tuple[str, str], ...]


class SpaceError(ValueError):
    """The space, a point or a sampling request is invalid."""


def canonical_decimal(value: Decimal) -> str:
    """Decimal text without exponent or trailing zeros (``Decimal('1.50')`` -> ``'1.5'``)."""

    if not value.is_finite():
        raise SpaceError("parameter values are finite")
    text = format(value.normalize(), "f")
    return "0" if text in {"-0", ""} else text


def _decimal(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation as exc:
        raise SpaceError(f"'{text}' is not numeric") from exc
    if not value.is_finite():
        raise SpaceError(f"'{text}' is not finite")
    return value


class ParameterSpec(BaseModel):
    """One parameter: a name and its ordered, unique, canonical values."""

    model_config = _Frozen

    name: Text
    kind: Literal["int", "decimal", "categorical"]
    values: Annotated[tuple[Text, ...], Field(min_length=1, max_length=MAX_VALUES_PER_PARAMETER)]

    @model_validator(mode="after")
    def validate_parameter(self) -> Self:
        if len(set(self.values)) != len(self.values):
            raise ValueError("parameter values are unique")
        if self.kind == "categorical":
            return self
        numbers: list[Decimal] = []
        for text in self.values:
            number = _decimal(text)
            if self.kind == "int" and number != number.to_integral_value():
                raise ValueError("an int parameter has integer values")
            if text != canonical_decimal(number):
                raise ValueError(f"'{text}' is not canonical ('{canonical_decimal(number)}')")
            numbers.append(number)
        if numbers != sorted(numbers):
            raise ValueError("numeric values are in increasing order")
        return self

    @property
    def ordered(self) -> bool:
        return self.kind != "categorical"


def int_range(name: str, low: int, high: int, step: int = 1) -> ParameterSpec:
    if step < 1 or high < low:
        raise SpaceError("an int range needs step >= 1 and high >= low")
    return ParameterSpec(
        name=name, kind="int", values=tuple(str(v) for v in range(low, high + 1, step))
    )


def decimal_range(name: str, low: Decimal, high: Decimal, step: Decimal) -> ParameterSpec:
    if step <= 0 or high < low:
        raise SpaceError("a decimal range needs step > 0 and high >= low")
    out: list[str] = []
    value = low
    while value <= high:
        out.append(canonical_decimal(value))
        value += step
        if len(out) > MAX_VALUES_PER_PARAMETER:
            raise SpaceError("the range has too many values")
    return ParameterSpec(name=name, kind="decimal", values=tuple(out))


def choices(name: str, *values: str) -> ParameterSpec:
    return ParameterSpec(name=name, kind="categorical", values=tuple(values))


class OrderConstraint(BaseModel):
    """``smaller < larger`` (or ``<=``) between two numeric parameters."""

    model_config = _Frozen

    kind: Literal["order"] = "order"
    smaller: Text
    larger: Text
    strict: bool = True


class ForbiddenCombination(BaseModel):
    """A combination of parameter values that must never be evaluated."""

    model_config = _Frozen

    kind: Literal["forbidden"] = "forbidden"
    assignments: Annotated[tuple[tuple[Text, Text], ...], Field(min_length=1)]


type Constraint = Annotated[OrderConstraint | ForbiddenCombination, Field(discriminator="kind")]


class ParameterSpace(BaseModel):
    """Typed parameters with limits (the declared values) and constraints."""

    model_config = _Frozen

    version: Literal["1"] = "1"
    parameters: Annotated[tuple[ParameterSpec, ...], Field(min_length=1)]
    constraints: tuple[Constraint, ...] = ()

    @model_validator(mode="after")
    def validate_space(self) -> Self:
        names = [p.name for p in self.parameters]
        if names != sorted(set(names)):
            raise ValueError("parameters are sorted by name and unique")
        by_name = {p.name: p for p in self.parameters}
        for constraint in self.constraints:
            if isinstance(constraint, OrderConstraint):
                for ref in (constraint.smaller, constraint.larger):
                    spec = by_name.get(ref)
                    if spec is None or not spec.ordered:
                        raise ValueError(f"order constraint needs numeric parameters, got '{ref}'")
                if constraint.smaller == constraint.larger:
                    raise ValueError("an order constraint relates two parameters")
            else:
                for name, value in constraint.assignments:
                    spec = by_name.get(name)
                    if spec is None or value not in spec.values:
                        raise ValueError(f"forbidden combination names unknown '{name}={value}'")
                if len({n for n, _ in constraint.assignments}) != len(constraint.assignments):
                    raise ValueError("a forbidden combination assigns each parameter once")
        return self

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(p.name for p in self.parameters)

    def total_points(self) -> int:
        """Size of the product before constraints."""

        total = 1
        for spec in self.parameters:
            total *= len(spec.values)
        return total

    def free_parameters(self) -> int:
        """Parameters with more than one value (the ones the search can vary)."""

        return sum(1 for spec in self.parameters if len(spec.values) > 1)

    def fingerprint(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode()).hexdigest()

    def validate_point(self, point: Mapping[str, str]) -> None:
        """Raise ``SpaceError`` unless the point is complete, in range and constraint-clean."""

        if set(point) != set(self.names):
            raise SpaceError("a point assigns exactly the declared parameters")
        for spec in self.parameters:
            if point[spec.name] not in spec.values:
                raise SpaceError(f"{spec.name}={point[spec.name]} is outside the declared values")
        for constraint in self.constraints:
            if isinstance(constraint, OrderConstraint):
                low, high = _decimal(point[constraint.smaller]), _decimal(point[constraint.larger])
                if not (low < high if constraint.strict else low <= high):
                    raise SpaceError(
                        f"constraint violated: {constraint.smaller} "
                        f"{'<' if constraint.strict else '<='} {constraint.larger}"
                    )
            elif all(point[name] == value for name, value in constraint.assignments):
                raise SpaceError("a forbidden combination")

    def is_valid(self, point: Mapping[str, str]) -> bool:
        try:
            self.validate_point(point)
        except SpaceError:
            return False
        return True

    def as_point(self, point: Mapping[str, str]) -> Point:
        self.validate_point(point)
        return tuple((name, point[name]) for name in self.names)

    def _decode(self, index: int) -> Point:
        """Mixed-radix decode: the last parameter varies fastest (lexicographic order)."""

        out: list[tuple[str, str]] = []
        for spec in reversed(self.parameters):
            index, digit = divmod(index, len(spec.values))
            out.append((spec.name, spec.values[digit]))
        return tuple(reversed(out))

    def grid(self) -> Iterator[Point]:
        """Every valid point in a fixed lexicographic order."""

        if self.total_points() > ENUMERATION_LIMIT:
            raise SpaceError(
                f"the grid has more than {ENUMERATION_LIMIT} points before constraints"
            )
        for combo in itertools.product(*(spec.values for spec in self.parameters)):
            point = dict(zip(self.names, combo, strict=True))
            if self.is_valid(point):
                yield tuple(zip(self.names, combo, strict=True))

    def sample(self, count: int, seed: int) -> tuple[Point, ...]:
        """``count`` distinct valid points (all of them if fewer exist), seeded.

        Enumerable spaces are sampled exactly without replacement; larger ones by drawing
        distinct indices and rejecting invalid points, which gives up (an error, never a
        silent short sample) when the constraints leave too little room.
        """

        if count < 1:
            raise SpaceError("a sample has at least one point")
        rng = random.Random(seed)
        total = self.total_points()
        if total <= ENUMERATION_LIMIT:
            valid = list(self.grid())
            if count >= len(valid):
                return tuple(rng.sample(valid, len(valid)))
            return tuple(rng.sample(valid, count))
        seen: set[int] = set()
        chosen: list[Point] = []
        attempts = 0
        while len(chosen) < count:
            attempts += 1
            if attempts > 100 * count + 10_000:
                raise SpaceError("the constraints leave too few valid points to sample")
            index = rng.randrange(total)
            if index in seen:
                continue
            seen.add(index)
            point = self._decode(index)
            if self.is_valid(dict(point)):
                chosen.append(point)
        return tuple(chosen)
