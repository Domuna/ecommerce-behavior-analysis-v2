"""Build, verify, and atomically publish an offline Phase 02 snapshot."""

import ctypes
import json
import os
import tempfile
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from time import monotonic

import numpy as np
import pyarrow.parquet as pq

from .parquet import PARQUET_SCHEMA, SAMPLE_FILE, sample_table, verify_parquet
from .profiles import PopulationProfile, compare_populations
from .rules import (
    BEIJING,
    END,
    END_SECONDS,
    EVENT_DTYPE,
    EVENT_FIELDS,
    PARTITIONS,
    SAMPLE_PREFIX,
    SAMPLE_THRESHOLD,
    SNAPSHOT_VERSION,
    START,
    START_SECONDS,
    is_sampled,
)
from .source import read_unique_partition, stage_archive


def _source_hash(path: Path) -> str:
    from hashlib import file_digest

    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _json_hash(value: dict) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(encoded.encode("utf-8")).hexdigest()


def _write_json(path: Path, value: dict):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _peak_working_set() -> int:
    if os.name != "nt":
        import resource
        import sys

        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(rss if sys.platform == "darwin" else rss * 1024)

    class MemoryCounters(ctypes.Structure):
        _fields_ = [
            ("size", ctypes.c_ulong),
            ("page_fault_count", ctypes.c_ulong),
            ("peak_working_set", ctypes.c_size_t),
            ("remaining_counters", ctypes.c_size_t * 7),
        ]

    kernel = ctypes.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    query = ctypes.WinDLL("psapi", use_last_error=True).GetProcessMemoryInfo
    query.argtypes = [ctypes.c_void_p, ctypes.POINTER(MemoryCounters), ctypes.c_ulong]
    query.restype = ctypes.c_int
    counters = MemoryCounters()
    counters.size = ctypes.sizeof(counters)
    if not query(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.size):
        raise ctypes.WinError(ctypes.get_last_error())
    return counters.peak_working_set


def prepare_snapshot(
    archive: Path,
    output_root: Path,
    work_root: Path,
    block_size: int,
    progress=print,
) -> dict:
    if block_size <= 0:
        raise ValueError("读取分块大小须大于 0。")
    started = monotonic()
    archive = archive.resolve(strict=True)
    output_root = output_root.resolve()
    work_root = work_root.resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    work_root.mkdir(parents=True, exist_ok=True)
    if output_root.stat().st_dev != work_root.stat().st_dev:
        raise ValueError("快照输出与暂存目录须位于同一磁盘，才能原子发布。")
    archive_sha = _source_hash(archive)
    snapshot_id = f"{SNAPSHOT_VERSION}-{archive_sha[:16]}"
    target = output_root / snapshot_id
    initial_stat = archive.stat()

    with tempfile.TemporaryDirectory(prefix="phase02-", dir=work_root) as owned:
        work_dir = Path(owned).resolve(strict=True)
        if work_dir.parent != work_root:
            raise ValueError("暂存目录不在指定的工作目录内。")
        pending = work_dir / "snapshot"
        pending.mkdir()
        progress(f"开始流式读取 {archive.name}")
        began_scan = monotonic()
        quality = stage_archive(archive, block_size, work_dir, progress)
        scan_seconds = monotonic() - began_scan
        progress(f"流式扫描完成，窗口内暂存 {quality['within_window_before_dedup']:,} 行")
        began_reduce = monotonic()

        full_profile = PopulationProfile()
        sample_profile = PopulationProfile()
        full_digest, sample_digest = sha256(), sha256()
        expected_per_user = {}
        with pq.ParquetWriter(
            pending / SAMPLE_FILE, PARQUET_SCHEMA, compression="zstd", use_dictionary=["behavior_type"],
            write_page_checksum=True,
        ) as writer:
            for index, expected_rows in enumerate(quality["staged_partition_rows"]):
                unique = read_unique_partition(work_dir / f"events-{index:03}.bin", expected_rows)
                if len(unique):
                    user_ids, counts = np.unique(unique["user_id"], return_counts=True)
                    selected = np.fromiter((is_sampled(int(user_id)) for user_id in user_ids),
                                           dtype=bool, count=len(user_ids))
                    # The user is in one partition, so each user is hashed once
                    # here and the decision is reused for all their events.
                    sample = unique[np.repeat(selected, counts)]
                    selected_counts = counts[selected]
                    expected_per_user.update(dict(zip(user_ids[selected].tolist(), selected_counts.tolist())))
                    full_digest.update(unique)
                    sample_digest.update(sample)
                    full_profile.add(unique, counts)
                    sample_profile.add(sample, selected_counts)
                    if len(sample):
                        writer.write_table(sample_table(sample))
                if (index + 1) % 32 == 0:
                    progress(f"已精确归并 {index + 1}/{PARTITIONS} 个分区")
        reduce_seconds = monotonic() - began_reduce

        full = full_profile.summary("full_valid_window_deduplicated")
        sample_summary = sample_profile.summary("stable_5pct_user_sample_valid_window_deduplicated")
        comparison = compare_populations(full, sample_summary, full_profile.categories, sample_profile.categories)
        quality["within_window_after_dedup"] = full["event_count"]
        quality["within_window_duplicate_extra_rows"] = quality["within_window_before_dedup"] - full["event_count"]
        files = {"full_summary": full, "sample_summary": sample_summary, "distribution_comparison": comparison,
                 "quality": quality}
        fingerprints = {
            "full_five_fields_sha256": full_digest.hexdigest(),
            "sample_five_fields_sha256": sample_digest.hexdigest(),
            "canonical_summaries_sha256": _json_hash(files),
        }

        final_stat = archive.stat()
        if (initial_stat.st_size, initial_stat.st_mtime_ns) != (final_stat.st_size, final_stat.st_mtime_ns):
            raise ValueError("源 ZIP 在处理期间发生变化。")
        for name, value in files.items():
            _write_json(pending / f"{name}.json", value)

        verification_start = monotonic()
        verification = verify_parquet(pending / SAMPLE_FILE, fingerprints["sample_five_fields_sha256"],
                                      expected_per_user)
        run = {
            "read_block_bytes": block_size,
            "scan_seconds": round(scan_seconds, 3),
            "partition_reduce_and_parquet_write_seconds": round(reduce_seconds, 3),
            "new_parquet_verification_seconds": round(monotonic() - verification_start, 3),
            "partition_stage_bytes": quality["within_window_before_dedup"] * EVENT_DTYPE.itemsize,
            "snapshot_bytes_before_manifest": sum(path.stat().st_size for path in pending.iterdir()),
            "sampling_hash_evaluations": full["active_user_count"],
            "elapsed_seconds_before_publish": round(monotonic() - started, 3),
            "peak_process_working_set_bytes": _peak_working_set(),
        }
        manifest = {
            "snapshot_id": snapshot_id,
            "created_at_bj": datetime.now(BEIJING).isoformat(timespec="seconds"),
            "source_zip": {"file_name": archive.name, "sha256": archive_sha, "bytes": initial_stat.st_size},
            "business_window": {"start_inclusive_bj": START.isoformat(), "end_exclusive_bj": END.isoformat(),
                                "utc_epoch_seconds": [START_SECONDS, END_SECONDS]},
            "deduplication_fields": list(EVENT_FIELDS),
            "sampling": {"algorithm": "SHA-256", "version_prefix": SAMPLE_PREFIX.decode("ascii"),
                         "integer_input": "canonical decimal ASCII user ID",
                         "compare": "unsigned big-endian digest prefix (8 bytes) < threshold",
                         "threshold": SAMPLE_THRESHOLD, "target_user_fraction": 0.05},
            "fingerprint_order": {"partition_count": PARTITIONS, "partition": "user_id modulo partition_count",
                                  "keys": list(EVENT_FIELDS), "encoding": "packed little-endian int64 IDs and UTC epoch seconds; behavior uint8 in pv/fav/cart/buy order"},
            "data_fingerprints": fingerprints,
            "sample_parquet_verification": verification,
            "initial_run": run,
        }
        _write_json(pending / "manifest.json", manifest)
        snapshot_bytes = sum(path.stat().st_size for path in pending.iterdir())
        try:
            pending.rename(target)
            disposition = "published"
        except FileExistsError:
            existing = json.loads((target / "manifest.json").read_text(encoding="utf-8"))
            existing_files = {name: json.loads((target / f"{name}.json").read_text(encoding="utf-8"))
                              for name in files}
            if (existing["source_zip"]["sha256"] != archive_sha or existing["data_fingerprints"] != fingerprints
                    or _json_hash(existing_files) != fingerprints["canonical_summaries_sha256"]):
                raise ValueError("已有快照的数据或汇总指纹不同，拒绝覆盖。")
            verify_parquet(target / SAMPLE_FILE, fingerprints["sample_five_fields_sha256"], expected_per_user)
            disposition = "verified_existing"

    return {
        "snapshot_id": snapshot_id,
        "path": str(target),
        "status": disposition,
        "data_fingerprints": fingerprints,
        "full_rows": full["event_count"],
        "full_users": full["active_user_count"],
        "sample_rows": sample_summary["event_count"],
        "sample_users": sample_summary["active_user_count"],
        **run,
        "new_snapshot_bytes_including_manifest": snapshot_bytes,
        "peak_run_owned_logical_file_bytes": run["partition_stage_bytes"] + snapshot_bytes,
        "elapsed_seconds": round(monotonic() - started, 3),
        "peak_process_working_set_bytes": _peak_working_set(),
    }
