// Thin client for the DocuMind API.
export class ApiError extends Error {
  constructor(message, status, body) {
    super(message);
    this.status = status;
    this.field = body?.field; // the form field to correct
  }
}

// What a hosting service answers while it starts the server. Our own errors always have a JSON body.
const STARTING = [502, 503, 504];
const WAIT = 4000, TRIES = 20;
const WAKING = "The server is waking up. Please try again in a minute.";
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function request(path, options = {}, tries = TRIES) {
  let response;
  try {
    response = await fetch(path, options);
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError("Can't reach the server. Check your connection and try again.", 0);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    if (!body && STARTING.includes(response.status)) {
      // Reading twice is harmless, so wait for the server. Changes are left for the person to repeat.
      if (!options.method && tries > 0) return pause(WAIT).then(() => request(path, options, tries - 1));
      throw new ApiError(WAKING, response.status);
    }
    const detail = body?.detail;
    const message = typeof detail === "string" ? detail : detail?.message || (response.status === 422 ? "Something in this request isn't valid." : `The server returned an error (${response.status}).`);
    throw new ApiError(message, response.status, body);
  }
  return response;
}

const send = (method, path, body, options = {}) =>
  request(path, { method, ...(body !== undefined && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }), ...options });
const get = (path) => request(path).then((r) => r.json());
const call = (method, path, body) => send(method, path, body).then((r) => r.json());

/** Runs onEvent for every server-sent event until the stream ends. */
async function stream(path, body, onEvent, signal) {
  const response = await send("POST", path, body, { signal });
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    const events = buffer.split("\n\n");
    buffer = events.pop();
    for (const event of events) {
      const data = event.split("\n").find((line) => line.startsWith("data: "));
      if (data) onEvent(JSON.parse(data.slice(6)));
    }
  }
}

export const api = {
  health: () => get("/api/health"),

  documents: () => get("/api/documents"),
  suggestions: (docId, limit = 4) => get(`/api/suggestions?limit=${limit}${docId ? `&doc_id=${docId}` : ""}`),
  addText: (title, text, collection) => call("POST", "/api/documents/text", { title, text, collection_id: collection }),
  move: (id, collection) => call("PATCH", `/api/documents/${id}`, { collection_id: collection }),
  remove: (id) => call("DELETE", `/api/documents/${id}`),
  retry: (id) => call("POST", `/api/documents/${id}/reprocess`),
  restoreSamples: () => call("POST", "/api/documents/restore-samples"),

  collections: () => get("/api/collections"),
  addCollection: (name) => call("POST", "/api/collections", { name }),
  renameCollection: (id, name) => call("PATCH", `/api/collections/${id}`, { name }),
  removeCollection: (id) => call("DELETE", `/api/collections/${id}`),

  view: (id) => get(`/api/documents/${id}/view`),
  locate: (chunkId, claim) => call("POST", `/api/chunks/${chunkId}/locate`, { claim }),
  pageUrl: (id, page) => `/api/documents/${id}/pages/${page}.webp`,
  figureUrl: (chunkId) => `/api/chunks/${chunkId}/image`,
  fileUrl: (id) => `/api/documents/${id}/file`,

  ask: ({ question, docIds, chatId, written }, onEvent, signal) =>
    stream("/api/ask/stream", { question, doc_ids: docIds?.length ? docIds : null, chat_id: chatId, written }, onEvent, signal),
  tool: ({ tool, docIds, options, chatId }, onEvent, signal) =>
    stream(`/api/tools/${tool}/stream`, { doc_ids: docIds, options, chat_id: chatId }, onEvent, signal),

  chats: () => get("/api/chats"),
  chat: (id) => get(`/api/chats/${id}`),
  renameChat: (id, title) => call("PATCH", `/api/chats/${id}`, { title }),
  removeChat: (id) => call("DELETE", `/api/chats/${id}`),
  shareChat: (id) => call("POST", `/api/chats/${id}/share`),
  unshareChat: (id) => call("DELETE", `/api/chats/${id}/share`),
  exportUrl: (id) => `/api/chats/${id}/export`,
  rate: (messageId, rating) => call("PATCH", `/api/messages/${messageId}`, { rating }),
  shared: (token) => get(`/api/shared/${token}`),

  me: () => get("/api/account"),
  signUp: (body) => call("POST", "/api/account/signup", body),
  logIn: (body) => call("POST", "/api/account/login", body),
  logOut: () => call("POST", "/api/account/logout"),
  reset: (body) => call("POST", "/api/account/reset", body),
  forgot: (body) => call("POST", "/api/account/forgot", body),
  newPassword: (body) => call("POST", "/api/account/new-password", body),
  updateProfile: (body) => call("PATCH", "/api/account", body),
  changePassword: (body) => call("POST", "/api/account/password", body),
  newRecoveryCode: (password) => call("POST", "/api/account/recovery", { password }),
  deleteAccount: (password) => call("DELETE", "/api/account", { password }),
  sessions: () => get("/api/account/sessions"),
  endSession: (id) => call("DELETE", `/api/account/sessions${id ? `/${id}` : ""}`),
  keys: () => get("/api/account/keys"),
  addKey: (name) => call("POST", "/api/account/keys", { name }),
  removeKey: (id) => call("DELETE", `/api/account/keys/${id}`),

  /** Upload files with progress. Resolves to { accepted, rejected }. */
  upload(files, onProgress) {
    return new Promise((resolve, reject) => {
      const form = new FormData();
      for (const f of files) form.append("files", f, f.name);
      const xhr = new XMLHttpRequest();
      xhr.open("POST", "/api/documents");
      xhr.upload.onprogress = (e) => e.lengthComputable && onProgress?.(e.loaded / e.total);
      xhr.onerror = () => reject(new ApiError("The upload was interrupted. Check your connection and try again.", 0));
      xhr.onload = () => {
        let body = null;
        try { body = JSON.parse(xhr.responseText); } catch { /* an error page from a proxy */ }
        if (body && xhr.status < 300) resolve(body);
        else if (body?.detail?.rejected) resolve({ accepted: [], rejected: body.detail.rejected });
        else if (!body && STARTING.includes(xhr.status)) reject(new ApiError(WAKING, xhr.status));
        else reject(new ApiError(typeof body?.detail === "string" ? body.detail : `Upload failed (${xhr.status}).`, xhr.status));
      };
      xhr.send(form);
    });
  },
};
