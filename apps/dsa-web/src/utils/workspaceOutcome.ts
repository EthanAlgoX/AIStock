import type { WorkspaceArtifact, WorkspaceRun } from "../api/workspace";

const OUTCOMES = {
  pending: "运行中", produced: "已产出", empty: "无符合条件候选", proposal: "提案已生成",
  partial: "部分产出", blocked: "任务受阻", unverified: "成果待核实", failed: "运行失败", cancelled: "已停止",
};

// A proposal can reference a portfolio, and an ordinary task can be disabled.
// Only the executor's receipt identifies an account update in the shared ledger.
export function isExternalPortfolioRun(run: WorkspaceRun): boolean {
  if (run.kind !== "trading" || run.resultSummary?.externalExecutor !== true) return false;
  const id = run.taskSnapshot.config?.portfolioId;
  return typeof id === "number" ? Number.isSafeInteger(id) && id > 0 : typeof id === "string" && /^[1-9]\d*$/.test(id);
}

export function workspaceRunLabel(run: WorkspaceRun): string {
  if (run.status === "queued") return "排队中";
  if (run.status === "running") return "运行中";
  if (run.outcome?.status === "empty" && run.kind === "trading" && run.taskSnapshot.config?.portfolioId) return "暂无新交易日";
  if (run.outcome) return OUTCOMES[run.outcome.status];
  return run.status === "completed" ? "运行结束 · 成果待核实" : run.status === "failed" ? "运行失败" : "已停止";
}

export function workspaceUsageLabel({ usage, artifacts }: Pick<WorkspaceRun, "usage" | "artifacts">): string {
  if (usage?.recorded) {
    return `${usage.tokens.toLocaleString()} tokens · ${usage.calls} 次调用 · 其中估算 ${usage.estimatedTokens.toLocaleString()} tokens`;
  }
  // Older PortfolioUpdate records do not identify the decision backend.
  const rulesOnly = artifacts.some(({ type, content }) =>
    type === "PortfolioUpdate" && content !== null && typeof content === "object"
    && "decisionBackend" in content && content.decisionBackend === "rules"
  );
  return rulesOnly ? "固定规则运行，未调用模型，Token 消耗为 0" : "暂无可归属的用量记录，不能视为零消耗";
}

export function workspaceRunTone(run: WorkspaceRun): string {
  if (["blocked", "partial", "unverified"].includes(run.outcome?.status || "")) return "text-warning";
  if (run.status === "failed") return "text-danger";
  if (run.status === "running" || run.status === "queued") return "text-warning";
  return run.outcome && ["produced", "empty", "proposal"].includes(run.outcome.status) ? "text-success" : "text-secondary-text";
}

export function visibleWorkspaceArtifacts(artifacts: WorkspaceArtifact[]): WorkspaceArtifact[] {
  // Old free-form screening answers were copied into both contracts. Show the
  // answer once; the original payload remains available in the retained result.
  return artifacts.filter((artifact) => !(artifact.type === "ScreenSpec" && artifact.text?.trim()
    && artifacts.some((other) => other.type === "CandidateList" && other.text === artifact.text
      && JSON.stringify(other.content) === JSON.stringify(artifact.content))))
    .map((artifact) => artifact.type === "ScreenSpec" && artifact.text?.trim()
      && artifacts.some((other) => other.type === "CandidateList" && other.text === artifact.text)
      ? { ...artifact, text: null } : artifact);
}
