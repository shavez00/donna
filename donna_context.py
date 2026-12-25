"""Descriptive statistics only. No vehicle-specific thresholds or decisions."""
import math
import statistics
from donna_sql import FIELDS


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
