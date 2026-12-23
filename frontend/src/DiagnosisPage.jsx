import { useEffect, useRef, useState } from "react";
import { Button } from "@fluentui/react-components";
import { BookOpen24Regular, Play24Regular, Pulse24Regular } from "@fluentui/react-icons";
import { buildDemoMeasurementQuestion, createDemoDiagnosisOrder, demoEvidenceSources, diagnosisStatuses, requestDiagnosis, summarizeDiagnosis } from "./services/diagnosis";
import { requestAgent } from "./services/agent.js";
import { dispatchDiagnosisVerification, loadDiagnosisAudit, saveDiagnosis } from "./services/workflow";
import { loadDeviceParameters } from "./services/api.js";
import { buildMeasurementQuestion } from "./services/measurementPrompt.js";
import BelowSelect from "./BelowSelect.jsx";
import { printDiagnosisReport } from "./services/diagnosisReport.js";
import { getKnowledgeDocument } from "./services/knowledgeApi.js";
import ImageReportInput from "./ImageReportInput.jsx";
import DiagnosisHistory from "./DiagnosisHistory.jsx";
import { guidedDiagnosis, appendVersion } from "./services/nationalApi.js";
import { normalizeDiagnosis } from "./services/diagnosis.js";
import { diagnosisEvidenceSnapshot } from "./services/workflow.js";
import "./diagnosis.css";

const types = { fact: "文档陈述", inference: "模型推断", pending: "待验证" };

export default function DiagnosisPage({ devices, session, initialDeviceId = "AC-07", initialQuestion = "", demoOwners = [], demoOrders = [], onDemoOrderCreated, onChanged, onViewOrders }) {
  const [deviceId, setDeviceId] = useState(initialDeviceId);
  const [question, setQuestion] = useState(initialQuestion || (session?.isPreview ? "现场巡检发现驱动端异响，振动在慢升速过程中明显加剧。需要核对哪些证据？" : ""));
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [activeSource, setActiveSource] = useState(null);
  const [sourceDetail, setSourceDetail] = useState(null);
  const [sourceError, setSourceError] = useState("");
  const [rounds, setRounds] = useState([]);
  const [followup, setFollowup] = useState("");
  const [resultContext, setResultContext] = useState({});
  const [answers, setAnswers] = useState({});
  const [historyRefresh, setHistoryRefresh] = useState(0);
  const activeDraft = useRef(null);
  const [diagnosisContext, setDiagnosisContext] = useState({ sampledAt: "", measurementPoint: "", operatingMode: "" });
  const [riskLevel, setRiskLevel] = useState("");
  const [assignedOwner, setAssignedOwner] = useState(demoOwners[0] || "");
  const [workflowBusy, setWorkflowBusy] = useState(false);
  const [savedDiagnosis, setSavedDiagnosis] = useState(null);
  const [confirmedOrder, setConfirmedOrder] = useState(null);
  const [auditEvents, setAuditEvents] = useState([]);
  const [workflowMessage, setWorkflowMessage] = useState("");
  const [agentTrace, setAgentTrace] = useState(null);
  const request = useRef(null);
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    setSourceDetail(null); setSourceError("");
    if (!activeSource || session?.isPreview || !result) return;
    const selected = result.sources.find(s => s.key === activeSource);
    if (!selected) return;
    let active = true;
    getKnowledgeDocument(session, selected.document_id).then(detail => {
      if (active) setSourceDetail(detail);
    }).catch(failure => { if (active) setSourceError(`无法读取授权原文：${failure.message}`); });
    return () => { active = false; };
  }, [activeSource, result, session]);
  useEffect(() => {
    if (initialDeviceId) setDeviceId(initialDeviceId);
    if (initialQuestion) setQuestion(initialQuestion);
  }, [initialDeviceId, initialQuestion]);

  function clearResult() {
    setResult(null);
    setError("");
    setActiveSource(null);
    setRiskLevel("");
    setSavedDiagnosis(null);
    setConfirmedOrder(null);
    setAuditEvents([]);
    setWorkflowMessage("");
    setAgentTrace(null);
  }

  async function persistDiagnosis() {
    if (workflowBusy) return;
    setWorkflowBusy(true);
    setWorkflowMessage("");
    try {
      if (session?.isPreview) {
        if (!["low", "medium", "high"].includes(riskLevel)) throw new Error("请先选择人工风险等级。");
        const saved = { id: `DEMO-DIAG-${Date.now()}`, riskLevel };
        setSavedDiagnosis(saved);
        setWorkflowMessage(`演示 AI 初步分析 ${saved.id} 已保留在本次会话，未写入服务器。`);
        return;
      }
      let saved;
      if (activeDraft.current?.id) {
        const version = await appendVersion(session, activeDraft.current.id, {
          parentVersion: activeDraft.current.version, question, conclusion: result.answer, riskLevel,
          evidence: diagnosisEvidenceSnapshot(result, resultContext), inputs: result.input_snapshot || resultContext,
          evidenceIds: result.sources.map(s => s.id), analysis: result, modelSource: result.model_name || "c-rag-api", confidence: null,
        });
        saved = { id: activeDraft.current.id, version: version.version };
      } else saved = await saveDiagnosis({ deviceId, question, result, riskLevel, diagnosisContext: resultContext, session });
      activeDraft.current = { id: saved.id, version: saved.version || 1 };
      setHistoryRefresh(value => value + 1);
      setSavedDiagnosis(saved);
      setWorkflowMessage(`AI 初步分析 ${saved.id} 已保存，可派发现场核验工单。`);
    } catch (failure) {
      setWorkflowMessage(failure.message || "AI 初步分析保存失败。");
    } finally {
      setWorkflowBusy(false);
    }
  }

  async function dispatchVerificationOrder() {
    if (workflowBusy || !savedDiagnosis?.id) return;
    setWorkflowBusy(true);
    setWorkflowMessage("");
    try {
      if (session?.isPreview) {
        const order = createDemoDiagnosisOrder({ deviceId, riskLevel, owner: assignedOwner, diagnosisId: savedDiagnosis.id, answer: result.answer, verificationItems });
        onDemoOrderCreated?.(order);
        setConfirmedOrder(order);
        setWorkflowMessage(`演示现场核验工单 ${order.id} 已加入本次会话；完成前不代表诊断已确认。`);
        return;
      }
      const dispatched = await dispatchDiagnosisVerification({
        diagnosisId: savedDiagnosis.id,
        title: `${deviceId} 现场诊断核验`,
        description: [`AI 初步分析：${result.summary || result.answer}`, "现场核验任务：", ...verificationItems.map((item, index) => `${index + 1}. ${item}`)].join("\n"),
        priority: riskLevel === "high" ? "P1 紧急" : riskLevel === "medium" ? "P2 高" : "P3 中",
        expectedVersion: savedDiagnosis.version || 1,
        verificationItems: [...new Set(verificationItems)].slice(0, 50).map(name => ({ name: name.slice(0, 255) })),
        session,
      });
      setSavedDiagnosis(dispatched.diagnosis);
      setConfirmedOrder(dispatched.workOrder);
      activeDraft.current = null;
      setWorkflowMessage(`现场核验工单 ${dispatched.workOrder.id} 已派发；工单验收前诊断仍未确认。`);
      try { await onChanged?.(); } catch { setWorkflowMessage(`现场核验工单 ${dispatched.workOrder.id} 已派发，但总览刷新失败，请刷新工单列表。`); }
      let events = [];
      try {
        events = await loadDiagnosisAudit({ diagnosisId: savedDiagnosis.id, session });
      } catch (auditFailure) {
        setWorkflowMessage(`现场核验工单 ${dispatched.workOrder.id} 已生成。审计记录暂无法读取：${auditFailure.message}`);
      }
      setAuditEvents(events);
      if (events.length) setWorkflowMessage(`现场核验工单 ${dispatched.workOrder.id} 已生成，并核对 ${events.length} 条相关审计记录。`);
    } catch (failure) {
      setWorkflowMessage(failure.message || "现场核验工单派发失败。");
    } finally {
      setWorkflowBusy(false);
    }
  }

  async function runDiagnosis(nextQuestion, context = diagnosisContext, nextAnswers = answers) {
    if (busy) return;
    const controller = new AbortController();
    request.current = controller;
    clearResult();
    setBusy(true);
    try {
      const response = session?.isPreview
        ? await requestDiagnosis({ deviceId, question: nextQuestion, context, signal: controller.signal, session })
        : { ...normalizeDiagnosis(await guidedDiagnosis(session, {
          preliminary: true,
          device_id: deviceId, question: nextQuestion, sampled_at: context.sampledAt || null,
          measurement_point: context.measurementPoint || null, operating_mode: context.operatingMode || null,
          answers: Object.entries(nextAnswers).filter(([, value]) => value !== "").map(([question_id, value]) => ({ question_id, value })),
          parent_analysis_id: rounds.at(-1)?.result.analysis_id || null, revision: Math.min(rounds.length + 1, 1000),
        }, controller.signal), deviceId), transport: "api" };
      if (!controller.signal.aborted) {
        setResult(response);
        setResultContext({ ...context });
        setRounds(current => [...current, { deviceId, question: nextQuestion, result: response, context: { ...context }, at: new Date().toLocaleString() }].slice(-10));
        setActiveSource(response.sources[0]?.key || null);
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure.message || "诊断服务不可用，请检查网络后重试。");
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  async function diagnose(event) {
    event.preventDefault();
    await runDiagnosis(question);
  }

  async function diagnoseFromMeasurements() {
    if (busy || !session?.accessToken) return;
    setBusy(true);
    setError("");
    try {
      const measurements = await loadDeviceParameters(deviceId, session.accessToken);
      const nextQuestion = buildMeasurementQuestion(deviceId, measurements);
      setQuestion(nextQuestion);
      const latest = measurements.map((item) => item.recordedAt).filter(Boolean).sort().at(-1);
      const nextContext = { ...diagnosisContext, sampledAt: latest ? latest.slice(0, 16) : diagnosisContext.sampledAt, measurementPoint: measurements.length ? `${deviceId} 设备参数接口（${measurements.map((item) => `${item.name} ${item.unit || "无单位"}`).join("、")}）` : diagnosisContext.measurementPoint };
      setDiagnosisContext(nextContext);
      setBusy(false);
      await runDiagnosis(nextQuestion, nextContext);
    } catch (failure) { setBusy(false); setError(failure.message); }
  }

  async function diagnoseFromDemoMeasurements() {
    try {
      const nextQuestion = buildDemoMeasurementQuestion(deviceId);
      setQuestion(nextQuestion);
      const nextContext = { ...diagnosisContext, sampledAt: "2026-05-18T17:44", measurementPoint: `${deviceId} 演示测点（振动 mm/s、温度 °C）` };
      setDiagnosisContext(nextContext);
      await runDiagnosis(nextQuestion, nextContext);
    } catch (failure) { setError(failure.message); }
  }

  async function runAgent() {
    if (busy) return;
    const controller = new AbortController();
    request.current = controller;
    clearResult();
    setBusy(true);
    try {
      let analysisQuestion = question;
      try {
        const measured = session?.isPreview ? buildDemoMeasurementQuestion(deviceId) : buildMeasurementQuestion(deviceId, await loadDeviceParameters(deviceId, session.accessToken));
        analysisQuestion = `${question}\n\n设备测点上下文：\n${measured}`.slice(0, 2000);
      } catch { /* Keep the user's question when measurements are unavailable. */ }
      if (controller.signal.aborted) return;
      const response = await requestAgent({ deviceId, question: analysisQuestion, context: diagnosisContext, session, orders: demoOrders, signal: controller.signal });
      if (!controller.signal.aborted) {
        setAgentTrace(response);
        if (response.diagnosis) {
          setResult(response.diagnosis);
          setResultContext({ ...diagnosisContext });
          setActiveSource(response.diagnosis.sources[0]?.key || null);
        } else setError("设备校验失败，Agent 已停止后续工具调用。");
      }
    } catch (failure) {
      if (!controller.signal.aborted) setError(failure.message || "Agent 服务不可用。");
    } finally {
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  const previewSources = session?.isPreview ? demoEvidenceSources(deviceId).map((item) => ({ ...item, key: item.id })) : [];
  const displaySources = result?.sources?.length ? result.sources : previewSources;
  const source = displaySources.find((item) => item.key === activeSource) || displaySources[0];
  const origin = !result ? (session?.isPreview ? "本地演示资料 · 尚未调用模型或 RAG 服务" : "尚未生成结果") : result.transport === "local-demo"
    ? "虚构测点与规则演示 · 未调用模型或真实 RAG" : result.is_mock ? "服务端模拟或降级结果 · 非真实模型诊断" : "服务端标记为真实模型 · 仍需人工核验";
  const pending = result?.statements.filter((item) => item.type === "pending") || [];
  const suggestions = result?.verification_suggestions || [];
  const selectedDevice = devices.find((item) => item.id === deviceId);
  const preparedCount = Object.values(diagnosisContext).filter((value) => value.trim()).length;
  const resultSummary = summarizeDiagnosis(result);
  const verificationItems = [
    ...pending.map((item) => item.text),
    ...suggestions.map((item) => `${item.missing_evidence}：${item.to_verify}`),
  ];

  return <>
    <header className="page-header"><div><h1>诊断工作台</h1><p>先核对证据，再形成判断。诊断建议不能替代现场专业确认。</p></div></header>
    <div className="diagnostic-origin" role="status"><Pulse24Regular /><span>{origin}</span><span>不自动操作设备或创建工单</span></div>
    <div className="grounded-layout">
      <aside className="panel grounded-input">
        <h2>现场信息</h2>
        <ImageReportInput session={session} disabled={busy} onConfirm={text => { activeDraft.current = null; setAnswers({}); setQuestion(current => `${current}\n${text}`.slice(0, 2000)); clearResult(); }} />
        <form onSubmit={diagnose}>
          <label htmlFor="diagnosis-device">目标设备</label>
          <select id="diagnosis-device" value={deviceId} disabled={busy} onChange={(event) => { activeDraft.current = null; setAnswers({}); setDeviceId(event.target.value); setRounds([]); setFollowup(""); clearResult(); }}>
            {session?.isPreview && !devices.some((item) => item.id === "AC-07") && <option value="AC-07">AC-07 · 演示设备</option>}
            {devices.map((item) => <option key={item.id} value={item.id}>{item.id} · {item.name}</option>)}
          </select>
          {selectedDevice && <section className="device-context" aria-label="当前设备上下文">
            <div><span>设备位置</span><strong>{selectedDevice.location}</strong></div>
            <div><span>设备类型</span><strong>{selectedDevice.type}</strong></div>
            <div><span>设备状态</span><strong>{selectedDevice.state} · 健康值 {selectedDevice.health ?? "待接入"}</strong></div>
          </section>}
          <label htmlFor="diagnosis-question">现场现象与问题</label>
          <textarea id="diagnosis-question" rows={7} maxLength={2000} required disabled={busy} value={question} onChange={(event) => { activeDraft.current = null; setAnswers({}); setQuestion(event.target.value); clearResult(); }} />
          <small>请写明时间、测点和单位。不要输入企业敏感信息。</small>
          <fieldset className="context-checks">
            <legend><span>补充现场信息（选填）</span></legend>
            <label><span>采样时间</span><input type="datetime-local" value={diagnosisContext.sampledAt} onChange={(event) => setDiagnosisContext((current) => ({ ...current, sampledAt: event.target.value }))} /></label>
            <label><span>测点与单位</span><input type="text" maxLength={200} placeholder="如：驱动端轴承，振动 mm/s" value={diagnosisContext.measurementPoint} onChange={(event) => setDiagnosisContext((current) => ({ ...current, measurementPoint: event.target.value }))} /></label>
            <label><span>当前工况</span><select value={diagnosisContext.operatingMode} onChange={(event) => setDiagnosisContext((current) => ({ ...current, operatingMode: event.target.value }))}><option value="">请选择</option><option value="稳定负载">稳定负载</option><option value="启动升速">启动升速</option><option value="卸载运行">卸载运行</option><option value="停机状态">停机状态</option><option value="工况未知">工况未知</option></select></label>
            <small>这些字段会随诊断请求发送给 AI，并写入 AI 初步分析快照；缺项时仍可分析，但结论可靠性会受限。</small>
          </fieldset>
          <Button appearance="primary" type="submit" icon={<Play24Regular />} disabled={busy || !question.trim()}>{busy ? "正在请求诊断" : "开始诊断"}</Button>
          <Button type="button" disabled={busy || !devices.some(item => item.id === "AC-07")} onClick={() => {
            activeDraft.current = null;
            setDeviceId("AC-07");
            setQuestion("AC-07 排气温度过高，应该先检查什么？");
            setDiagnosisContext({ sampledAt: "", measurementPoint: "排气端温度，°C", operatingMode: "稳定负载" });
            setAnswers({ operating_mode: "加载", measurement_point: "排气端温度，°C", symptom_detail: "虚构演示案例：加载时排气温度 88.5 °C，持续偏高，需要核对冷却与润滑情况。" });
            setRounds([]); setFollowup(""); clearResult();
          }}>填入虚构演示案例</Button>
          <Button type="button" disabled={busy || !deviceId || !question.trim()} onClick={runAgent}>Agent 辅助分析</Button>
          <small>开始诊断：分析现场描述与知识证据。Agent 辅助分析：同时尝试读取测点、查询历史工单并记录工具步骤。</small>
          {busy && <Button type="button" onClick={() => { request.current?.abort(); setBusy(false); setError("已取消本次诊断，未生成结论。"); }}>取消请求</Button>}
        </form>
        <p className="grounded-note">{session?.isPreview ? "演示测点与资料均为虚构样例；自动生成的内容仅用于展示流程，不代表真实设备诊断。" : "设备型号由服务端档案决定，页面不提交覆盖型号。测点自动提问需要实际采集数据；没有阈值时不会断言超限。"}</p>
      </aside>
      <section className="panel grounded-result" aria-busy={busy}>
        <div className="panel-title"><div><Pulse24Regular /><h2>判断与依据</h2></div><span>{result ? diagnosisStatuses[result.status] : "等待诊断"}</span></div>
        {error && <p className="diagnostic-error" role="alert">{error}</p>}
        {!session?.isPreview && <DiagnosisHistory key={deviceId} session={session} deviceId={deviceId} refreshKey={historyRefresh} />}
        {agentTrace && <section className="agent-trace" aria-label="Agent 工具调用记录"><h3>受控工具调用</h3>{agentTrace.tools.map((step) => <p key={step.name}><strong>{({ device_lookup: "设备查询", work_order_history: "历史工单", evidence_diagnosis: "证据诊断" })[step.name] || step.name}</strong><span>{step.status === "ok" ? "完成" : step.status === "skipped" ? "已跳过" : "不可用"} · {step.summary}</span></p>)}<small>同设备历史工单 {agentTrace.history.length} 条；{agentTrace.history.map((order) => `${order.id} ${order.status}`).join("、") || "暂无可展示记录"}。{agentTrace.is_demo ? "本次为演示流程。" : "结果需人工确认。"}审计：{agentTrace.audit_status === "recorded" ? `已写入服务端（${agentTrace.audit_id}）` : "未写入服务端，请检查审计服务"}。</small></section>}
        {busy && <p role="status" className="grounded-empty">正在请求服务端。尚未确认检索或模型步骤完成。</p>}
        {!result && !busy && <div className="grounded-empty"><h3>从一个明确的现场问题开始</h3><p>结果会区分文档陈述、模型推断与待验证项。没有证据时会明确显示，不预填诊断结论。</p></div>}
        {result && <>
          {result.questions?.length > 0 && <details className="followup-form" open={result.status === "needs_input"}><summary>补充信息后细化分析</summary>{result.questions.map(q => <label key={q.id}>{q.prompt}{q.required ? "（必填）" : "（可选）"}<small>{q.reason}</small>{q.answer_type === "single_choice" ? <select value={answers[q.id] ?? ""} onChange={e => setAnswers(current => ({ ...current, [q.id]: e.target.value }))}><option value="">请选择</option>{q.options.map(option => <option key={option}>{option}</option>)}</select> : q.answer_type === "boolean" ? <select value={answers[q.id] === undefined ? "" : String(answers[q.id])} onChange={e => setAnswers(current => ({ ...current, [q.id]: e.target.value === "" ? "" : e.target.value === "true" }))}><option value="">请选择</option><option value="true">是</option><option value="false">否</option></select> : <input type={q.answer_type === "number" ? "number" : "text"} maxLength={500} value={answers[q.id] ?? ""} onChange={e => setAnswers(current => ({ ...current, [q.id]: q.answer_type === "number" && e.target.value !== "" ? Number(e.target.value) : e.target.value }))} />}</label>)}<Button disabled={busy || result.questions.some(q => q.required && (answers[q.id] === undefined || answers[q.id] === ""))} onClick={() => runDiagnosis(question)}>提交回答并继续分析</Button></details>}
          <section className="round-review"><h3>本次会话分析记录</h3><p>保留最近十轮，刷新后清除；已保存的服务器记录以诊断与工单为准。</p>
            {rounds.filter(r => r.deviceId === deviceId).map((round, index) => <details key={index}><summary>第 {index + 1} 轮 · {round.at} · {diagnosisStatuses[round.result.status]}</summary><p>{round.question}</p><p>{round.result.answer}</p></details>)}
            {rounds.length > 1 && <details><summary>查看上一轮与本轮分析</summary><h4>上一轮</h4><p>{rounds.at(-2).result.answer}</p><h4>本轮</h4><p>{result.answer}</p><small>文本变化不代表诊断已获人工确认。</small></details>}
            <Button onClick={() => { try { printDiagnosisReport({ deviceId, question, result, context: resultContext, riskLevel, orderId: confirmedOrder?.id }); } catch (failure) { setError(failure.message); } }}>打印报告或另存 PDF</Button>
          </section>
          <section className="diagnosis-summary" aria-label="诊断结果摘要">
            <div><span>文档陈述</span><strong>{resultSummary.fact}</strong></div>
            <div><span>{result.transport === "local-demo" ? "规则提示" : "模型推断"}</span><strong>{resultSummary.inference}</strong></div>
            <div><span>待验证</span><strong>{resultSummary.pending}</strong></div>
            <div><span>原文证据</span><strong>{resultSummary.sources}</strong></div>
            <p>{resultSummary.pending > 0 ? "当前状态：证据待补齐" : "当前状态：仍需人工复核"}</p>
          </section>
          {result.transport === "api" && !result.is_mock && result.status === "ok" && <p className="model-observability" role="status">
            真实模型：{result.model_name || "未返回名称"} · 输入 {result.input_tokens || 0} Token · 输出 {result.output_tokens || 0} Token · 合计 {result.total_tokens || 0} Token
          </p>}
          {result.status === "model_unavailable" && <p role="alert">本次模型调用未完成，仅展示检索证据。未取得实际用量，不能据此判断是否计费。</p>}
          <p className="diagnostic-answer">{result.answer}</p>
          {result.conflicts.length > 0 && <section className="diagnostic-conflicts" aria-label="事实冲突">
            <h3>检测到事实冲突</h3>
            {result.conflicts.map((conflict, index) => <article key={`${conflict.field}-${index}`}>
              <strong>{conflict.field}</strong>
              <ul>{conflict.sources.map((item, sourceIndex) => <li key={`${item.origin}-${sourceIndex}`}><span>{item.origin}</span>：{item.value}{item.ref ? `（${item.ref}）` : ""}</li>)}</ul>
            </article>)}
          </section>}
          <div className="statement-list">{result.statements.map((item, index) => <article key={index} className={`statement statement-${item.type}`}>
            <span className="statement-index">{String(index + 1).padStart(2, "0")}</span>
            <div><strong>{item.type === "inference" && result.transport === "local-demo" ? "演示规则提示" : types[item.type]}</strong><p>{item.text}</p>
              {item.sourceKey ? <Button appearance="subtle" onClick={() => setActiveSource(item.sourceKey)}>查看依据{item.sourceKeys.length > 1 ? `（${item.sourceKeys.length} 条，先打开第 1 条）` : item.source ? `：${item.source}` : ""}</Button>
                : <small>{item.source ? `引用未唯一匹配：${item.source}` : "未提供直接引用，需人工核对"}</small>}
            </div>
          </article>)}</div>
          <section className="verification-next"><div className="verification-heading"><h3>现场核验任务</h3>{verificationItems.length > 0 && <strong>{verificationItems.length} 项待执行</strong>}</div>{verificationItems.length
            ? <ol className="verification-list">{verificationItems.map((item, index) => <li key={index}><span>{item}</span></li>)}</ol>
            : <p>服务端未提供待验证项，不能据此认为已经验证充分。请补充现场记录并由维护人员复核。</p>}
            <small>这些是将随工单下发的现场任务，不是已完成项。工单验收完成后，诊断才进入人工已确认状态。</small>
          </section>
          <section className="followup-form"><h3>补充现场信息后重新分析</h3><p>请对照上方待核验项，填写实际观察或测量结果，注明时间、测点和单位。</p><textarea aria-label="补充核验记录" rows={4} maxLength={1000} value={followup} disabled={busy} onChange={event => setFollowup(event.target.value)} /><Button disabled={busy || !followup.trim()} onClick={() => { const nextAnswers = { ...answers, symptom_detail: `${answers.symptom_detail || ""}\n${followup}`.trim().slice(-1500) }; setAnswers(nextAnswers); setFollowup(""); runDiagnosis(question, diagnosisContext, nextAnswers); }}>带入补充记录并重新分析</Button><small>将补充记录作为人工上下文重新分析，不自动改写旧工单。</small></section>
          <section className="grounded-confirm" aria-label="诊断确认与建单">
            <label>人工风险分级</label>
            <fieldset disabled={workflowBusy || Boolean(savedDiagnosis)} style={{ display: "flex", gap: 24, padding: 16, border: "1px solid #d6e1e9", borderRadius: 6 }}><legend>人工风险等级</legend>{[["low", "低风险"], ["medium", "中风险"], ["high", "高风险"]].map(([value, label]) => <label key={value} style={{ display: "inline-flex", alignItems: "center", gap: 8, cursor: "pointer" }}><input type="radio" name="diagnosis-risk" value={value} checked={riskLevel === value} onChange={() => setRiskLevel(value)} />{label}</label>)}</fieldset>
            {result.status !== "ok" && <p>本次诊断未成功，可选择人工风险等级，但需要成功生成有依据的诊断后才能保存和建单。</p>}
            {session?.isPreview && <><label htmlFor="diagnosis-owner">演示工单负责人</label><select id="diagnosis-owner" value={assignedOwner} disabled={workflowBusy || Boolean(confirmedOrder)} onChange={(event) => setAssignedOwner(event.target.value)}><option value="">请选择</option>{demoOwners.map((owner) => <option key={owner} value={owner}>{owner}</option>)}</select></>}
            <div className="workflow-actions">
              {confirmedOrder && <Button onClick={() => onViewOrders?.()}>查看已生成工单 {confirmedOrder.id}</Button>}
              <Button appearance="primary" disabled={workflowBusy || Boolean(savedDiagnosis) || result.status !== "ok" || !riskLevel || (!session?.isPreview && (result.transport !== "api" || result.is_mock))} onClick={persistDiagnosis}>{savedDiagnosis ? "AI 初步分析已保存" : workflowBusy ? "正在处理" : session?.isPreview ? "保存演示初步分析" : "保存 AI 初步分析"}</Button>
              <Button disabled={workflowBusy || !savedDiagnosis || Boolean(confirmedOrder)} onClick={dispatchVerificationOrder}>{confirmedOrder ? "现场核验工单已生成" : "生成现场核验工单"}</Button>
            </div>
            <p>{session?.isPreview ? "风险等级由人工选择；演示初步分析和核验工单仅保留在当前会话。" : result.transport !== "api" || result.is_mock || result.status !== "ok" ? "只有真实接口返回且证据校验通过的 AI 初步分析才能保存。" : "风险等级由人工选择；派单只启动现场核验，不代表诊断已完成。"}</p>
            {workflowMessage && <p className="workflow-message" role="status">{workflowMessage}</p>}
            {savedDiagnosis && <dl className="workflow-result"><dt>初步分析编号</dt><dd>{savedDiagnosis.id}</dd>{confirmedOrder && <><dt>现场核验工单</dt><dd>{confirmedOrder.id}</dd><dt>诊断状态</dt><dd>{savedDiagnosis.statusLabel || "待现场核验"}</dd><dt>审计记录</dt><dd>{session?.isPreview ? "本地演示未写入审计服务" : auditEvents.length ? `${auditEvents.length} 条已核对` : "待管理员权限核对"}</dd></>}</dl>}
          </section>
        </>}
      </section>
      <aside className="panel grounded-sources" aria-label="证据阅读器">
        <div className="panel-title"><div><BookOpen24Regular /><h2>证据阅读器</h2></div><span>{displaySources.length} 条</span></div>
        {!displaySources.length && <p className="grounded-empty">暂无可核对的原文片段。</p>}
        {session?.isPreview && displaySources.length > 0 && <p className="demo-source-intro">虚构演示资料预览，可切换卡片阅读；不代表已接入企业 RAG 知识库。</p>}
        <div className="source-picker">{displaySources.map((item, index) => <button key={item.key} type="button" aria-pressed={item.key === source?.key} onClick={() => setActiveSource(item.key)}><span>证据 {index + 1}</span><strong>{item.title}</strong><small>{item.page === null ? "页码未知" : `第 ${item.page} 页`} · 分块 {item.chunk_index}</small></button>)}</div>
        {source && <section className="source-reading" aria-live="polite"><h3>{source.title}</h3><dl><dt>引用编号</dt><dd>{source.id}</dd><dt>文档编号</dt><dd>{source.document_id}</dd><dt>位置</dt><dd>{source.page === null ? "页码未知" : `第 ${source.page} 页`} · 分块 {source.chunk_index}</dd><dt>文档版本</dt><dd>{source.version}</dd></dl><blockquote>{source.snippet}</blockquote><p>{session?.isPreview ? "这是虚构演示摘录，不是企业原文或真实 RAG 检索结果。请在正式场景核对授权文档。" : "这是服务端返回的片段，不是全文。检索分数不是故障概率；该片段是否支持结论仍需人工判断。"}</p></section>}
        {sourceError && <p role="alert">{sourceError}</p>}
        {sourceDetail && <details className="authorized-source"><summary>展开授权文档原文分块</summary><p>型号：{sourceDetail.document?.equipment_model || "未提供"} · 版本：{sourceDetail.document?.version || "未提供"}</p>{sourceDetail.document?.version !== source?.version && <p role="alert">原文版本与引用版本不一致，请核对历史文档。</p>}{sourceDetail.chunks?.map((chunk, index) => <article key={chunk.id || index}><strong>{chunk.page == null ? "页码未知" : `第 ${chunk.page} 页`} · 分块 {chunk.chunk_index ?? index}</strong><p>{chunk.text || chunk.content}</p></article>)}</details>}
      </aside>
    </div>
  </>;
}

