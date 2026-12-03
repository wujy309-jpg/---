/* API 客户端。只做四件事：带 CSRF、解 JSON、把错误变成人话、401 交给外壳重登。 */

let csrfToken = "";
let onUnauthorized = null;

export class ApiError extends Error {
  constructor(status, message, code) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code || "";
  }
}

export function setCsrf(token) { csrfToken = token || ""; }
export function getCsrf() { return csrfToken; }
export function handleUnauthorized(fn) { onUnauthorized = fn; }

async function request(method, path, body) {
  const headers = {};
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (csrfToken && method !== "GET") headers["X-CSRF-Token"] = csrfToken;

  let res;
  try {
    res = await fetch(path, {
      method,
      headers,
      credentials: "same-origin",
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (exc) {
    throw new ApiError(0, "网络不通：请确认服务器还在运行", "offline");
  }

  let data = null;
  try { data = await res.json(); } catch (exc) { /* 非 JSON */ }

  if (!res.ok || (data && data.ok === false)) {
    const message = (data && data.error) || "请求失败（HTTP " + res.status + "）";
    if (res.status === 401 && onUnauthorized) onUnauthorized();
    throw new ApiError(res.status, message, data && data.code);
  }
  return data;
}

export function get(path) { return request("GET", path); }
export function post(path, body) { return request("POST", path, body || {}); }

/* 长轮询：拿着版本号问，服务端有变化才回答。断网时退化成慢轮询。 */
export function waitForChange(rev, stopped) {
  const path = "/api/wait?rev=" + encodeURIComponent(rev);
  return get(path).catch((err) => {
    if (stopped()) throw err;
    return new Promise((resolve) => setTimeout(resolve, 1500)).then(() => null);
  });
}
