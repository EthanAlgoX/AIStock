import type { WorkspaceTaskKind } from "../api/workspace";

// Only opaque request IDs live here. AuthProvider clears this namespace when
// the active account changes. A private browser may refuse sessionStorage.
function key(kind: WorkspaceTaskKind) {
  return "dsa.runReceipt." + (localStorage.getItem("investcrew.activeIdentity") || "local") + "." + kind;
}

export function rememberedReceipt(kind: WorkspaceTaskKind): string | undefined {
  try {
    const id = sessionStorage.getItem(key(kind));
    return id && /^[A-Za-z0-9_-]{16,64}$/.test(id) ? id : undefined;
  } catch { return undefined; }
}

export function rememberReceipt(kind: WorkspaceTaskKind, id: string) {
  try { sessionStorage.setItem(key(kind), id); } catch { /* keep the in-memory request */ }
}

export function forgetReceipt(kind: WorkspaceTaskKind, id: string) {
  try {
    if (rememberedReceipt(kind) === id) sessionStorage.removeItem(key(kind));
  } catch { /* storage is unavailable */ }
}

export class UnconfirmedRun extends Error {
  readonly requestId: string;
  constructor(requestId: string) {
    super("提交结果未确认，请先核对运行记录。");
    this.requestId = requestId;
  }
}
