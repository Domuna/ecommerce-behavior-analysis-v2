"""Read and reconcile the fixed Phase 03 anomaly comparison pool."""

import csv
import json
import re
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import monotonic

from ..analysis import runner

DEFAULT_EXPORT = runner.OUTPUT / "anomaly_candidates.json"
DENOMINATOR = "distinct users with any behavior in the category"
BASELINE = "median buyer share of eligible categories, unweighted"
RATE_SCALE = Decimal("0.0000000001")
THRESHOLDS = {name: runner.PARAMS[name] for name in ("anomaly_pv_min", "anomaly_uv_min", "anomaly_fraction")}


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def integer(value) -> int:
    if type(value) not in (str, int, Decimal) or not re.fullmatch(r"[0-9]{1,20}", str(value)):
        raise ValueError("候选输入含无效的整数。")
    return int(value)


def fraction(value) -> Decimal:
    if type(value) not in (str, int, Decimal) or not re.fullmatch(r"[0-9]{1,2}(\.[0-9]{1,30})?([eE]-[0-9]{1,2})?", str(value)):
        raise ValueError("候选输入含无效的小数。")
    parsed = Decimal(value)
    if not 0 <= parsed <= 1:
        raise ValueError("候选输入的小数超出 0 到 1。")
    return parsed


def decimal_text(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


@dataclass(frozen=True)
class Category:
    category_id: int
    pv: int
    buy: int
    active_uv: int
    buyer_uv: int
    rate: Decimal
    is_candidate: bool

    def aggregate(self) -> dict:
        return {"pv": self.pv, "buy": self.buy, "active_uv": self.active_uv, "buyer_uv": self.buyer_uv,
                "purchase_user_rate": decimal_text(self.rate)}


@dataclass(frozen=True)
class Evidence:
    origin: str
    snapshot_id: str
    scope: str
    start: str
    end: str
    pool_count: int
    median_rate: Decimal | None
    pv_min: int
    uv_min: int
    threshold_fraction: Decimal
    candidates: tuple[Category, ...]
    pool: tuple[Category, ...] | None
    read_seconds: float
    sql_sha256: str | None = None

    @property
    def comparison(self) -> dict:
        rate = self.median_rate
        return {
            "baseline_categories": self.pool_count, "baseline_median": decimal_text(rate) if rate is not None else None,
            "cutoff_rate": decimal_text(rate * self.threshold_fraction) if rate is not None else None,
            "pv_min": self.pv_min, "active_uv_min": self.uv_min, "baseline_fraction": decimal_text(self.threshold_fraction),
        }

    def selected(self, limit: int):
        """Pick the lowest buyer share, then the most PV still unselected."""
        queue = sorted(self.candidates, key=lambda row: (row.rate, -row.pv, row.category_id))
        if not queue:
            return []
        first = queue.pop(0)
        if queue:
            biggest = max(queue, key=lambda row: (row.pv, -row.rate, -row.category_id))
            queue.remove(biggest)
            queue.insert(0, biggest)
        return [first, *queue][:limit]

    def model_context(self, row: Category, alias: str) -> dict:
        # Only these allowlisted fields enter the model. The category ID, original
        # input JSON, full pool and local snapshot identifier stay in the report.
        return {"candidate_ref": alias, "scope": self.scope, "start_date_bj": self.start,
                "end_date_bj_exclusive": self.end, "metrics": row.aggregate(), "comparison": self.comparison}


def _validated_rows(rows, comparison):
    output = []
    seen = set()
    for row in rows:
        cid, pv, buy, active, buyers = (integer(row[key]) for key in ("category_id", "pv", "buy", "active_uv", "buyer_uv"))
        rate, median_rate = fraction(row["purchase_user_rate"]), comparison["baseline_median"]
        cutoff = fraction(comparison["cutoff_rate"])
        candidate = integer(row["is_candidate"])
        if (cid == 0 or cid in seen or pv < comparison["pv_min"] or active < comparison["active_uv_min"]
                or active == 0 or buyers > min(active, buy)
                or rate != (Decimal(buyers) / active).quantize(RATE_SCALE, ROUND_HALF_UP)
                or candidate != int(Decimal(median_rate) > 0 and rate <= cutoff)):
            raise ValueError("候选输入的 ID、支持度、分子分母、比率或候选标识有冲突。")
        for key, value in comparison.items():
            observed = integer(row[key]) if type(value) is int else fraction(row[key])
            if observed != (value if type(value) is int else Decimal(value)):
                raise ValueError("候选输入的比较基线或阈值不一致。")
        seen.add(cid)
        output.append(Category(cid, pv, buy, active, buyers, rate, bool(candidate)))
    return tuple(output)


def _pool(evidence: Evidence, rows: list[dict]) -> tuple[Category, ...]:
    pool = _validated_rows(rows, evidence.comparison)
    if len(pool) != evidence.pool_count or (median([row.rate for row in pool]) if pool else None) != evidence.median_rate:
        raise ValueError("比较池行数或重算中位数与输入不一致。")
    if {row for row in pool if row.is_candidate} != set(evidence.candidates):
        raise ValueError("比较池的候选与实际候选不一致。")
    return pool


def load_export(path: Path, pool_path: Path | None = None) -> Evidence:
    started = monotonic()
    doc = json.loads(path.read_text(encoding="utf-8-sig"))
    if (doc["snapshot_id"], doc["scope"], doc["start_date_bj"], doc["end_date_bj_exclusive"],
        doc["denominator"], doc["baseline"]) != (
        runner.SNAPSHOT_ID, runner.SAMPLE_SCOPE, runner.PARAMS["start_date"], runner.PARAMS["end_date"],
        DENOMINATOR, BASELINE,
    ) or doc["thresholds"] != THRESHOLDS:
        raise ValueError("导出的快照、窗口或指标口径与 Phase 03 已验收定义不同。")
    rows = doc["candidates"]
    count = integer(doc["baseline_categories"])
    midpoint = fraction(doc["baseline_median"]) if doc["baseline_median"] is not None else None
    if bool(count) != (midpoint is not None) or len(rows) > count:
        raise ValueError("比较池元数据或候选数量不一致。")
    evidence = Evidence("export", doc["snapshot_id"], doc["scope"], doc["start_date_bj"], doc["end_date_bj_exclusive"],
                        count, midpoint, THRESHOLDS["anomaly_pv_min"], THRESHOLDS["anomaly_uv_min"],
                        fraction(THRESHOLDS["anomaly_fraction"]), (), None, 0)
    candidates = _validated_rows(rows, evidence.comparison)
    if any(not row.is_candidate for row in candidates):
        raise ValueError("候选列表含未通过规则的品类。")
    evidence = replace(evidence, candidates=candidates)
    pool = None
    if pool_path is not None:
        with pool_path.open(encoding="utf-8-sig", newline="") as stream:
            pool_rows = list(csv.DictReader(stream))
        if any(row["snapshot_id"] != evidence.snapshot_id or row["scope"] != evidence.scope for row in pool_rows):
            raise ValueError("比较池的快照或范围与候选文件不同。")
        pool = _pool(evidence, pool_rows)
    return replace(evidence, pool=pool, read_seconds=round(monotonic() - started, 3))


def read_database() -> Evidence:
    started = monotonic()
    statement = runner.compose("11_anomaly")
    with runner.connect_application("reader", read_timeout=180) as db, db.cursor() as cur:
        runner.prepare_session(cur)
        runner.assert_complete(cur)
        cur.execute(statement, runner.PARAMS)
        fields = [col[0] for col in cur.description]
        rows = [dict(zip(fields, values, strict=True)) for values in cur.fetchall()]
        db.rollback()
    count = len(rows)
    midpoint = fraction(rows[0]["baseline_median"]) if rows else None
    evidence = Evidence("database", runner.SNAPSHOT_ID, runner.SAMPLE_SCOPE, runner.PARAMS["start_date"], runner.PARAMS["end_date"],
                        count, midpoint, THRESHOLDS["anomaly_pv_min"], THRESHOLDS["anomaly_uv_min"],
                        fraction(THRESHOLDS["anomaly_fraction"]), (), None, 0, sha256(statement.encode()).hexdigest())
    checked = _validated_rows(rows, evidence.comparison)
    evidence = replace(evidence, candidates=tuple(row for row in checked if row.is_candidate))
    return replace(evidence, pool=_pool(evidence, rows), read_seconds=round(monotonic() - started, 3))


def synthetic() -> Evidence:
    rows = tuple(
        Category(cid, pv, buy, active, buyers, Decimal(buyers) / active, cid in (1, 2))
        for cid, pv, buy, active, buyers in (
            (1, 6200, 27, 1600, 24), (2, 24500, 143, 5000, 125),
            (3, 7900, 136, 2000, 125), (4, 16100, 302, 3000, 270),
            (5, 12200, 200, 1800, 180),
        )
    )
    return Evidence("synthetic", "synthetic-phase05-v1", "synthetic_aggregate_fixture", "2025-04-01", "2025-04-10", len(rows),
                    median(row.rate for row in rows), 5000, 1000, Decimal("0.50"),
                    tuple(row for row in rows if row.is_candidate), rows, 0)
