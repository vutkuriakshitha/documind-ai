// What the workspace knows. The modules read it and change it; nothing is stored in the page itself.
export const state = {
  me: { user: null, accounts: false, usage: {}, limits: {} },
  health: null,
  docs: [], // server list
  collections: [],
  pending: new Map(), // temporary id -> upload that the server hasn't confirmed yet
  rows: new Map(), // id -> library row
  scope: [], // ids of the documents to ask about; empty means all of them
  chats: [],
  chat: null, // the open chat: { id, title, share }
  busy: null, // the answer being written
  asked: new Set(), // files that a question waited for
  written: localStorage.getItem("documind-written") !== "no",
};

export const isReady = (doc) => doc.status === "ready";
export const inProgress = (doc) => ["uploading", "queued", "processing"].includes(doc.status);
export const isWide = () => matchMedia("(min-width: 1180px)").matches;
export const isPhone = () => matchMedia("(max-width: 799px)").matches;
