import { useState } from "react";
import { Button } from "@fluentui/react-components";
import { correctMeasurement } from "./services/nationalApi.js";
export default function MeasurementCorrection({ deviceId, readings, accessToken, onSaved }) {
  const [id, setId] = useState(""), [value, setValue] = useState(""), [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const selected = readings.find(item => item.id === id);
  return <details className="round-review"><summary>修正误录测点并保留审计</summary><select aria-label="选择修正测点" value={id} onChange={e => { setId(e.target.value); setValue(""); setReason(""); }}><option value="">选择测点</option>{readings.filter(item => item.id).map(item => <option key={item.id} value={item.id}>{item.name} · {item.value} {item.unit} · {item.recordedAt}</option>)}</select>
    {selected && <><p>当前值 {selected.value} {selected.unit}；原始值 {selected.originalValue ?? selected.value}；已修正 {selected.correctionCount || 0} 次。</p><label>修正值<input type="number" step="any" value={value} onChange={e => setValue(e.target.value)} /></label><label>原因<input maxLength={500} value={reason} onChange={e => setReason(e.target.value)} /></label><Button disabled={busy || value === "" || !reason.trim()} onClick={async () => {
      setBusy(true); setError("");
      try { await correctMeasurement({ accessToken }, deviceId, id, { value: Number(value), reason: reason.trim() }); await onSaved(); setId(""); }
      catch(e) { setError(e.message); } finally { setBusy(false); }
    }}>保存修正并刷新趋势</Button></>}{error && <p role="alert">{error}</p>}
  </details>;
}
