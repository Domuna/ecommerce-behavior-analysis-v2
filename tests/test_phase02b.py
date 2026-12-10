import tempfile
import unittest
from contextlib import nullcontext
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import pyarrow as pa

from ecommerce_behavior.data_prep.parquet import PARQUET_SCHEMA
from ecommerce_behavior.db_prep.legacy import LEGACY_TABLES, verify_dump_targets
from ecommerce_behavior.db_prep.local import PreparationError
from ecommerce_behavior.db_prep.sample import (
    CONTENT_SHA,
    EXPECTED_ROWS,
    PARQUET_SHA,
    SNAPSHOT_ID,
    Checkpoint,
    _commit_batch,
    _fact_rows,
    _get_checkpoint,
    load_snapshot,
)

WORK = Path(__file__).resolve().parents[1] / "data" / "work"


class RestoreGuardTests(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=WORK, suffix=".sql", delete=False) as file:
            self.path = Path(file.name)
        self.addCleanup(self.path.unlink, missing_ok=True)
        self.dump = (
            "/*!40101 SET @OLD_SQL_MODE=@@SQL_MODE, SQL_MODE='NO_AUTO_VALUE_ON_ZERO' */;\n"
            + "\n".join(
                f"CREATE TABLE `{name}` (\n"
                "`label` varchar(50) DEFAULT NULL\n"
                ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;\n"
                f"INSERT INTO `{name}` VALUES ('text; USE test.');"
                for name in LEGACY_TABLES
            )
        )

    def test_accepts_only_unqualified_targets(self):
        self.path.write_text(self.dump, encoding="utf-8")
        result = verify_dump_targets(self.path)
        self.assertEqual(result["unqualified_tables"], list(LEGACY_TABLES))

    def test_rejects_old_schema_targets_and_extra_writes(self):
        for statement in (
            "USE taobao_data;",
            "INSERT INTO `taobao_data`.`rfm_model` VALUES (1);",
            "DROP TABLE `rfm_model`;",
        ):
            with self.subTest(statement=statement):
                self.path.write_text(f"{self.dump}\n{statement}\n", encoding="utf-8")
                with self.assertRaises(PreparationError):
                    verify_dump_targets(self.path)


class LoadCheckTests(unittest.TestCase):
    def test_utc_storage_uses_unshifted_wall_time(self):
        batch = pa.RecordBatch.from_pylist([{
            "user_id": 5, "item_id": 6, "category_id": 7, "behavior_type": "pv",
            "event_time_utc": datetime(2017, 11, 24, 16, 0, tzinfo=timezone.utc),
            "event_date_bj": date(2017, 11, 25), "event_hour_bj": 0,
        }], schema=PARQUET_SCHEMA)
        self.assertEqual(_fact_rows(batch), [
            (SNAPSHOT_ID, 5, 6, 7, "pv", datetime(2017, 11, 24, 16, 0), date(2017, 11, 25), 0)
        ])

    def test_checkpoint_rejects_untracked_rows(self):
        cursor = Mock()
        cursor.fetchone.side_effect = [(PARQUET_SHA, CONTENT_SHA, EXPECTED_ROWS, 20, "loading"), (21,)]
        with self.assertRaises(PreparationError):
            _get_checkpoint(cursor)

    def test_batch_commits_rows_and_progress_together(self):
        connection = Mock()
        cursor = Mock()
        trace = Mock()
        trace.attach_mock(cursor.executemany, "insert")
        trace.attach_mock(cursor.execute, "checkpoint")
        trace.attach_mock(connection.commit, "commit")
        cursor.rowcount = 1
        _commit_batch(connection, cursor, [("row",)], 7, 8)
        self.assertEqual([call[0] for call in trace.mock_calls], ["insert", "checkpoint", "commit"])
        connection.rollback.assert_not_called()

    def test_batch_rolls_back_conflicting_checkpoint(self):
        connection = Mock()
        cursor = Mock()
        cursor.rowcount = 1

        def concurrent_progress(*_args):
            cursor.rowcount = 0

        cursor.execute.side_effect = concurrent_progress
        with self.assertRaises(PreparationError):
            _commit_batch(connection, cursor, [("row",)], 7, 8)
        connection.rollback.assert_called_once()
        connection.commit.assert_not_called()

    def test_completed_ledger_replay_performs_no_insert(self):
        connection = Mock()
        cursor = Mock()
        cursor.fetchone.return_value = (1,)
        connection.cursor.return_value = nullcontext(cursor)
        with (
            patch("ecommerce_behavior.db_prep.sample.accepted_parquet"),
            patch("ecommerce_behavior.db_prep.sample.connect_application", return_value=nullcontext(connection)),
            patch("ecommerce_behavior.db_prep.sample._get_checkpoint", return_value=Checkpoint(EXPECTED_ROWS, True)),
            patch("builtins.print") as output,
        ):
            load_snapshot(Path("unused"))
        cursor.executemany.assert_not_called()
        connection.commit.assert_not_called()
        self.assertIn('"inserted_rows": 0', output.call_args[0][0])


if __name__ == "__main__":
    unittest.main()
