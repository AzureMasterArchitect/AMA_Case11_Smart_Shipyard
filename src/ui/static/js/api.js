// JSON client for the BFF. Every error is an ErrorResponse {error, message, details, traceId}
// (06 section 1.3); a 401 is retried once with a freshly acquired token.

export class ApiError extends Error {
  constructor(status, body) {
    super((body && body.message) || (status ? `Request failed (HTTP ${status})` : "The control tower is unreachable"));
    this.name = "ApiError";
    this.status = status;
    this.code = (body && body.error) || (status ? `HTTP_${status}` : "NETWORK_ERROR");
    this.details = body && Array.isArray(body.details) ? body.details : [];
    this.traceId = (body && body.traceId) || null;
  }
}

async function readJson(response) {
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return { error: `HTTP_${response.status}`, message: text.slice(0, 300) };
  }
}

export function createApi(auth, fetchImpl = null) {
  const doFetch = fetchImpl || ((...args) => fetch(...args));

  async function request(method, path, body, refresh = false) {
    const headers = { Accept: "application/json" };
    const token = await auth.getToken({ forceRefresh: refresh });
    if (token) headers.Authorization = `Bearer ${token}`;
    const init = { method, headers, cache: "no-store" };
    if (body !== undefined) {
      headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    let response;
    try {
      response = await doFetch(path, init);
    } catch (error) {
      throw new ApiError(0, { error: "NETWORK_ERROR", message: "The control tower is unreachable", details: [String(error)] });
    }
    if (response.status === 401 && token && !refresh) {
      return request(method, path, body, true);
    }
    const data = await readJson(response);
    if (!response.ok) throw new ApiError(response.status, data);
    return data;
  }

  return {
    get: (path) => request("GET", path),
    post: (path, body = undefined) => request("POST", path, body),
  };
}

/** One line for toasts and inline errors: message plus the first details. */
export function describeError(error) {
  if (error instanceof ApiError) {
    const details = error.details.slice(0, 3).join(" · ");
    return details ? `${error.message} (${details})` : error.message;
  }
  return error && error.message ? error.message : String(error);
}
