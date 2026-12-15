export function reportText({ deviceId, question, result, context = {}, riskLevel, orderId }) {
  const lines = ["ForgePilot 设备诊断辅助报告", `设备：${deviceId}`, `现场问题：${question}`,
    `采样时间：${context.sampledAt || "未记录"}`, `测点：${context.measurementPoint || "未记录"}`,
    `工况：${context.operatingMode || "未记录"}`, `人工风险等级：${riskLevel || "未分级"}`,
    `核验工单：${orderId || "未生成"}`, `结果状态：${result.status}`,
    `数据来源：${result.is_mock ? "演示或降级结果" : "服务端模型分析"}`, "", "初步分析", result.answer, "", "证据引用"];
  for (const s of result.sources) lines.push(`${s.title} | 版本 ${s.version} | ${s.page == null ? "页码未知" : `第 ${s.page} 页`} | ${s.id}`, s.snippet);
  lines.push("", "待现场核验");
  for (const s of result.statements.filter(x => x.type === "pending")) lines.push(s.text);
  for (const s of result.verification_suggestions || []) lines.push(`${s.missing_evidence}：${s.to_verify}`);
  lines.push("", "本报告为初步分析记录，人工核验结果请以工单验收记录为准。");
  return lines.join("\n");
}

export function printDiagnosisReport(data) {
  const win = window.open("", "_blank");
  if (!win) throw new Error("请允许弹出报告窗口后重试。");
  win.document.title = `${data.deviceId} 诊断报告`;
  const style = win.document.createElement("style");
  style.textContent = "body{font:14px/1.8 sans-serif;margin:32px;color:#17212b}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}@page{margin:20mm}";
  win.document.head.append(style);
  const pre = win.document.createElement("pre");
  pre.textContent = reportText(data);
  win.document.body.append(pre);
  win.focus();
  win.print();
}
