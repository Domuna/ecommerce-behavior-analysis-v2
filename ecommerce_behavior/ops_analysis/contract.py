"""Constrain model claims to source values and reviewable operational plans."""

import json
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .sources import canonical

PROMPT_VERSION = "ops-analysis-v1"
FACTS = ("pv", "buy", "buyer_uv", "active_uv", "purchase_user_rate", "baseline_median", "cutoff_rate")


@dataclass(frozen=True)
class Plan:
    cause: str
    data: str
    method: str
    action: str
    evaluation: str


PLANS = {
    "traffic_mix": Plan(
        "流量来源或浏览意图的构成可能与比较池不同。",
        "流量入口、活动标记及同口径的品类活跃和购买用户计数。",
        "按入口和活动期分层，比较同入口下的去重购买用户比及样本支持度。",
        "若入口差异得到验证，选择可对照入口，小范围测试更匹配的商品推荐。",
        "主指标为同入口品类购买用户比，护栏为活跃用户支持度和曝光量。",
    ),
    "product_info": Plan(
        "商品信息与浏览者需求可能不够匹配，现有日志无法区分。",
        "商品页版本、展示内容、同商品行为序列与分流记录。",
        "在可比流量下核查页面版本差异，预先确定样本量和严格路径定义。",
        "确认信息差异后，先选一组商品测试规格、使用场景或商品说明改版。",
        "主指标为同商品有序浏览后购买率，护栏为样本支持度。",
    ),
    "offer_friction": Plan(
        "优惠展示或价格信息可能影响购买决策，当前未观察到价格和折扣。",
        "同商品、同时间的展示价格、优惠可用性、入口和购买行为。",
        "在同商品和同入口内比较优惠可用组与可比对照组，检查活动期混杂。",
        "确认优惠展示问题后，先测试在商品页清晰展示适用规则。",
        "主指标为同范围有序购买率，护栏为优惠使用错误率及有效曝光。",
    ),
    "availability": Plan(
        "可售性或履约条件可能限制购买，当前缺少库存与物流证据。",
        "按商品和时段的库存、可发货状态、配送承诺及相关行为。",
        "用相同商品和时段连接可售状态与行为，检查缺货或配送限制组与对照组。",
        "定位可售或配送摩擦后，对受影响商品测试可售替代推荐或更清晰的配送提示。",
        "主指标为可比商品有序购买率，护栏为可售曝光比例和配送提示错误率。",
    ),
    "measurement": Plan(
        "购买埋点覆盖或统计口径可能与其他品类不同。",
        "购买事件采集覆盖、事件链路日志和可匿名对账的业务侧去重计数。",
        "按同一窗口与去重规则进行链路核对，检查漏报及异常重复。",
        "先核对分母及购买事件采集，确认差异后再启动运营试验。",
        "主指标为事件采集对账差异率，护栏为起止时间及去重口径一致性。",
    ),
}

PlanID = Literal["traffic_mix", "product_info", "offer_friction", "availability", "measurement"]
Metric = Literal["pv", "buy", "buyer_uv", "active_uv", "purchase_user_rate", "baseline_median", "cutoff_rate"]


class Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Fact(Record):
    metric: Metric
    value: str = Field(pattern=r"^(0|[1-9][0-9]{0,19})(\.[0-9]{1,30})?$")


class Cause(Record):
    plan_id: PlanID
    evidence: list[Metric] = Field(min_length=1, max_length=3)


class Diagnosis(Record):
    candidate_ref: str = Field(pattern=r"^C0[1-3]$")
    verified_facts: list[Fact] = Field(min_length=len(FACTS), max_length=len(FACTS))
    possible_causes: list[Cause] = Field(min_length=1, max_length=2)
    hypotheses_to_test: list[PlanID] = Field(min_length=1, max_length=2)
    actions: list[PlanID] = Field(min_length=1, max_length=2)


class InvalidDiagnosis(ValueError):
    """Error with a fixed public code. Raw model output remains private."""


def fact_values(context: dict) -> dict:
    values = context["metrics"] | context["comparison"]
    return {key: str(values[key]) for key in FACTS}


def _duplicate_keys(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def validate(content: str, context: dict) -> Diagnosis:
    if not content or not content.strip():
        raise InvalidDiagnosis("empty_response")
    if len(content) > 12_000:
        raise InvalidDiagnosis("response_too_large")
    try:
        parsed = json.loads(content, object_pairs_hook=_duplicate_keys)
    except (ValueError, RecursionError):
        raise InvalidDiagnosis("invalid_json") from None
    try:
        result = Diagnosis.model_validate(parsed)
    except ValidationError:
        raise InvalidDiagnosis("invalid_fields") from None
    if result.candidate_ref != context["candidate_ref"]:
        raise InvalidDiagnosis("candidate_mismatch")
    expected = fact_values(context)
    actual = {fact.metric: fact.value for fact in result.verified_facts}
    if actual.keys() != expected.keys() or any(Decimal(actual[key]) != Decimal(value) for key, value in expected.items()):
        raise InvalidDiagnosis("fact_mismatch")
    causes = [item.plan_id for item in result.possible_causes]
    if (len(set(causes)) != len(causes)
            or result.hypotheses_to_test != causes or result.actions != causes
            or any(len(set(item.evidence)) != len(item.evidence) for item in result.possible_causes)):
        raise InvalidDiagnosis("invalid_evidence_links")
    # Reports always render source values, including canonical precision.
    return result.model_copy(update={"verified_facts": [Fact(metric=key, value=value) for key, value in expected.items()]})


def _response(context: dict, plans: list[str]) -> dict:
    return {
        "candidate_ref": context["candidate_ref"],
        "verified_facts": [{"metric": key, "value": value} for key, value in fact_values(context).items()],
        "possible_causes": [
            {"plan_id": plan, "evidence": ["purchase_user_rate", "baseline_median"]} for plan in plans
        ],
        "hypotheses_to_test": plans,
        "actions": plans,
    }


def mock(context: dict) -> str:
    first = "traffic_mix" if context["metrics"]["pv"] >= context["comparison"]["pv_min"] * 5 else "measurement"
    return canonical(_response(context, [first, "product_info"]))


def messages(context: dict) -> list[dict]:
    catalog = {key: value.cause for key, value in PLANS.items()}
    system = (
        "你负责安排电商异常品类的后续验证。输入是聚合数据。输出一个 json 对象，字段和类型必须与示例一致。"
        "candidate_ref 和 verified_facts 逐项复制输入，数值使用字符串，所有七项各出现一次。"
        "从允许的计划中选一到两项，优先考虑当前支持度、差值和可证伪性。evidence 填对应事实字段名。"
        "按同一优先级在 hypotheses_to_test 和 actions 中各填一遍所选 plan_id。"
        "候选原因仅为假设，数据没有价格、库存、物流或质量证据。不要添加自由文本或自造其他字段。"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": canonical({"input": context, "metric": "buyer_uv / active_uv, unordered",
                                                "comparison": "unweighted median for eligible categories",
                                                "plan_catalog": catalog, "json_example": _response(context, ["measurement"])})},
    ]


def expand(result: Diagnosis) -> dict:
    """Attach controlled Chinese prose to validated fact and plan references."""
    def section(ids, fields):
        return [{"plan_id": key, **{name: asdict(PLANS[key])[name] for name in fields}} for key in ids]

    causes = section([item.plan_id for item in result.possible_causes], ("cause",))
    for row, cause in zip(causes, result.possible_causes, strict=True):
        row["evidence"] = cause.evidence
    return {
        "verified_facts": [fact.model_dump() for fact in result.verified_facts],
        "possible_causes": causes,
        "hypotheses_to_test": section(result.hypotheses_to_test, ("data", "method")),
        "actions": section(result.actions, ("action", "evaluation")),
    }
