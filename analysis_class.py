"""Calculate item statistics from saved session scores."""
from collections import defaultdict
from math import isfinite


def summarize(papers):
    groups = defaultdict(list)
    for paper in papers or []:
        for row in paper.get("grade_results", []):
            try:
                maximum, score = float(row["full_score"]), float(row["score"])
                qid = int(row["qid"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if isfinite(maximum) and 0 <= score <= maximum and maximum > 0:
                groups[qid].append(score / maximum)
    return [
        [qid, len(values), f"{sum(values)/len(values):.1%}",
         f"{values.count(0)/len(values):.1%}", values.count(1),
         sum(0 < v < 1 for v in values)]
        for qid, values in sorted(groups.items())
    ]

