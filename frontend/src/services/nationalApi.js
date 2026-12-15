const env = import.meta.env || {};
export async function nationalRequest(service, path, session, { method = "GET", body, signal } = {}, config = env, fetcher = globalThis.fetch) {
  const base = ((service === "knowledge" ? config.VITE_DIAGNOSIS_API_BASE_URL || config.VITE_KNOWLEDGE_API_BASE_URL : config.VITE_API_BASE_URL || config.VITE_BUSINESS_API_BASE_URL) || "").replace(/\/$/, "");
  if (!base || !session?.accessToken) throw new Error("服务地址或登录信息缺失");
  const multipart = typeof FormData !== "undefined" && body instanceof FormData;
  const requestSignal = AbortSignal.any([...(signal ? [signal] : []), AbortSignal.timeout(40000)]);
  const response = await fetcher(`${base}${path}`, { method, signal: requestSignal,
    headers: { Authorization: `Bearer ${session.accessToken}`, Accept: "application/json", ...(!multipart && body ? { "Content-Type": "application/json" } : {}) },
    ...(body ? { body: multipart ? body : JSON.stringify(body) } : {}) }).catch(error => {
      if (error.name === "TimeoutError") throw new Error("请求超过 40 秒，请先核对服务器记录，再决定是否重试。");
      throw error;
    });
  if (!response.ok) {
    let message = `请求失败（${response.status}）`;
    try { const value = await response.json(); message = typeof value.detail === "string" ? value.detail : value.error?.message || message; } catch { /* keep status */ }
    const error = new Error(message); error.status = response.status; throw error;
  }
  return response.status === 204 ? null : response.json();
}
export const guidedDiagnosis = (session, body, signal) => nationalRequest("knowledge", "/api/v1/diagnosis/guided", session, { method: "POST", body, signal });
async function listAll(path, session) {
  const items = [];
  for (let page = 1; ; page++) {
    const data = await nationalRequest("business", `${path}${path.includes("?") ? "&" : "?"}page=${page}&pageSize=100`, session);
    if (!Array.isArray(data.items) || !Number.isInteger(data.total)) throw new Error("历史列表格式不正确");
    items.push(...data.items);
    if (!data.items.length || items.length >= data.total) return { items, total: data.total };
  }
}
export const listDiagnoses = (session, deviceId) => listAll(`/api/v1/diagnoses?deviceId=${encodeURIComponent(deviceId)}`, session);
export const listVersions = (session, id) => listAll(`/api/v1/diagnoses/${encodeURIComponent(id)}/versions`, session);
export const getVersion = (session, id, version) => nationalRequest("business", `/api/v1/diagnoses/${encodeURIComponent(id)}/versions/${version}`, session);
export const appendVersion = (session, id, body) => nationalRequest("business", `/api/v1/diagnoses/${encodeURIComponent(id)}/versions`, session, { method: "POST", body });
export const correctMeasurement = (session, deviceId, parameterId, body) => nationalRequest("business", `/api/v1/devices/${encodeURIComponent(deviceId)}/parameters/${encodeURIComponent(parameterId)}/corrections`, session, { method: "POST", body });
export async function extractImage(session, file, signal) {
  const body = new FormData(); body.append("file", file);
  return nationalRequest("knowledge", "/api/v1/images/extract-repair-fields", session, { method: "POST", body, signal });
}
