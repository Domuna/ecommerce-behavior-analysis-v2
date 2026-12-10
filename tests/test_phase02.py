import json
import tempfile
import unittest
from datetime import date, timezone
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile

import pyarrow.parquet as pq

from ecommerce_behavior.data_prep.parquet import SAMPLE_FILE, verify_parquet
from ecommerce_behavior.data_prep.pipeline import prepare_snapshot
from ecommerce_behavior.data_prep.rules import END_SECONDS, START_SECONDS, is_sampled

DATA_WORK = Path(__file__).resolve().parents[1] / "data" / "work"


def oracle(user_id: int) -> bool:
    digest = sha256(f"ecommerce-behavior-v2/user-sample/v1:{user_id}".encode("ascii")).hexdigest()
    return int(digest[:16], 16) < 922337203685477580


class Phase02Tests(unittest.TestCase):
    def setUp(self):
        DATA_WORK.mkdir(parents=True, exist_ok=True)
        sandbox = tempfile.TemporaryDirectory(dir=DATA_WORK, prefix="phase02-test-")
        self.base = Path(sandbox.name).resolve()
        if self.base.parent != DATA_WORK.resolve():
            raise ValueError("Unexpected test directory.")
        self.addCleanup(sandbox.cleanup)
        self.archive = self.base / "input.zip"
        self.output = self.base / "output"
        self.work = self.base / "work"
        self.selected = next(n for n in range(1, 200) if oracle(n))
        self.excluded = next(n for n in range(1, 200) if not oracle(n))

    def write_rows(self, lines: list[bytes]):
        with ZipFile(self.archive, "w") as archive:
            archive.writestr("UserBehavior.csv", b"\n".join(lines) + b"\n")

    def row(self, user: int, item: int, category: int, behavior: str, timestamp: int) -> bytes:
        return f"{user},{item},{category},{behavior},{timestamp}".encode("ascii")

    def run_snapshot(self, block_size: int = 96) -> dict:
        return prepare_snapshot(self.archive, self.output, self.work, block_size, progress=lambda _: None)

    def test_rule_matches_published_hash_and_window(self):
        self.assertEqual(START_SECONDS, 1511539200)
        self.assertEqual(END_SECONDS, 1512316800)
        for user in [*range(1, 201), 2**63 - 1]:
            self.assertEqual(is_sampled(user), oracle(user))

    def test_boundaries_cross_chunk_duplicates_and_complete_sample(self):
        start, end = START_SECONDS, END_SECONDS
        u, other = self.selected, self.excluded
        exact_duplicate = self.row(u, 11, 22, "pv", start)
        same_second_other_behavior = self.row(u, 11, 22, "cart", start)
        different_category = self.row(u, 11, 23, "pv", start)
        last_second = self.row(u, 30, 23, "buy", end - 1)
        excluded_rows = [self.row(other, i, 80, "fav", start + i) for i in range(100, 112)]
        lines = [
            self.row(u, 11, 22, "pv", start - 1),
            exact_duplicate,
            same_second_other_behavior,
            *excluded_rows,
            exact_duplicate,
            different_category,
            self.row(u, 30, 23, "buy", end),
            last_second,
            b"wrong,field,count",
            b"",
            f"{u},,23,pv,{start}".encode("ascii"),
            f"{u}, 2,23,pv,{start}".encode("ascii"),
            f"{u},0,23,pv,{start}".encode("ascii"),
            f"{u},9223372036854775808,23,pv,{start}".encode("ascii"),
            f"{u},2,23,unknown,{start}".encode("ascii"),
            f"{u},2,23,pv,".encode("ascii") + b"\xff",
        ]
        self.write_rows(lines)
        original = self.archive.read_bytes()
        first = self.run_snapshot(96)
        path = Path(first["path"])
        quality = json.loads((path / "quality.json").read_text(encoding="utf-8"))
        self.assertEqual(quality["raw_rows"], len(lines))
        self.assertEqual(quality["wrong_field_count_rows"], 1)
        self.assertEqual(quality["missing_value_rows"], 2)
        self.assertEqual(quality["invalid_value_rows_excluding_missing"], 5)
        self.assertEqual(quality["out_of_window"], 2)
        self.assertEqual(quality["within_window_duplicate_extra_rows"], 1)
        expected = {
            (u, 11, 22, "pv", start),
            (u, 11, 22, "cart", start),
            (u, 11, 23, "pv", start),
            (u, 30, 23, "buy", end - 1),
        }
        records = pq.read_table(path / SAMPLE_FILE).to_pylist()
        actual = {(r["user_id"], r["item_id"], r["category_id"], r["behavior_type"],
                   int(r["event_time_utc"].timestamp())) for r in records}
        self.assertEqual(actual, expected)
        self.assertEqual(len(records), len(expected))
        for row in records:
            self.assertEqual(row["event_time_utc"].tzinfo.utcoffset(None), timezone.utc.utcoffset(None))
        dates = {row["event_date_bj"] for row in records}
        self.assertEqual(dates, {date(2017, 11, 25), date(2017, 12, 3)})
        self.assertEqual({row["event_hour_bj"] for row in records}, {0, 23})
        self.assertEqual(first["full_rows"], len(excluded_rows) + len(expected))
        before = {p.name: p.read_bytes() for p in path.iterdir()}
        second = self.run_snapshot(253)
        self.assertEqual(second["status"], "verified_existing")
        self.assertEqual(first["data_fingerprints"], second["data_fingerprints"])
        self.assertEqual(before, {p.name: p.read_bytes() for p in path.iterdir()})
        self.assertEqual(original, self.archive.read_bytes())

    def test_tampered_sample_and_summaries_are_rejected(self):
        self.write_rows([self.row(self.selected, 20, 30, "pv", START_SECONDS)])
        run = self.run_snapshot()
        path = Path(run["path"])
        data = pq.read_table(path / SAMPLE_FILE)
        alternate = self.base / "different-layout.parquet"
        pq.write_table(data, alternate, compression="NONE", row_group_size=1)
        sample_hash = run["data_fingerprints"]["sample_five_fields_sha256"]
        verified = verify_parquet(alternate, sample_hash, {self.selected: 1})
        self.assertEqual(verified["rows_read_back"], 1)
        pq.write_table(data.slice(0, 0), alternate)
        with self.assertRaises(ValueError):
            verify_parquet(alternate, sample_hash, {self.selected: 1})

        quality = path / "quality.json"
        quality.write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "拒绝覆盖"):
            self.run_snapshot(160)
        self.assertEqual(quality.read_text(encoding="utf-8"), "{}")

    def test_empty_window_still_has_readable_sample_schema(self):
        self.write_rows([self.row(self.selected, 20, 30, "pv", END_SECONDS)])
        run = self.run_snapshot()
        self.assertEqual(run["full_rows"], 0)
        self.assertEqual(run["sample_users"], 0)
        self.assertEqual(pq.read_table(Path(run["path"]) / SAMPLE_FILE).num_rows, 0)
