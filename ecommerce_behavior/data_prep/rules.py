"""Versioned event, time-window, and sampling rules."""

from datetime import datetime
from hashlib import sha256
from zoneinfo import ZoneInfo

import numpy as np

BEIJING = ZoneInfo("Asia/Shanghai")
START = datetime(2017, 11, 25, tzinfo=BEIJING)
END = datetime(2017, 12, 4, tzinfo=BEIJING)
START_SECONDS = int(START.timestamp())
END_SECONDS = int(END.timestamp())
BEIJING_OFFSET_SECONDS = int(START.utcoffset().total_seconds())
DAYS = (END.date() - START.date()).days
SECONDS_PER_DAY = 86_400
PARTITIONS = 128
SNAPSHOT_VERSION = "phase02-v1"
SAMPLE_PREFIX = b"ecommerce-behavior-v2/user-sample/v1:"
SAMPLE_THRESHOLD = (1 << 64) // 20

ID_FIELDS = ("user_id", "item_id", "category_id")
BEHAVIORS = ("pv", "fav", "cart", "buy")
BEHAVIOR_FIELD = "behavior_type"
TIMESTAMP_FIELD = "timestamp_utc_seconds"
EVENT_FIELDS = (*ID_FIELDS, BEHAVIOR_FIELD, TIMESTAMP_FIELD)
EVENT_DTYPE = np.dtype(
    [(field, "<i8") for field in ID_FIELDS] + [(BEHAVIOR_FIELD, "u1"), (TIMESTAMP_FIELD, "<i8")]
)


def is_sampled(user_id: int) -> bool:
    digest = sha256(SAMPLE_PREFIX + str(user_id).encode("ascii")).digest()
    return int.from_bytes(digest[:8], "big") < SAMPLE_THRESHOLD


def beijing_calendar(seconds: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    return np.divmod(seconds + BEIJING_OFFSET_SECONDS, SECONDS_PER_DAY)
