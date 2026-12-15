import { useState } from "react";
import { Button } from "@fluentui/react-components";
import { patchWorkOrder } from "./services/workOrdersApi.js";
export default function VerificationEditor({ order, session, canManage, onSaved, onBusyChange, disabled }) {
  const [items, setItems] = useState(order.verificationItems || []), [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const terminal = ["已完成", "已取消"].includes(order.status);
  const writable = !terminal && order.status !== "待验收" && (canManage || order.ownerId === session.user?.id);
  const update = (index, key, value) => setItems(current => current.map((item, i) => i === index ? { ...item, [key]: value } : item));
  async function save(body) {
    setBusy(true); onBusyChange?.(true); setError("");
    try { await patchWorkOrder(session.accessToken, order.id, body); await onSaved(); }
    catch (e) { setError(e.message); }
    finally { setBusy(false); onBusyChange?.(false); }
  }
  return <section className="verification-editor"><h3>现场核验记录</h3>
    {order.returnReason && <p>主管补充要求：{order.returnReason}</p>}
    {items.map((item, index) => <fieldset key={index} disabled={!writable || busy || disabled}><legend>{item.name}</legend>
      <label>核验结果<input maxLength={500} value={item.result || ""} onChange={e => update(index, "result", e.target.value)} /></label>
      <label>实测值<input type="number" step="any" value={item.measuredValue ?? ""} onChange={e => update(index, "measuredValue", e.target.value)} /></label>
      <label>单位<input maxLength={32} value={item.unit || ""} onChange={e => update(index, "unit", e.target.value)} /></label>
      <label>已有附件编号<input placeholder="如 ATT-R9-001，多个用逗号分隔" value={(item.attachmentRefs || []).join(",")} onChange={e => update(index, "attachmentRefs", e.target.value ? e.target.value.split(",").map(x => x.trim()) : [])} /></label>
    </fieldset>)}
    {!items.length && <p>此工单未配置结构化核验项。</p>}
    <small>附件栏仅引用已有文件编号；当前服务尚无文件上传接口。</small>
    {writable && items.length > 0 && <Button disabled={busy || disabled} onClick={() => {
      const normalized = items.map(item => ({ name: item.name, ...(item.result?.trim() ? { result: item.result.trim() } : {}),
        ...(item.measuredValue !== "" && item.measuredValue != null ? { measuredValue: Number(item.measuredValue) } : {}),
        ...(item.unit?.trim() ? { unit: item.unit.trim() } : {}), attachmentRefs: item.attachmentRefs || [] }));
      if (normalized.some(item => (item.measuredValue != null) !== Boolean(item.unit))) { setError("实测值与单位须同时填写。"); return; }
      save({ verificationItems: normalized });
    }}>保存核验记录</Button>}
    {canManage && order.status === "待验收" && <><label>退回补充要求<input maxLength={500} value={reason} onChange={e => setReason(e.target.value)} /></label><Button disabled={busy || !reason.trim()} onClick={() => save({ status: "处理中", returnReason: reason.trim() })}>退回补充</Button></>}
    {canManage && terminal && !order.archivedAt && <Button disabled={busy} onClick={() => save({ archived: true })}>归档工单</Button>}
    {order.archivedAt && <p>已归档：{order.archivedAt}</p>}
    {error && <p role="alert">{error}</p>}
  </section>;
}
