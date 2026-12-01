from __future__ import annotations

from collections import Counter

from harness.review import ReviewQueue


def rejection_reasons(queue: ReviewQueue, limit: int = 100) -> dict[str, int]:
    items = queue.list(status="rejected", limit=limit)
    counts = Counter(item.note or "(no note)" for item in items)
    return dict(counts)
