"""Small numeric helpers used by the report. No pandas dependency."""

from __future__ import annotations

import math


def median(values: list[float | int | None]) -> float | None:
    numbers = sorted(float(value) for value in values if value is not None)
    if not numbers:
        return None
    mid = len(numbers) // 2
    if len(numbers) % 2:
        return numbers[mid]
    return (numbers[mid - 1] + numbers[mid]) / 2


def total(values: list[float | int | None]) -> float | None:
    numbers = [float(value) for value in values if value is not None]
    if not numbers:
        return None
    return float(sum(numbers))


def lift(part: float | None, rest: float | None) -> float | None:
    """Fractional difference of `part` versus `rest`. +0.25 means 25% higher."""
    if part is None or rest is None or rest == 0:
        return None
    return part / rest - 1.0


def robust_z(values: list[float]) -> list[float]:
    """Robust z-scores using median and MAD. Empty input returns an empty list."""
    if not values:
        return []
    center = median(values)
    if center is None:
        return [0.0 for _ in values]
    deviations = [abs(value - center) for value in values]
    mad = median(deviations)
    if mad is None or mad == 0:
        return [0.0 for _ in values]
    return [0.6745 * (value - center) / mad for value in values]


def finite(value: float | None, digits: int = 4) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return round(number, digits)
