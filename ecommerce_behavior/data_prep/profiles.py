"""Event, day, user-activity, and category counts for distinct populations."""

from collections import Counter
from datetime import timedelta
from math import ceil, fsum

import numpy as np

from .rules import BEHAVIOR_FIELD, BEHAVIORS, DAYS, SECONDS_PER_DAY, START, START_SECONDS, TIMESTAMP_FIELD

ACTIVITY_BANDS = (
    ("1", 1, 1),
    ("2–5", 2, 5),
    ("6–20", 6, 20),
    ("21–50", 21, 50),
    ("51–100", 51, 100),
    ("101+", 101, None),
)


class PopulationProfile:
    """Accumulate aggregate statistics one complete-user partition at a time."""

    def __init__(self):
        self.daily_behaviors = np.zeros((DAYS, len(BEHAVIORS)), dtype=np.int64)
        self.daily_users = np.zeros(DAYS, dtype=np.int64)
        self.activities = Counter()
        self.categories = Counter()
        self.items = set()

    def add(self, events: np.ndarray, events_per_user: np.ndarray):
        if not len(events):
            return
        days = (events[TIMESTAMP_FIELD] - START_SECONDS) // SECONDS_PER_DAY
        day_behaviors = days * len(BEHAVIORS) + events[BEHAVIOR_FIELD]
        self.daily_behaviors += np.bincount(day_behaviors, minlength=DAYS * len(BEHAVIORS)).reshape(
            DAYS, len(BEHAVIORS)
        )

        # Each bit flags one date on which a user performed any valid event.
        user_index = np.repeat(np.arange(len(events_per_user), dtype=np.int32), events_per_user)
        user_days = np.zeros(len(events_per_user), dtype=np.uint16)
        np.bitwise_or.at(user_days, user_index, np.left_shift(1, days).astype(np.uint16))
        for day in range(DAYS):
            self.daily_users[day] += np.count_nonzero(user_days & (1 << day))

        frequencies, group_sizes = np.unique(events_per_user, return_counts=True)
        self.activities.update(dict(zip(frequencies.tolist(), group_sizes.tolist())))
        categories, category_counts = np.unique(events["category_id"], return_counts=True)
        self.categories.update(dict(zip(categories.tolist(), category_counts.tolist())))
        self.items.update(np.unique(events["item_id"]).tolist())

    def summary(self, scope: str) -> dict:
        users = self.activities.total()
        events = int(self.daily_behaviors.sum())
        daily = []
        for day in range(DAYS):
            daily.append({
                "date_bj": (START.date() + timedelta(days=day)).isoformat(),
                "events": int(self.daily_behaviors[day].sum()),
                "active_users": int(self.daily_users[day]),
                "events_by_behavior": dict(zip(BEHAVIORS, self.daily_behaviors[day].tolist())),
            })
        return {
            "scope": scope,
            "event_count": events,
            "active_user_count": users,
            "distinct_item_count": len(self.items),
            "distinct_category_count": len(self.categories),
            "events_by_behavior": dict(zip(BEHAVIORS, self.daily_behaviors.sum(axis=0).tolist())),
            "daily": daily,
            "user_activity": {
                "events_per_user_bands": {
                    label: sum(count for n, count in self.activities.items() if n >= lo and (hi is None or n <= hi))
                    for label, lo, hi in ACTIVITY_BANDS
                },
                "mean_events_per_user": events / users if users else None,
                "median_events_per_user_nearest_rank": self._quantile(0.5, users),
                "p95_events_per_user_nearest_rank": self._quantile(0.95, users),
                "max_events_per_user": max(self.activities, default=None),
            },
        }

    def _quantile(self, fraction: float, users: int) -> int | None:
        rank = ceil(fraction * users)
        for n, count in sorted(self.activities.items()):
            rank -= count
            if rank <= 0:
                return n
        return None


def _compare(full: dict, sample: dict, unit: str) -> dict:
    full_total = sum(full.values())
    sample_total = sum(sample.values())
    rows = []
    for key in sorted(full.keys() | sample.keys()):
        full_count = full.get(key, 0)
        sample_count = sample.get(key, 0)
        full_share = full_count / full_total if full_total else None
        sample_share = sample_count / sample_total if sample_total else None
        rows.append({
            "group": key,
            "full_count": full_count,
            "sample_count": sample_count,
            "full_share": full_share,
            "sample_share": sample_share,
            "sample_coverage": sample_count / full_count if full_count else None,
            "sample_minus_full_share": sample_share - full_share if full_total and sample_total else None,
        })
    return {
        "count_unit": unit,
        "full_total": full_total,
        "sample_total": sample_total,
        "total_variation_distance": (
            0.5 * fsum(abs(row["sample_minus_full_share"]) for row in rows) if full_total and sample_total else None
        ),
        "rows": rows,
    }


def compare_populations(full: dict, sample: dict, full_categories: Counter, sample_categories: Counter) -> dict:
    return {
        "daily_events": _compare(
            {d["date_bj"]: d["events"] for d in full["daily"]},
            {d["date_bj"]: d["events"] for d in sample["daily"]},
            "events",
        ),
        "daily_active_users": _compare(
            {d["date_bj"]: d["active_users"] for d in full["daily"]},
            {d["date_bj"]: d["active_users"] for d in sample["daily"]},
            "distinct users per date; total is user-days",
        ),
        "behaviors": _compare(full["events_by_behavior"], sample["events_by_behavior"], "events"),
        "user_activity": _compare(
            full["user_activity"]["events_per_user_bands"],
            sample["user_activity"]["events_per_user_bands"],
            "users",
        ),
        "categories": _compare(full_categories, sample_categories, "events"),
    }
