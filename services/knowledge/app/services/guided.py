from __future__ import annotations

import os
import uuid

from app.core.device_provider import DeviceAuth, DeviceContext
from app.core.search import tokenize
from app.schemas.chat import ChatResponse, Statement
from app.schemas.diagnosis import (
    AnswerValue,
    FollowUpAnswer,
    FollowUpQuestion,
    GuidedDiagnosisRequest,
    GuidedDiagnosisResponse,
    GuidedInputSnapshot,
    NewMeasurement,
)
from app.services.rag import RAGService

QUESTION_DEFINITIONS: dict[str, FollowUpQuestion] = {
    "operating_mode": FollowUpQuestion(
        id="operating_mode",
        prompt="设备异常发生时处于什么运行工况？",
        reason="运行工况会影响对温度、振动等异常来源的判断。",
        answer_type="single_choice",
        required=True,
        options=["空载", "加载", "启停", "未知"],
    ),
    "measurement_point": FollowUpQuestion(
        id="measurement_point",
        prompt="异常测点的位置和单位是什么？",
        reason="需要确认测点位置与单位，才能核对现场读数。",
        answer_type="text",
        required=True,
    ),
    "symptom_detail": FollowUpQuestion(
        id="symptom_detail",
        prompt="请描述具体异常现象或报警信息。",
        reason="需要补充异常现象，避免仅凭模糊描述推断结论。",
        answer_type="text",
        required=True,
    ),
    "recent_maintenance": FollowUpQuestion(
        id="recent_maintenance",
        prompt="近期是否做过检修、换件或参数调整？",
        reason="近期维护记录有助于判断异常是否与改动相关。",
        answer_type="text",
        required=False,
    ),
}


MISSING_EVIDENCE_QUESTION = FollowUpQuestion(
    id="missing_evidence",
    prompt=(
        "知识库缺少可核对证据，请补充或上传匹配当前设备型号的"
        "说明书或维修资料。"
    ),
    reason="当前问题没有可引用的文档证据，无法生成有依据的结论。",
    answer_type="text",
    required=False,
)


ANSWERABLE_QUESTIONS: dict[str, FollowUpQuestion] = {
    **QUESTION_DEFINITIONS,
    MISSING_EVIDENCE_QUESTION.id: MISSING_EVIDENCE_QUESTION,
}


class GuidedInputError(Exception):
    """引导诊断的补充回答不符合问题定义。"""


class GuidedDiagnosisService:
    def __init__(
        self, rag: RAGService, min_token_coverage: float | None = None
    ):
        self.rag = rag
        if min_token_coverage is None:
            min_token_coverage = _env_float(
                "GUIDED_MIN_TOKEN_COVERAGE", 0.2
            )
        self.min_token_coverage = min_token_coverage

    def guided_diagnose(
        self,
        request: GuidedDiagnosisRequest,
        auth: DeviceAuth | None = None,
    ) -> GuidedDiagnosisResponse:
        analysis_id = uuid.uuid4().hex
        answered = self._validate_answers(request.answers)
        input_snapshot = GuidedInputSnapshot(
            question=request.question,
            sampled_at=request.sampled_at,
            measurement_point=request.measurement_point,
            operating_mode=request.operating_mode,
            answers=answered,
            new_measurements=list(request.new_measurements),
        )

        device, error = self.rag.get_device_context(
            request.device_id, auth, request.equipment_model
        )
        if error is not None:
            return self._from_chat(
                error,
                analysis_id=analysis_id,
                request=request,
                input_snapshot=input_snapshot,
                questions=[],
            )

        operating_mode = request.operating_mode or self._as_text(
            answered.get("operating_mode")
        )
        measurement_point = request.measurement_point or self._as_text(
            answered.get("measurement_point")
        )
        questions = self._remaining_questions(
            answered, operating_mode, measurement_point
        )
        missing_required = any(question.required for question in questions)

        evidences = self._retrieve(
            device,
            request,
            answered,
            auth,
            operating_mode=operating_mode,
            measurement_point=measurement_point,
        )

        if missing_required and not request.preliminary:
            return self._needs_input(
                request,
                analysis_id=analysis_id,
                input_snapshot=input_snapshot,
                questions=questions,
                evidences=evidences,
            )

        relevant = [
            evidence
            for evidence in evidences
            if self._coverage(request.question, evidence.snippet)
            >= self.min_token_coverage
        ]
        if not relevant:
            return self._needs_verification(
                request,
                analysis_id=analysis_id,
                input_snapshot=input_snapshot,
                questions=questions,
            )

        augmented_question = self._augment_question(request, answered)
        chat = self.rag.diagnose_with_device(
            device,
            request.device_id,
            augmented_question,
            auth=auth,
            sampled_at=request.sampled_at,
            measurement_point=measurement_point,
            operating_mode=operating_mode,
            version=request.version,
        )
        status = (
            "needs_verification" if chat.status == "no_answer" else chat.status
        )
        extra_questions: list[FollowUpQuestion] = []
        if status == "needs_verification":
            extra_questions.append(MISSING_EVIDENCE_QUESTION)
        return self._from_chat(
            chat,
            analysis_id=analysis_id,
            request=request,
            input_snapshot=input_snapshot,
            questions=questions + extra_questions,
            status=status,
        )

    @staticmethod
    def _coverage(question: str, snippet: str) -> float:
        query_tokens = set(tokenize(question))
        if not query_tokens:
            return 0.0
        snippet_tokens = set(tokenize(snippet))
        return len(query_tokens & snippet_tokens) / len(query_tokens)

    def _needs_verification(
        self,
        request: GuidedDiagnosisRequest,
        *,
        analysis_id: str,
        input_snapshot: GuidedInputSnapshot,
        questions: list[FollowUpQuestion],
    ) -> GuidedDiagnosisResponse:
        return GuidedDiagnosisResponse(
            device_id=request.device_id,
            analysis_id=analysis_id,
            parent_analysis_id=request.parent_analysis_id,
            revision=request.revision,
            status="needs_verification",
            answer=(
                "未在知识库中找到足够相关的证据，无法给出有依据的诊断，"
                "请补充或上传匹配资料。"
            ),
            summary="证据不足，待人工核验。",
            questions=list(questions) + [MISSING_EVIDENCE_QUESTION],
            answered_questions=list(request.answers),
            statements=[
                Statement(
                    type="pending",
                    text="缺少可核对的文档证据，尚未生成诊断结论。",
                    source=None,
                    source_ids=[],
                )
            ],
            sources=[],
            evidence_snapshot=[],
            input_snapshot=input_snapshot,
            **self._model_meta(),
        )

    def _validate_answers(
        self, answers: list[FollowUpAnswer]
    ) -> dict[str, AnswerValue]:
        validated: dict[str, AnswerValue] = {}
        for answer in answers:
            if answer.question_id in validated:
                raise GuidedInputError(
                    f"问题 {answer.question_id} 的回答重复"
                )
            definition = ANSWERABLE_QUESTIONS.get(answer.question_id)
            if definition is None:
                raise GuidedInputError(
                    f"未知的问题 ID：{answer.question_id}"
                )
            self._validate_value(definition, answer.value)
            validated[answer.question_id] = answer.value
        return validated

    @staticmethod
    def _validate_value(
        definition: FollowUpQuestion, value: AnswerValue
    ) -> None:
        if definition.answer_type == "text":
            if not isinstance(value, str) or not value.strip():
                raise GuidedInputError(
                    f"问题 {definition.id} 需要非空文本回答"
                )
        elif definition.answer_type == "single_choice":
            if not isinstance(value, str) or value not in definition.options:
                raise GuidedInputError(
                    f"问题 {definition.id} 的取值必须是选项之一"
                )
        elif definition.answer_type == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise GuidedInputError(
                    f"问题 {definition.id} 需要数字回答"
                )
        elif definition.answer_type == "boolean":
            if not isinstance(value, bool):
                raise GuidedInputError(
                    f"问题 {definition.id} 需要布尔回答"
                )
        elif isinstance(value, list) and not all(
            isinstance(item, str) for item in value
        ):
            raise GuidedInputError(
                f"问题 {definition.id} 的回答格式不正确"
            )

    @staticmethod
    def _as_text(value: AnswerValue | None) -> str | None:
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None

    @staticmethod
    def _remaining_questions(
        answered: dict[str, AnswerValue],
        operating_mode: str | None,
        measurement_point: str | None,
    ) -> list[FollowUpQuestion]:
        remaining: list[FollowUpQuestion] = []
        for key, definition in QUESTION_DEFINITIONS.items():
            if key in answered:
                continue
            if key == "operating_mode" and operating_mode:
                continue
            if key == "measurement_point" and measurement_point:
                continue
            remaining.append(definition)
        return remaining

    def _retrieve(
        self,
        device: DeviceContext,
        request: GuidedDiagnosisRequest,
        answered: dict[str, AnswerValue],
        auth: DeviceAuth | None,
        *,
        operating_mode: str | None,
        measurement_point: str | None,
    ):
        parts = [request.question]
        for key in ("symptom_detail", "recent_maintenance", "missing_evidence"):
            value = self._as_text(answered.get(key))
            if value:
                parts.append(value)
        for measurement in request.new_measurements:
            unit = f" {measurement.unit}" if measurement.unit else ""
            parts.append(f"{measurement.name} {measurement.value}{unit}")
        if operating_mode:
            parts.append(operating_mode)
        if measurement_point:
            parts.append(measurement_point)
        return self.rag.kb.search(
            " ".join(parts),
            equipment_model=device.knowledge_model,
            top_k=self.rag.top_k,
            organization_id=auth.organization_id if auth else None,
            version=request.version,
        )

    @staticmethod
    def _augment_question(
        request: GuidedDiagnosisRequest,
        answered: dict[str, AnswerValue],
    ) -> str:
        lines = [request.question]
        details: list[str] = []
        labels = {
            "symptom_detail": "现场补充描述",
            "recent_maintenance": "近期维护记录",
            "missing_evidence": "补充证据说明",
        }
        for key in ("symptom_detail", "recent_maintenance", "missing_evidence"):
            value = answered.get(key)
            if isinstance(value, str) and value.strip():
                details.append(f"{labels[key]}：{value.strip()}")
        measurements = GuidedDiagnosisService._format_measurements(
            request.new_measurements
        )
        if measurements:
            details.append(f"新增现场测点：{measurements}")
        if details:
            lines.append(
                "以下为人工提供的现场信息，未经文档核实，"
                "不得直接作为已验证事实："
            )
            lines.extend(details)
        return "\n".join(lines)

    @staticmethod
    def _format_measurements(
        measurements: list[NewMeasurement],
    ) -> str:
        parts = []
        for item in measurements:
            unit = f" {item.unit}" if item.unit else ""
            parts.append(f"{item.name}={item.value}{unit}")
        return "；".join(parts)

    def _needs_input(
        self,
        request: GuidedDiagnosisRequest,
        *,
        analysis_id: str,
        input_snapshot: GuidedInputSnapshot,
        questions: list[FollowUpQuestion],
        evidences,
    ) -> GuidedDiagnosisResponse:
        prompts = "；".join(question.prompt for question in questions)
        return GuidedDiagnosisResponse(
            device_id=request.device_id,
            analysis_id=analysis_id,
            parent_analysis_id=request.parent_analysis_id,
            revision=request.revision,
            status="needs_input",
            answer=f"为给出有依据的诊断，请先补充以下现场信息：{prompts}",
            summary="信息不足，待补充现场信息。",
            questions=questions,
            answered_questions=list(request.answers),
            statements=[
                Statement(
                    type="pending",
                    text="缺少必要现场信息，尚未生成诊断结论。",
                    source=None,
                    source_ids=[],
                )
            ],
            sources=evidences,
            evidence_snapshot=evidences,
            input_snapshot=input_snapshot,
            **self._model_meta(),
        )

    def _from_chat(
        self,
        chat: ChatResponse,
        *,
        analysis_id: str,
        request: GuidedDiagnosisRequest,
        input_snapshot: GuidedInputSnapshot,
        questions: list[FollowUpQuestion],
        status: str | None = None,
    ) -> GuidedDiagnosisResponse:
        return GuidedDiagnosisResponse(
            device_id=chat.device_id,
            analysis_id=analysis_id,
            parent_analysis_id=request.parent_analysis_id,
            revision=request.revision,
            status=status or chat.status,
            answer=chat.answer,
            summary=chat.summary,
            questions=questions,
            answered_questions=list(request.answers),
            statements=chat.statements,
            sources=chat.sources,
            conflicts=chat.conflicts,
            verification_suggestions=chat.verification_suggestions,
            evidence_snapshot=chat.sources,
            input_snapshot=input_snapshot,
            is_mock=chat.is_mock,
            device_source=chat.device_source,
            is_demo=chat.is_demo,
            model_provider=chat.model_provider,
            model_name=chat.model_name,
            input_tokens=chat.input_tokens,
            output_tokens=chat.output_tokens,
            total_tokens=chat.total_tokens,
        )

    def _model_meta(self) -> dict[str, object]:
        source = getattr(self.rag.device_provider, "source", "unknown")
        return {
            "is_mock": self.rag.llm.is_mock,
            "device_source": source,
            "is_demo": self.rag.llm.is_mock or source != "http",
            "model_provider": getattr(self.rag.llm, "name", "unknown"),
            "model_name": getattr(self.rag.llm, "name", "unknown"),
        }


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default
