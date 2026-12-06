"""Volume maths across Roon's three volume scales.

Roon outputs report volume in native units: ``number`` (often 0-100), ``db``
(negative, sometimes with positive headroom) and ``incremental`` (no value at all).
The CLI speaks percent for humans and agents, and converts at the boundary.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from .errors import UnsupportedError
from .models import Output, Volume, parse_volume, with_volume_value

PERCENT_MIN = 0
PERCENT_MAX = 100


def _number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def volume_of(output: Output) -> Volume | None:
    raw = output.get("volume")
    if isinstance(raw, dict):
        return parse_volume(raw)
    return None


def volume_percent(output: Output) -> int | None:
    volume = volume_of(output)
    if volume is None:
        return None
    return raw_to_percent(volume)


def raw_to_percent(volume: Volume) -> int | None:
    minimum = _number(volume.get("min"))
    maximum = _number(volume.get("max"))
    value = _number(volume.get("value"))
    if minimum is None or maximum is None or value is None:
        return None
    span = maximum - minimum
    if span <= 0:
        return 0 if value <= minimum else 100
    percent = round((value - minimum) / span * 100)
    return max(PERCENT_MIN, min(PERCENT_MAX, int(percent)))


def _step(volume: Volume) -> float:
    step = _number(volume.get("step"))
    return step if step and step > 0 else 0.0


def _snap(value: float, minimum: float, step: float) -> float:
    if step <= 0:
        return value
    return minimum + round((value - minimum) / step) * step


def percent_to_raw(volume: Volume, percent: float) -> float:
    minimum = _number(volume.get("min"))
    maximum = _number(volume.get("max"))
    if minimum is None or maximum is None:
        raise UnsupportedError(
            "this output does not report a volume range",
            code="volume_unsupported",
            hint="the output may use an incremental volume control; use `roonctl volume --step +1`",
        )
    span = maximum - minimum
    raw = minimum + (max(0.0, min(100.0, percent)) / 100.0) * span
    raw = _snap(raw, minimum, _step(volume))
    raw = max(minimum, min(maximum, raw))
    return round(raw, 3)


def relative_raw(volume: Volume, percent_delta: float) -> float:
    minimum = _number(volume.get("min"))
    maximum = _number(volume.get("max"))
    if minimum is None or maximum is None:
        raise UnsupportedError(
            "this output does not report a volume range",
            code="volume_unsupported",
            hint="use `roonctl volume --step +1` for incremental controls",
        )
    span = maximum - minimum
    step = _step(volume)
    delta = percent_delta / 100.0 * span
    if step > 0:
        steps = delta / step
        rounded = math.floor(steps + 0.5) if steps >= 0 else math.ceil(steps - 0.5)
        if rounded == 0 and abs(percent_delta) > 0:
            rounded = 1 if percent_delta > 0 else -1
        delta = rounded * step
    return round(delta, 3)


def _clamp_raw(volume: Volume, raw: float) -> float:
    """Clamp a native volume value to the range the output reports."""
    minimum = _number(volume.get("min"))
    maximum = _number(volume.get("max"))
    if minimum is not None:
        raw = max(minimum, raw)
    if maximum is not None:
        raw = min(maximum, raw)
    return raw


def _target_percent(volume: Volume, raw: float) -> int | None:
    """The percent a plan will leave the output at, after snapping and clamping."""
    return raw_to_percent(with_volume_value(volume, _clamp_raw(volume, raw)))


def volume_view(output: Output) -> dict[str, object]:
    volume = volume_of(output)
    payload: dict[str, object] = {
        "output_id": output.get("output_id"),
        "display_name": output.get("display_name"),
        "type": volume.get("type") if volume else None,
        "percent": raw_to_percent(volume) if volume else None,
        "raw": _number(volume.get("value")) if volume else None,
        "min": _number(volume.get("min")) if volume else None,
        "max": _number(volume.get("max")) if volume else None,
        "step": _number(volume.get("step")) if volume else None,
        "muted": bool(volume.get("is_muted")) if volume and "is_muted" in volume else None,
    }
    return payload


@dataclass(frozen=True)
class VolumePlan:
    output: Output
    how: str
    value: float
    before_percent: int | None
    target_percent: int | None

    def to_dict(self) -> dict[str, object]:
        return {
            "output_id": self.output.get("output_id"),
            "display_name": self.output.get("display_name"),
            "how": self.how,
            "value": self.value,
            "before_percent": self.before_percent,
            "target_percent": self.target_percent,
        }


def plan_absolute(output: Output, percent: float) -> VolumePlan:
    volume = volume_of(output)
    if volume is None:
        raise UnsupportedError(
            f"{output.get('display_name')!r} has no volume control",
            code="volume_unsupported",
            details={"output": output.get("output_id")},
        )
    raw = percent_to_raw(volume, percent)
    return VolumePlan(output, "absolute", raw, raw_to_percent(volume), _target_percent(volume, raw))


def plan_relative(output: Output, percent_delta: float) -> VolumePlan:
    volume = volume_of(output)
    if volume is None:
        raise UnsupportedError(
            f"{output.get('display_name')!r} has no volume control",
            code="volume_unsupported",
        )
    delta = relative_raw(volume, percent_delta)
    current = raw_to_percent(volume)
    value = _number(volume.get("value"))
    target = None if value is None else _target_percent(volume, value + delta)
    return VolumePlan(output, "relative", delta, current, target)


def plan_step(output: Output, steps: float) -> VolumePlan:
    volume = volume_of(output)
    if volume is None:
        raise UnsupportedError(f"{output.get('display_name')!r} has no volume control", code="volume_unsupported")
    return VolumePlan(output, "relative_step", steps, raw_to_percent(volume), None)


def plan_raw(output: Output, raw: float) -> VolumePlan:
    volume = volume_of(output)
    if volume is None:
        raise UnsupportedError(f"{output.get('display_name')!r} has no volume control", code="volume_unsupported")
    raw = _clamp_raw(volume, raw)
    return VolumePlan(output, "absolute", raw, raw_to_percent(volume), _target_percent(volume, raw))


def volume_capable(outputs: Sequence[Output]) -> list[Output]:
    return [output for output in outputs if volume_of(output) is not None]
