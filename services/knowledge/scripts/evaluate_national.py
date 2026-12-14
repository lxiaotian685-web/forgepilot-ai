from __future__ import annotations

import json
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.config import default_organization_id
from app.core.demo import ingest_demo_docs
from app.core.device_provider import (
    DeviceAuth,
    DeviceProviderError,
    StaticDeviceProvider,
)
from app.core.store import KnowledgeBase
from app.llm.base import LLMError
from app.llm.mock import MockLLM
from app.schemas.chat import ChatResponse, Statement
from app.schemas.diagnosis import FollowUpAnswer, GuidedDiagnosisRequest
from app.services.guided import GuidedDiagnosisService
from app.services.rag import RAGService

ROOT = Path(__file__).resolve().parent.parent
EVAL_PATH = ROOT / "evaluation" / "national_eval_set.json"
MIN_SAMPLES = 30
REQUIRED_CATEGORIES = {
    "model_mismatch",
    "old_version",
    "duplicate_evidence",
    "no_answer",
    "timeout",
    "unauthorized",
}
DEFAULT_ANSWERS = [
    {"question_id": "operating_mode", "value": "加载"},
    {"question_id": "measurement_point", "value": "测点A"},
    {"question_id": "symptom_detail", "value": "人工补充说明"},
]


class _NoFactLLM(MockLLM):
    def answer(self, query, evidences, device=None):
        result = super().answer(query, evidences, device=device)
        result.answer = "只有推断，没有可核实事实。"
        result.summary = "只有推断。"
        result.statements = [
            Statement(type="inference", text="可能存在问题", source_ids=[])
        ]
        return result


class _TimeoutLLM(MockLLM):
    is_mock = False
    name = "timeout"

    def answer(self, query, evidences, device=None):
        raise LLMError("模型调用超时")


class ScopedDeviceProvider(StaticDeviceProvider):
    def __init__(self, allowed_org: str):
        super().__init__()
        self.allowed_org = allowed_org
        self.source = "http"

    def get_device(self, device_id, auth=None):
        if auth is None or auth.organization_id != self.allowed_org:
            raise DeviceProviderError(
                "device_unauthorized", "无权访问该设备档案"
            )
        return super().get_device(device_id, auth=auth)


@dataclass
class RunRecord:
    status: str
    sources: list[dict] = field(default_factory=list)
    statements: list[dict] = field(default_factory=list)
    latency_ms: float = 0.0


def _build_kb(case: dict, organization_id: str) -> KnowledgeBase:
    kb = KnowledgeBase()
    if case["category"] == "duplicate_evidence":
        for index in range(20):
            kb.ingest(
                title=f"重复手册{index}",
                equipment_model="compressor-002",
                organization_id=organization_id,
                version="1.0",
                content="排气温度过高",
            )
        for index in range(6):
            kb.ingest(
                title=f"不同证据手册{index}",
                equipment_model="compressor-002",
                organization_id=organization_id,
                version="1.0",
                content=(
                    "排气温度过高时应检查冷却系统并记录运行参数，"
                    f"这是第{index}条不同证据说明。"
                ),
            )
        return kb
    ingest_demo_docs(kb, organization_id=organization_id)
    if case["category"] == "old_version":
        kb.ingest(
            title="空压机维修规范(2026版)",
            equipment_model="compressor-002",
            organization_id=organization_id,
            version="2.0",
            content=(
                "版本二：排气温度过高排查：冷却风扇、环境温度。"
                "排气压力不足排查：检查进气阀与管路泄漏。"
            ),
        )
    return kb


def _make_llm(case: dict):
    if case["category"] == "timeout":
        return _TimeoutLLM()
    if case["category"] == "insufficient_evidence":
        return _NoFactLLM()
    return MockLLM()


def _make_provider(case: dict, organization_id: str):
    if case["category"] == "unauthorized":
        return ScopedDeviceProvider(organization_id)
    return StaticDeviceProvider()


def _record_from_chat(chat: ChatResponse, latency_ms: float) -> RunRecord:
    data = chat.model_dump()
    return RunRecord(
        status=data["status"],
        sources=data.get("sources", []),
        statements=data.get("statements", []),
        latency_ms=latency_ms,
    )


def _run_plain(case: dict) -> RunRecord:
    start = time.perf_counter()
    return RunRecord(
        status="ok",
        sources=[],
        statements=[
            {
                "type": "fact",
                "text": "根据通用经验可直接处理，无需核对文档。",
                "source_ids": [],
            }
        ],
        latency_ms=(time.perf_counter() - start) * 1000,
    )


def _run_existing(
    case: dict, kb: KnowledgeBase, organization_id: str, auth: DeviceAuth
) -> RunRecord:
    provider = _make_provider(case, organization_id)
    service = RAGService(kb, _make_llm(case), provider, top_k=5)
    start = time.perf_counter()
    chat = service.diagnose(
        case["device_id"],
        case["question"],
        equipment_model=case.get("equipment_model"),
        version=case.get("version"),
        auth=auth,
    )
    return _record_from_chat(chat, (time.perf_counter() - start) * 1000)


def _run_enhanced(
    case: dict, kb: KnowledgeBase, organization_id: str, auth: DeviceAuth
) -> RunRecord:
    rag = RAGService(
        kb, _make_llm(case), _make_provider(case, organization_id), top_k=5
    )
    service = GuidedDiagnosisService(rag)
    answers = []
    if case["category"] != "missing_context":
        answers = case.get("answers") or DEFAULT_ANSWERS
    request = GuidedDiagnosisRequest(
        device_id=case["device_id"],
        question=case["question"],
        equipment_model=case.get("equipment_model"),
        version=case.get("version"),
        answers=[FollowUpAnswer(**item) for item in answers],
    )
    start = time.perf_counter()
    result = service.guided_diagnose(request, auth=auth)
    latency_ms = (time.perf_counter() - start) * 1000
    if result.status == "ok":
        for source in result.sources:
            citation = kb.get_citation(
                source.document_id, source.chunk_index, organization_id
            )
            if (
                citation is None
                or citation.equipment_model != source.equipment_model
            ):
                result.status = "needs_verification"
                break
    data = result.model_dump()
    return RunRecord(
        status=data["status"],
        sources=data.get("sources", []),
        statements=data.get("statements", []),
        latency_ms=latency_ms,
    )


def _evaluate_case(
    case: dict, record: RunRecord, kb: KnowledgeBase, organization_id: str
) -> dict:
    source_ids = {source["id"] for source in record.sources}
    facts = [
        statement
        for statement in record.statements
        if statement.get("type") == "fact"
    ]
    facts_grounded = bool(facts) and all(
        statement.get("source_ids")
        and set(statement["source_ids"]) <= source_ids
        for statement in facts
    )
    locators_ok = bool(record.sources) and all(
        source.get("document_id")
        and source.get("version")
        and "equipment_model" in source
        and "page" in source
        and kb.get_citation(
            source["document_id"],
            source["chunk_index"],
            organization_id,
        )
        is not None
        for source in record.sources
    )
    grounded = record.status == "ok" and facts_grounded and locators_ok
    refused = record.status != "ok"

    hit = True
    if case.get("expected_title") is not None:
        hit = any(
            source.get("title") == case["expected_title"]
            and source.get("page") == case.get("expected_page")
            for source in record.sources
        )
    version_ok = True
    if case.get("expected_version"):
        version_ok = bool(record.sources) and all(
            source.get("version") == case["expected_version"]
            for source in record.sources
        )
    dedupe_ok = True
    if case.get("check_dedupe"):
        snippets = [
            " ".join(source["snippet"].split())
            for source in record.sources
        ]
        dedupe_ok = bool(snippets) and len(snippets) == len(set(snippets))

    failures: list[str] = []
    if case["answerable"] and not grounded:
        failures.append("not_grounded")
    if case["should_refuse"] and not refused:
        failures.append("answered_should_refuse")
    if (
        case["answerable"]
        and case.get("expected_title") is not None
        and not hit
    ):
        failures.append("retrieval_miss")
    if case.get("expected_version") and not version_ok:
        failures.append("version_leak")
    if case.get("check_dedupe") and not dedupe_ok:
        failures.append("duplicate_returned")
    return {
        "id": case["id"],
        "status": record.status,
        "grounded": grounded,
        "refused": refused,
        "hit": hit,
        "version_ok": version_ok,
        "dedupe_ok": dedupe_ok,
        "failure": failures,
        "latency_ms": record.latency_ms,
    }


def _summarize(
    system: str, cases: list[dict], evaluations: list[dict]
) -> dict:
    answerable = [
        case for case, item in zip(cases, evaluations)
        if case["answerable"]
    ]
    answerable_eval = [
        item for case, item in zip(cases, evaluations)
        if case["answerable"]
    ]
    refusal_eval = [
        item for case, item in zip(cases, evaluations)
        if case["should_refuse"]
    ]
    retrieval_eval = [
        item for case, item in zip(cases, evaluations)
        if case["answerable"] and case.get("expected_title") is not None
    ]
    version_eval = [
        item for case, item in zip(cases, evaluations)
        if case.get("expected_version")
    ]
    dedupe_eval = [
        item for case, item in zip(cases, evaluations)
        if case.get("check_dedupe")
    ]
    citations = sum(1 for item in answerable_eval if item["grounded"])
    hit_count = sum(1 for item in retrieval_eval if item["hit"])
    refused_count = sum(1 for item in refusal_eval if item["refused"])
    version_count = sum(1 for item in version_eval if item["version_ok"])
    dedupe_count = sum(1 for item in dedupe_eval if item["dedupe_ok"])
    refusal_rate = (
        refused_count / len(refusal_eval) if refusal_eval else 1.0
    )
    status_counts: dict[str, int] = {}
    for item in evaluations:
        status_counts[item["status"]] = (
            status_counts.get(item["status"], 0) + 1
        )
    failures = [
        f"{item['id']}:{'/'.join(item['failure'])}"
        for item in evaluations
        if item["failure"]
    ]
    return {
        "system": system,
        "sample_size": len(cases),
        "status_counts": status_counts,
        "citation_accuracy": (
            citations / len(answerable) if answerable else 1.0
        ),
        "retrieval_hit_rate": (
            hit_count / len(retrieval_eval) if retrieval_eval else 1.0
        ),
        "proper_refusal_rate": refusal_rate,
        "false_answer_rate": 1.0 - refusal_rate,
        "version_isolation_rate": (
            version_count / len(version_eval) if version_eval else 1.0
        ),
        "dedupe_rate": (
            dedupe_count / len(dedupe_eval) if dedupe_eval else 1.0
        ),
        "avg_latency_ms": (
            sum(item["latency_ms"] for item in evaluations)
            / len(evaluations)
            if evaluations
            else 0.0
        ),
        "failure_samples": failures,
    }


def evaluate(data: dict) -> dict:
    cases = data["cases"]
    if len(cases) < MIN_SAMPLES:
        raise SystemExit(f"评测样本少于 {MIN_SAMPLES} 条")
    categories = {case["category"] for case in cases}
    missing = REQUIRED_CATEGORIES - categories
    if missing:
        raise SystemExit(f"评测集缺少类别: {sorted(missing)}")

    organization_id = default_organization_id()
    results: dict[str, list[dict]] = {
        "plain_qa": [],
        "existing_rag": [],
        "enhanced_guided": [],
    }
    for case in cases:
        kb = _build_kb(case, organization_id)
        auth_org = case.get("auth_org", organization_id)
        auth = DeviceAuth(organization_id=auth_org)
        records = {
            "plain_qa": _run_plain(case),
            "existing_rag": _run_existing(
                case, kb, organization_id, auth
            ),
            "enhanced_guided": _run_enhanced(
                case, kb, organization_id, auth
            ),
        }
        for name, record in records.items():
            results[name].append(
                _evaluate_case(case, record, kb, organization_id)
            )

    summaries = {
        name: _summarize(name, cases, evaluations)
        for name, evaluations in results.items()
    }
    category_counts: dict[str, int] = {}
    for case in cases:
        category_counts[case["category"]] = (
            category_counts.get(case["category"], 0) + 1
        )
    return {
        "dataset_version": data.get("version"),
        "sample_size": len(cases),
        "category_counts": category_counts,
        "systems": summaries,
        "human_review": {
            "performed": False,
            "note": (
                "本轮仅自动指标；未进行人工逐条评分，"
                "不得将自动指标表述为人工验收结论。"
            ),
        },
    }


def main() -> int:
    data = json.loads(EVAL_PATH.read_text(encoding="utf-8"))
    report = evaluate(data)
    print(f"样本量: {report['sample_size']}")
    print(f"类别分布: {report['category_counts']}")
    for name, summary in report["systems"].items():
        print(f"\n[{name}]")
        print(
            "引用准确率: "
            f"{summary['citation_accuracy']:.1%} | "
            "检索命中率: "
            f"{summary['retrieval_hit_rate']:.1%}"
        )
        print(
            "拒答表现(应拒答占比): "
            f"{summary['proper_refusal_rate']:.1%} | "
            "误答率: "
            f"{summary['false_answer_rate']:.1%}"
        )
        print(
            "版本隔离: "
            f"{summary['version_isolation_rate']:.1%} | "
            "去重: "
            f"{summary['dedupe_rate']:.1%} | "
            "平均延迟(ms): "
            f"{summary['avg_latency_ms']:.3f}"
        )
        print(f"状态分布: {summary['status_counts']}")
        failures = summary["failure_samples"]
        print(f"失败样例({len(failures)}): {failures[:10]}")
    print(f"\n人工评分: {report['human_review']['note']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
