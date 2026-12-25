import { describe, expect, it } from "vitest";

import { workspaceUsageLabel } from "../workspaceOutcome";

const update = (decisionBackend?: string) => ({
  id: "update", type: "PortfolioUpdate", title: "策略账户更新",
  content: decisionBackend ? { decisionBackend } : { decisionEngine: "agent" },
  version: 1, createdAt: "2026-01-01T00:00:00Z",
});

describe("workspaceUsageLabel", () => {
  it.each(["llm", "jev", "rules", undefined])("prioritizes recorded usage for %s", backend => {
    expect(workspaceUsageLabel({
      artifacts: [update(backend)],
      usage: { recorded: true, tokens: 567, calls: 2, estimatedTokens: 34, note: "" },
    })).toBe("567 tokens · 2 次调用 · 其中估算 34 tokens");
  });

  it("shows zero only for an explicitly identified rule run", () => {
    expect(workspaceUsageLabel({ artifacts: [update("rules")] })).toContain("Token 消耗为 0");
  });

  it.each(["llm", "jev", undefined])("treats missing usage as unknown for %s", backend => {
    expect(workspaceUsageLabel({
      artifacts: [update(backend)],
      usage: { recorded: false, tokens: 0, calls: 0, estimatedTokens: 0, note: "" },
    })).toContain("不能视为零消耗");
  });
});
