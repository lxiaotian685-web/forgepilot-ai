import { useEffect, useRef, useState } from "react";
import { Button } from "@fluentui/react-components";
import { listDiagnoses, listVersions, getVersion } from "./services/nationalApi.js";
export default function DiagnosisHistory({ session, deviceId, refreshKey }) {
  const [records, setRecords] = useState([]), [versions, setVersions] = useState([]), [selected, setSelected] = useState("");
  const [detail, setDetail] = useState(null), [previous, setPrevious] = useState(null), [error, setError] = useState("");
  const generation = useRef(0);
  useEffect(() => {
    let active = true; setRecords([]); setVersions([]); setDetail(null); setPrevious(null); setSelected(""); setError("");
    listDiagnoses(session, deviceId).then(data => { if (active) setRecords(data.items || []); }).catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [deviceId, session.accessToken, refreshKey]);
  useEffect(() => {
    generation.current++; let active = true; setVersions([]); setDetail(null); setPrevious(null);
    if (selected) listVersions(session, selected).then(data => { if (active) setVersions(data.items || []); }).catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [selected, session.accessToken]);
  async function read(version) {
    const id = selected;
    const current = ++generation.current;
    try {
      setError("");
      const [now, before] = await Promise.all([getVersion(session, id, version), version > 1 ? getVersion(session, id, version - 1) : null]);
      if (current === generation.current) { setDetail(now); setPrevious(before); }
    } catch (e) { if (current === generation.current) setError(e.message); }
  }
  return <details className="round-review"><summary>服务器诊断历史与版本</summary><p>已保存记录可跨会话查询；此处只读查看，不改写派单时的分析。</p>
    {error && <p role="alert">{error}</p>}
    <select aria-label="历史诊断" value={selected} onChange={e => setSelected(e.target.value)}><option value="">选择已保存诊断</option>{records.map(r => <option key={r.id} value={r.id}>{r.id} · 第 {r.version || 1} 版 · {r.question}</option>)}</select>
    {!records.length && <p>暂无已保存诊断。</p>}
    {versions.map(v => <Button key={v.version} onClick={() => read(v.version)}>查看第 {v.version} 版</Button>)}
    {detail && <section><h4>第 {detail.version} 版</h4><p>{detail.conclusion}</p><p>证据：{detail.evidenceIds?.join("、") || "无引用标识"}</p><details><summary>输入与证据快照</summary><pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{JSON.stringify({ inputs: detail.inputs, evidence: detail.evidence }, null, 2)}</pre></details>{previous && <><h4>上一版结论</h4><p>{previous.conclusion}</p><p>证据：{previous.evidenceIds?.join("、") || "无引用标识"}</p></>}</section>}
  </details>;
}
