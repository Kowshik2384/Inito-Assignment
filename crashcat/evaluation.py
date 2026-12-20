"""Clustering quality metrics against a labelled sample.

* Pairwise precision/recall: of all report pairs we put together, how many
  share a label; of all pairs sharing a label, how many we put together.
* B-cubed precision/recall: the same idea averaged per report, so large issues
  do not dominate.

Both are computed from the contingency table, in time linear in the number of
reports.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field


def _pairs(n: int) -> int:
    return n * (n - 1) // 2


@dataclass
class Scores:
    pair_precision: float
    pair_recall: float
    pair_f1: float
    bcubed_precision: float
    bcubed_recall: float
    clusters: int
    labels: int
    splits: dict[str, list[int]] = field(default_factory=dict)   # label -> sizes of the clusters it is spread over
    merges: list[list[str]] = field(default_factory=list)          # labels sharing one cluster

    def summary(self) -> str:
        return (
            f"pairwise P={self.pair_precision:.4f} R={self.pair_recall:.4f} F1={self.pair_f1:.4f} | "
            f"B-cubed P={self.bcubed_precision:.4f} R={self.bcubed_recall:.4f} | "
            f"{self.clusters} clusters for {self.labels} labelled issues"
        )


def score(predicted: list, labels: list) -> Scores:
    if len(predicted) != len(labels):
        raise ValueError("predicted and labels must have the same length")
    cells = Counter(zip(predicted, labels))
    cluster_sizes = Counter(predicted)
    label_sizes = Counter(labels)

    together = sum(_pairs(n) for n in cluster_sizes.values())
    same_label = sum(_pairs(n) for n in label_sizes.values())
    agreed = sum(_pairs(n) for n in cells.values())
    precision = agreed / together if together else 1.0
    recall = agreed / same_label if same_label else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0

    total = len(predicted) or 1
    b_precision = sum(n * n / cluster_sizes[c] for (c, _), n in cells.items()) / total
    b_recall = sum(n * n / label_sizes[l] for (_, l), n in cells.items()) / total

    spread: dict[str, list[int]] = defaultdict(list)
    members: dict[object, list[str]] = defaultdict(list)
    for (cluster, label), n in cells.items():
        spread[label].append(n)
        members[cluster].append(label)
    splits = {label: sorted(sizes, reverse=True) for label, sizes in sorted(spread.items()) if len(sizes) > 1}
    merges = sorted(sorted(ls) for ls in members.values() if len(ls) > 1)

    return Scores(
        pair_precision=precision,
        pair_recall=recall,
        pair_f1=f1,
        bcubed_precision=b_precision,
        bcubed_recall=b_recall,
        clusters=len(cluster_sizes),
        labels=len(label_sizes),
        splits=splits,
        merges=merges,
    )
