// Thin client for the DocuMind API.
export class ApiError extends Error {
  constructor(message, status, detail) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

async function request(path, options = {}) {
  let response;
  try {
    response = await fetch(path, options);
  } catch {
    throw new ApiError("Can't reach the server. Check your connection and try again.", 0);
  }
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    const detail = body?.detail;
    const message = typeof detail === "string" ? detail : detail?.message || `The server returned an error (${response.status}).`;
    throw new ApiError(message, response.status, detail);
  }
  return response;
}

const json = (path, options) => request(path, options).then((r) => r.json());
const post = (path, body, options = {}) => request(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), ...options });

export const api = {
  health: () => json("/api/health"),
  documents: () => json("/api/documents"),
  suggestions: (docId, limit = 4) => json(`/api/suggestions?limit=${limit}${docId ? `&doc_id=${docId}` : ""}`),
  remove: (id) => json(`/api/documents/${id}`, { method: "DELETE" }),
  retry: (id) => json(`/api/documents/${id}/reprocess`, { method: "POST" }),
  restoreSamples: () => json("/api/documents/restore-samples", { method: "POST" }),
  view: (id) => json(`/api/documents/${id}/view`),
  locate: (chunkId, claim) => post(`/api/chunks/${chunkId}/locate`, { claim }).then((r) => r.json()),
  pageUrl: (id, page) => `/api/documents/${id}/pages/${page}.webp`,
  figureUrl: (chunkId) => `/api/chunks/${chunkId}/image`,
  fileUrl: (id) => `/api/documents/${id}/file`,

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
        const body = JSON.parse(xhr.responseText || "null");
        if (xhr.status < 300) resolve(body);
        else if (body?.detail?.rejected) resolve({ accepted: [], rejected: body.detail.rejected });
        else reject(new ApiError(typeof body?.detail === "string" ? body.detail : `Upload failed (${xhr.status}).`, xhr.status));
      };
      xhr.send(form);
    });
  },

  /** Ask a question. Calls onEvent for every server-sent event until the answer is done. */
  async ask({ question, docIds, history }, onEvent, signal) {
    const response = await post("/api/ask/stream", { question, doc_ids: docIds, history }, { signal });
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
  },
};
