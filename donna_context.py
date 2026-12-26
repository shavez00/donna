"""Descriptive statistics only. No vehicle-specific thresholds or decisions."""
import math
import statistics
from donna_sql import FIELDS


LABELS = ("engine speed", "PCM voltage", "coolant temperature", "engine load",
          "bank 1 short-term trim", "bank 2 short-term trim",
          "bank 1 long-term trim", "bank 2 long-term trim")
UNITS = ("rpm", "V", "F", "%", "%", "%", "%", "%")


def narrate(start, visible):
    """Describe one interval without selecting faults or using future rows."""
    rows = [r for r in visible if start <= r[1] < start + 60]
    if not rows:
        raise ValueError("Empty interval")
    lines = [f"{len(rows)} samples. Times are seconds from drive start. "
             "Extremes use the first occurrence. Changes compare first and last valid readings."]
    events = {}
    for col, (label, unit) in enumerate(zip(LABELS, UNITS), 2):
        valid = [r for r in rows if r[col] is not None and math.isfinite(r[col])]
        if not valid:
            lines.append(f"No readings for {label}.")
            continue
        values = [r[col] for r in valid]
        lines.append(f"For {label} ({unit}), {len(valid)} readings averaged "
                     f"{number(statistics.fmean(values))}, with median {number(statistics.median(values))} "
                     f"and population SD {number(statistics.pstdev(values))}.")
        elapsed = valid[-1][1] - valid[0][1]
        if elapsed:
            delta = values[-1] - values[0]
            step = "percentage points" if unit == "%" else unit
            verb = "rose" if delta > 0 else "fell" if delta < 0 else "had equal endpoints"
            if delta:
                lines.append(f"It {verb} from {number(values[0])} to {number(values[-1])}, "
                             f"a change of {number(abs(delta))} {step} "
                             f"({number(delta/elapsed)} {step}/s).")
            else:
                lines.append(f"It {verb} at {number(values[0])}.")
        for kind, value in (("minimum", min(values)), ("maximum", max(values))):
            if kind == "maximum" and value == min(values):
                continue
            if min(values) == max(values):
                kind = "only value"
            index = rows.index(valid[values.index(value)])
            events.setdefault(index, []).append((col, label, unit, kind))

    for i, group in sorted(events.items()):
        row = rows[i]
        readings = [f"{label} reached its {kind} of {number(row[col])} {unit}"
                    for col, label, unit, kind in group]
        lines.append(f"At {number(row[1])}s (sample {row[0]}), " + " and ".join(readings) + ".")
        # Apply identical before/after selection to every shared extreme.
        shared = [item for item in group if item[3] != "only value"]
        if len(shared) < 2:
            continue
        for side in (rows[:i], rows[i+1:]):
            nearby = [r for r in side if abs(r[1]-row[1]) <= 10]
            if nearby:
                other = max(nearby, key=lambda r: abs(r[1]-row[1]))
                facts = [f"{label} was {number(other[col])} {unit}"
                         for col, label, unit, _ in shared
                         if other[col] is not None and math.isfinite(other[col])]
                if facts:
                    lines.append(f"At {number(other[1])}s, " + " and ".join(facts) + ".")
    return "\n".join(lines)


def number(x):
    if x is None:
        return "NA"
    return str(round(x, 3)).removesuffix(".0")


def summarize(start, visible):
    rows = [r for r in visible if r[1] >= start]
    if not rows:
        raise ValueError("Empty interval")
    lines = [
        f"{len(rows)} samples. Times in seconds from drive start. NA = unavailable.",
        "sensor n min@sec max@sec mean median populationSD first last "
        "|change| changePct direction ratePerSec",
    ]
    events = {}
    for col, name in enumerate(FIELDS, 2):
        valid = [r for r in rows if r[col] is not None and math.isfinite(r[col])]
        if not valid:
            lines.append(f"{name} 0 NA")
            continue
        low = min(valid, key=lambda r: r[col])
        high = max(valid, key=lambda r: r[col])
        for row, label in ((low, "min"), (high, "max")):
            events.setdefault(row[0], (row, []))[1].append(name + ":" + label)
        values = [r[col] for r in valid]
        elapsed = valid[-1][1] - valid[0][1]
        delta = values[-1] - values[0]
        change = 100 * delta / abs(values[0]) if values[0] and elapsed else None
        direction = ("up" if delta > 0 else "down" if delta < 0 else "flat") if elapsed else "NA"
        stats = (statistics.fmean(values), statistics.median(values), statistics.pstdev(values),
                 values[0], values[-1], abs(delta) if elapsed else None, change)
        lines.append(" ".join([name, str(len(values)),
                               number(low[col]) + "@" + number(low[1]),
                               number(high[col]) + "@" + number(high[1]),
                               *map(number, stats), direction,
                               number(delta / elapsed if elapsed else None)]))
    lines.extend(["Changes use last minus first valid value. Percent uses absolute first as base.",
                  "First occurrence of each extreme. Each line is one sampled row.",
                  "id sec " + " ".join(FIELDS) + " extrema"])
    for row, labels in sorted(events.values(), key=lambda item: item[0][1]):
        lines.append(" ".join(map(number, row)) + " " + " ".join(labels))
    return "\n".join(lines)
