"""Evaluation metrics for detection quality and database comparison."""

from __future__ import annotations


def precision_recall(tp: int, fp: int, fn: int) -> tuple[float, float]:
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    return precision, recall


def main() -> None:
    # TODO: load scenario runs and benchmarks/results, print a comparison table.
    print("TODO: evaluation report")


if __name__ == "__main__":
    main()
