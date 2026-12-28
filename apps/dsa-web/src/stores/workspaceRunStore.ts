import { create } from "zustand";
import { workspaceApi, type WorkspaceRun, type WorkspaceTaskKind } from "../api/workspace";
import { getParsedApiError } from "../api/error";
import { isExternalPortfolioRun } from "../utils/workspaceOutcome";

import { forgetReceipt, rememberedReceipt, rememberReceipt, UnconfirmedRun } from "../utils/runReceipt";

type RunState = {
  pendingRequest?: string;
  missingReceipts?: number;
  run: WorkspaceRun | null;
  submitting: boolean;
  restoring: boolean;
  error: string;
  startError: string;
  revision: number;
};

export const EMPTY_RUN_STATE: RunState = {
  run: null, submitting: false, restoring: true, error: "", startError: "", revision: 0,
};

export const isRunActive = (run: WorkspaceRun | null) => (
  run?.status === "queued" || run?.status === "running"
);

// UI state outlives routes. Runs themselves remain owned by the backend;
// a fresh browser session restores the latest manual run from its ledger.
export const useWorkspaceRunStore = create<{
  runs: Partial<Record<WorkspaceTaskKind, RunState>>;
  refresh: (kind: WorkspaceTaskKind) => Promise<void>;
  start: (kind: WorkspaceTaskKind, submit: () => Promise<WorkspaceRun>, failureMessage: string) => Promise<void>;
  cancel: (kind: WorkspaceTaskKind) => Promise<void>;
}>((set, get) => {
  // Keep request revisions outside private state: an identity reset must never
  // reuse a revision still held by the previous user's in-flight request.
  let requestRevision = 0;
  const read = (kind: WorkspaceTaskKind) => get().runs[kind] ?? EMPTY_RUN_STATE;
  const patch = (kind: WorkspaceTaskKind, value: Partial<RunState>) => {
    set((state) => ({ runs: { ...state.runs, [kind]: { ...read(kind), ...value } } }));
  };
  return {
    runs: {},
    refresh: async (kind) => {
      const before = read(kind);
      if (before.submitting) return;
      const revision = ++requestRevision;
      patch(kind, { revision });
      const receipt = before.pendingRequest ?? (!before.run ? rememberedReceipt(kind) : undefined);
      try {
        if (receipt) {
          const run = await workspaceApi.getRunReceipt(receipt);
          if (read(kind).revision !== revision) return;
          forgetReceipt(kind, receipt);
          patch(kind, { run, restoring: false, pendingRequest: undefined, missingReceipts: 0, error: "", startError: "" });
          return;
        }
        let id = before.run?.id;
        if (!id) {
          const runs = (await workspaceApi.listRuns(kind)).filter((run) =>
            run.triggerType === "manual" && !isExternalPortfolioRun(run)
          );
          id = (runs.find(isRunActive) ?? runs[0])?.id;
        }
        const run = id ? await workspaceApi.getRun(id) : null;
        if (read(kind).revision === revision) patch(kind, {
          run: run && isExternalPortfolioRun(run) ? null : run, restoring: false, error: "",
        });
      } catch (error) {
        if (read(kind).revision !== revision) return;
        if (receipt) {
          const misses = (before.missingReceipts ?? 0) + Number(getParsedApiError(error).status === 404);
          if (misses >= 5) {
            forgetReceipt(kind, receipt);
            patch(kind, { restoring: false, pendingRequest: undefined, missingReceipts: 0, error: "",
              startError: "尚未找到本次提交的回执，请核对运行记录后再试。" });
          } else {
            patch(kind, { restoring: true, pendingRequest: receipt, missingReceipts: misses,
              error: "正在查询本次提交的回执，暂时请勿重复提交。" });
          }
          return;
        }
        patch(kind, {
          ...(getParsedApiError(error).status === 404 ? { run: null, restoring: true } : {}),
          error: "运行状态读取失败，正在自动重试；后台任务不会因此停止。",
        });
      }
    },
    start: async (kind, submit, failureMessage) => {
      const before = read(kind);
      if (before.restoring || before.submitting || isRunActive(before.run)) return;
      const revision = ++requestRevision;
      patch(kind, { submitting: true, error: "", startError: "", revision });
      try {
        const run = await submit();
        if (read(kind).revision === revision) patch(kind, { run, submitting: false });
      } catch (error) {
        if (read(kind).revision !== revision) return;
        if (error instanceof UnconfirmedRun) {
          rememberReceipt(kind, error.requestId);
          patch(kind, { submitting: false, run: null, restoring: true, pendingRequest: error.requestId, missingReceipts: 0 });
          await get().refresh(kind);
          return;
        }
        const parsed = getParsedApiError(error);
        if (parsed.status && parsed.status >= 400 && parsed.status < 500) {
          patch(kind, { submitting: false, startError: parsed.message || failureMessage });
          return;
        }
        // A lost HTTP response does not prove the backend rejected the run.
        // Reconcile with the ledger before allowing another submission.
        patch(kind, { submitting: false, run: null, restoring: true, startError: failureMessage });
        await get().refresh(kind);
        if (isRunActive(read(kind).run)) patch(kind, { startError: "" });
      }
    },
    cancel: async (kind) => {
      const run = read(kind).run;
      if (!isRunActive(run) || !run || isExternalPortfolioRun(run)) return;
      try {
        await workspaceApi.cancelRun(run.id);
        if (read(kind).run?.id !== run.id) return;
        await get().refresh(kind);
      } catch {
        if (read(kind).run?.id !== run.id) return;
        patch(kind, { error: "停止请求未确认，请重试；当前状态以后台为准。" });
      }
    },
  };
});
