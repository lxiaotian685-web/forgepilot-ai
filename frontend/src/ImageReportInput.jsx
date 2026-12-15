import { useEffect, useRef, useState } from "react";
import { Button } from "@fluentui/react-components";
import { extractImage } from "./services/nationalApi.js";

// Manual transcription remains usable until C provides an approved extraction contract.
export default function ImageReportInput({ disabled, onConfirm, session }) {
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState("");
  const [fields, setFields] = useState({ model: "", alarm: "", observation: "" });
  const [error, setError] = useState("");
  const [recognizing, setRecognizing] = useState(false);
  const [origin, setOrigin] = useState("");
  const controller = useRef(null);
  useEffect(() => () => controller.current?.abort(), []);
  async function recognize() {
    if (!file || recognizing) return;
    const request = new AbortController(); controller.current = request;
    const timer = setTimeout(() => request.abort(), 35000);
    setRecognizing(true); setError("");
    try {
      const result = await extractImage(session, file, request.signal);
      if (request.signal.aborted) return;
      if (result.status !== "ok" || !Array.isArray(result.candidates)) throw new Error("图片识别响应格式不正确");
      const values = Object.fromEntries(result.candidates.map(item => [item.field, item.value]));
      setFields(current => ({ ...current, model: values.equipment_model || "", alarm: values.alarm_code || "" }));
      setOrigin(`${result.is_mock ? "模拟识别" : "识别服务"}：${result.provider}，请核对候选文字后再确认。`);
    } catch (failure) { if (!request.signal.aborted) setError(`${failure.message}，仍可手工填写。`); else setError("识别已取消或超时，仍可手工填写。"); }
    finally { clearTimeout(timer); setRecognizing(false); }
  }
  useEffect(() => {
    if (!file) { setPreview(""); return; }
    const url = URL.createObjectURL(file); setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);
  return <details className="image-report-input"><summary>参考铭牌或报警屏图片补充报修</summary><p>可先本地预览；点击识别才上传给服务端。识别结果需人工核对，不覆盖设备档案。</p>
    <input type="file" accept="image/png,image/jpeg,image/webp" disabled={disabled || recognizing} aria-label="选择设备图片" onChange={event => {
      controller.current?.abort(); const next = event.target.files?.[0]; setOrigin(""); setError(""); setFields({ model: "", alarm: "", observation: "" });
      if (!next) { setFile(null); return; }
      if (!["image/png", "image/jpeg", "image/webp"].includes(next.type) || next.size > 5 * 1024 * 1024) { setFile(null); setError("请选择不超过 5 MB 的 PNG、JPEG 或 WebP 图片。"); return; }
      setFile(next);
    }} />
    {preview && <img src={preview} alt="待人工核对的设备图片" onError={() => setError("图片无法解码，请更换文件。 ")} />}
    {!session?.isPreview && <Button disabled={disabled || recognizing || !file} onClick={recognize}>{recognizing ? "正在识别" : "上传并识别候选文字"}</Button>}
    {recognizing && <Button onClick={() => controller.current?.abort()}>取消识别</Button>}
    {origin && <p role="status">{origin}</p>}
    {Object.entries({ model: "铭牌型号", alarm: "报警码", observation: "现场观察" }).map(([key, label]) => <label key={key}>{label}<input maxLength={200} disabled={disabled} value={fields[key]} onChange={event => setFields(current => ({ ...current, [key]: event.target.value }))} /></label>)}
    {error && <p role="alert">{error}</p>}
    <Button disabled={disabled || recognizing || !Object.values(fields).some(value => value.trim())} onClick={() => onConfirm(`人工确认的图片或现场记录：${fields.model ? `铭牌型号 ${fields.model}；` : ""}${fields.alarm ? `报警码 ${fields.alarm}；` : ""}${fields.observation}`)}>确认文字并带入现场问题</Button>
    <small>此处型号仅是待核对线索，不覆盖服务端设备档案。</small>
  </details>;
}
