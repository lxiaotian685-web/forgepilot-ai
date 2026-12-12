import { useEffect, useState } from "react";
import { Button } from "@fluentui/react-components";

// Manual transcription remains usable until C provides an approved extraction contract.
export default function ImageReportInput({ disabled, onConfirm }) {
  const [file, setFile] = useState(null);
  const [preview, setPreview] = useState("");
  const [fields, setFields] = useState({ model: "", alarm: "", observation: "" });
  const [error, setError] = useState("");
  useEffect(() => {
    if (!file) { setPreview(""); return; }
    const url = URL.createObjectURL(file); setPreview(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);
  return <details className="image-report-input"><summary>参考铭牌或报警屏图片补充报修</summary><p>图片仅在当前浏览器预览，不上传。自动识别等待 AI 服务接口；可以先对照图片手工填写。</p>
    <input type="file" accept="image/png,image/jpeg,image/webp" disabled={disabled} aria-label="选择设备图片" onChange={event => {
      const next = event.target.files?.[0]; setError(""); setFields({ model: "", alarm: "", observation: "" });
      if (!next) { setFile(null); return; }
      if (!["image/png", "image/jpeg", "image/webp"].includes(next.type) || next.size > 5 * 1024 * 1024) { setFile(null); setError("请选择不超过 5 MB 的 PNG、JPEG 或 WebP 图片。"); return; }
      setFile(next);
    }} />
    {preview && <img src={preview} alt="待人工核对的设备图片" onError={() => setError("图片无法解码，请更换文件。 ")} />}
    {Object.entries({ model: "铭牌型号", alarm: "报警码", observation: "现场观察" }).map(([key, label]) => <label key={key}>{label}<input maxLength={200} disabled={disabled} value={fields[key]} onChange={event => setFields(current => ({ ...current, [key]: event.target.value }))} /></label>)}
    {error && <p role="alert">{error}</p>}
    <Button disabled={disabled || !Object.values(fields).some(value => value.trim())} onClick={() => onConfirm(`人工对照图片或现场抄录（未自动识别）：${fields.model ? `铭牌型号 ${fields.model}；` : ""}${fields.alarm ? `报警码 ${fields.alarm}；` : ""}${fields.observation}`)}>确认文字并带入现场问题</Button>
    <small>此处型号仅是待核对线索，不覆盖服务端设备档案。</small>
  </details>;
}
