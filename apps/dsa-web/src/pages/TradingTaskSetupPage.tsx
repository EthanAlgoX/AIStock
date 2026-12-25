import { isAxiosError } from "axios";
import { UiLiteral } from '../components/i18n/UiLiteral';
import { useUiLanguage } from "../contexts/UiLanguageContext";
import {
  CalendarClock,
  Check,
  Database,
  Play,
  Save,
  ShieldCheck,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { workspaceApi, type WorkspaceRun, type WorkspaceSkill } from "../api/workspace";
import { useWorkspaceRun } from "../hooks/useWorkspaceRun";
import AgentCapabilityPanel from "../components/agent/AgentCapabilityPanel";
import { StrategySkillPicker } from "../components/agent/ResearchStrategySelector";
import DefaultTaskLauncher from "../components/agent/DefaultTaskLauncher";
import {
  countAgentCapabilities,
  EMPTY_AGENT_CAPABILITIES,
  type AgentCapabilityBindings,
} from "../types/capabilities";
import type { ScheduledTaskNavigationState } from "../types/scheduledTasks";
import { cn } from "../utils/cn";

type MarketId = "CN" | "HK" | "US";

type TradingStrategyDraft = {
  name: string;
  objective: string;
  market: MarketId;
  universeMode: "screening" | "watchlist" | "portfolio";
  sourceRunId: string;
  cadence: "5m" | "15m" | "1h" | "1d";
  evaluationWindow: "7d" | "30d" | "90d";
  initialCapital: string;
  maxPositions: string;
  maxPositionPercent: string;
  maxDailyLossPercent: string;
  requireApproval: boolean;
};

const DEFAULT_DRAFT: TradingStrategyDraft = {
  name: "",
  objective: "",
  market: "CN",
  universeMode: "screening",
  sourceRunId: "",
  cadence: "15m",
  evaluationWindow: "30d",
  initialCapital: "1000000",
  maxPositions: "10",
  maxPositionPercent: "15",
  maxDailyLossPercent: "3",
  requireApproval: true,
};

const MARKETS: Array<{ id: MarketId; label: string; description: string }> = [
  { id: "CN", label: "A 股", description: "沪深北模拟市场" },
  { id: "HK", label: "港股", description: "香港模拟市场" },
  { id: "US", label: "美股", description: "美国模拟市场" },
];

const toggleValue = <T,>(items: T[], value: T) => (
  items.includes(value) ? items.filter((item) => item !== value) : [...items, value]
);

export default function TradingTaskSetupPage({ onRunStarted }: { onRunStarted: (run: WorkspaceRun) => void }) {
  const { translate: tx } = useUiLanguage();
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const incomingSource = params.get("sourceRun");
  const [draft, setDraft] = useState<TradingStrategyDraft>(DEFAULT_DRAFT);
  const [sources, setSources] = useState<WorkspaceRun[]>([]);
  const [sourcesError, setSourcesError] = useState("");
  const [selectedSource, setSelectedSource] = useState<WorkspaceRun | null>(null);
  const [sourceError, setSourceError] = useState("");
  const [readRevision, setReadRevision] = useState(0);
  const [taskReadRevision, setTaskReadRevision] = useState(0);
  useEffect(() => {
    let live = true;
    setSourcesError("");
    void workspaceApi.runHistory({kind:"screening",status:"completed",market:draft.market,limit:100})
      .then(page => { if(live) setSources(page.items.filter(run => run.kind === "screening" && run.status === "completed" && run.taskSnapshot.market === draft.market)); })
      .catch(() => { if(live) { setSources([]); setSourcesError("报告目录读取失败，请重试。"); } });
    return () => {live=false;};
  }, [draft.market, readRevision]);
  const [skills, setSkills] = useState<WorkspaceSkill[]>([]);
  const [skillsLoading, setSkillsLoading] = useState(true);
  const [skillsError, setSkillsError] = useState("");
  const [capabilities, setCapabilities] = useState<AgentCapabilityBindings>(EMPTY_AGENT_CAPABILITIES);
  const [saved, setSaved] = useState(false);
  // Only a task created by this draft may be edited. A previous task can have live schedules.
  const draftTask = useRef<{ id: string; version: number } | null>(null);
  const [saveConflict, setSaveConflict] = useState(false);
  const [taskLoading, setTaskLoading] = useState(true);
  const [taskError, setTaskError] = useState("");
  const [saving, setSaving] = useState(false);
  const savingRef = useRef(false);
  const draftRevision = useRef(0);
  const { activeRun, runError, submitting, restoring, busy, startRun: submitRun } = useWorkspaceRun("trading", false);
  const [runtimeError, setRuntimeError] = useState("");
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    let active = true;
    setTaskLoading(true);
    setTaskError("");
    setSkillsLoading(true);
    setSkillsError("");
    void Promise.allSettled([workspaceApi.getCapabilities(), workspaceApi.listTasks("trading")])
      .then(([catalogResult, tasksResult]) => {
        if (!active) return;
        const catalog = catalogResult.status === "fulfilled" ? catalogResult.value : null;
        if (catalog) setSkills(catalog.skills.filter((skill) => skill.enabled));
        else setSkillsError("Skill 目录读取失败，可保存策略后稍后重试。");
        if (tasksResult.status === "rejected") {
          setTaskError("交易提案任务读取失败，请重试。");
          return;
        }
        const task = tasksResult.value[0];
        draftTask.current = null;
        setSaveConflict(false);
        setSaved(false);
        if (!task) {
          if (catalog) setCapabilities(catalog.defaults.trading);
          if (incomingSource) setDraft({ ...DEFAULT_DRAFT, sourceRunId: incomingSource });
          return;
        }
        const config = task.config || {};
        const risk = typeof config.riskPolicy === "object" && config.riskPolicy
          ? config.riskPolicy as Record<string, unknown>
          : {};
        setCapabilities(task.capabilities);
        setDraft({
          ...DEFAULT_DRAFT,
          name: task.name,
          objective: task.objective,
          market: (["CN", "HK", "US"].includes(task.market) ? task.market : "CN") as MarketId,
          // Never fall back to a previous watchlist or report when a linked source is missing.
          universeMode: incomingSource ? "screening" : String(task.subject?.universeMode || "screening") as TradingStrategyDraft["universeMode"],
          sourceRunId: incomingSource || String(task.subject?.sourceRunId || ""),
          cadence: String(config.cadence || "15m") as TradingStrategyDraft["cadence"],
          evaluationWindow: String(config.evaluationWindow || "30d") as TradingStrategyDraft["evaluationWindow"],
          initialCapital: String(config.initialCapital ?? "1000000"),
          maxPositions: String(risk.maxPositions ?? "10"),
          maxPositionPercent: String(risk.maxPositionPercent ?? "15"),
          maxDailyLossPercent: String(risk.maxDailyLossPercent ?? "3"),
          requireApproval: risk.requireApproval !== false,
        });
      })
      .finally(() => {
        if (active) { setSkillsLoading(false); setTaskLoading(false); }
      });
    return () => {
      active = false;
    };
  }, [incomingSource, taskReadRevision]);

  // A saved frozen source may be older than the recent directory page.
  useEffect(() => {
    let active = true;
    if (!draft.sourceRunId) { setSelectedSource(null); return; }
    const listed = sources.find(run => run.id === draft.sourceRunId && run.taskSnapshot.market === draft.market);
    if (listed) { setSelectedSource(listed); setSourceError(""); return; }
    setSelectedSource(null);
    setSourceError("");
    void workspaceApi.getRun(draft.sourceRunId).then(run => {
      if (!active) return;
      const market = MARKETS.find(item => item.id === run.taskSnapshot.market)?.id;
      if (run.id !== draft.sourceRunId || run.kind !== "screening" || run.status !== "completed"
        || !market || (market !== draft.market && run.id !== incomingSource)) {
        setSourceError("来源报告读取失败，不能引用该报告。");
        return;
      }
      if (market !== draft.market) setDraft(current => ({ ...current, market }));
      setSelectedSource(run);
    }).catch(() => { if (active) setSourceError("来源报告读取失败，不能引用该报告。"); });
    return () => {active=false;};
  }, [draft.sourceRunId, draft.market, sources, readRevision, incomingSource]);

  const capabilityCount = countAgentCapabilities(capabilities);
  const sourceReady = selectedSource?.id === draft.sourceRunId && selectedSource?.status === "completed" && selectedSource.taskSnapshot.market === draft.market;
  const inRange = (raw:string, minimum:number, maximum = Infinity) => raw.trim() !== "" && Number.isFinite(Number(raw)) && Number(raw) >= minimum && Number(raw) <= maximum;
  const numericReady = inRange(draft.initialCapital,10000) && inRange(draft.maxPositions,1,100) && Number.isInteger(Number(draft.maxPositions)) && inRange(draft.maxPositionPercent,.1,100) && inRange(draft.maxDailyLossPercent,.1,100);
  const strategyReady = Boolean(!taskLoading && !taskError && numericReady && draft.name.trim() && draft.objective.trim() && (draft.universeMode !== "screening" || sourceReady));
  const sourceChoices = selectedSource && sourceReady && !sources.some(run => run.id === selectedSource.id) ? [selectedSource, ...sources] : sources;

  const updateDraft = <K extends keyof TradingStrategyDraft>(key: K, value: TradingStrategyDraft[K]) => {
    setDraft((current) => ({ ...current, [key]: value, ...(key === "market" && value !== current.market ? {sourceRunId:""} : {}) }));
    if (key === "market" || key === "sourceRunId") { setSelectedSource(null); setSourceError(""); }
    draftRevision.current += 1;
    setSaved(false);
  };

  const toggleCapability = <K extends keyof AgentCapabilityBindings>(key: K, value: AgentCapabilityBindings[K][number]) => {
    setCapabilities((current) => ({...current,[key]:toggleValue(current[key] as Array<string | number>,value)}));
    draftRevision.current += 1;
    setSaved(false);
  };

  const saveDraft = async () => {
    if (!strategyReady || savingRef.current) return null;
    savingRef.current = true;
    setSaving(true);
    const revision = draftRevision.current;
    const payload = {
      name: draft.name.trim(),
      market: draft.market,
      objective: draft.objective.trim(),
      subject: { universeMode: draft.universeMode, sourceRunId: draft.universeMode === "screening" ? draft.sourceRunId : undefined },
      config: {
        cadence: draft.cadence,
        evaluationWindow: draft.evaluationWindow,
        initialCapital: Number(draft.initialCapital),
        riskPolicy: {
          maxPositions: Number(draft.maxPositions),
          maxPositionPercent: Number(draft.maxPositionPercent),
          maxDailyLossPercent: Number(draft.maxDailyLossPercent),
          requireApproval: draft.requireApproval,
        },
        executionMode: "paper",
      },
      capabilities,
    } as const;
    try {
      const previous = draftTask.current;
      const task = previous
        ? await workspaceApi.updateTask(previous.id, {
            ...payload, expectedVersion: previous.version, requireUnscheduled: true,
          })
        : await workspaceApi.createTask({ kind: "trading", ...payload });
      draftTask.current = { id: task.id, version: task.version };
      setSaveConflict(false);
      setSaved(revision === draftRevision.current);
      setRuntimeError("");
      return task;
    } catch (error) {
      const response = isAxiosError<{ detail?: { code?: string }; code?: string }>(error) ? error.response : undefined;
      const code = response?.data?.detail?.code ?? response?.data?.code;
      setSaved(false);
      if (response?.status === 409 && (code === "task_version_conflict" || code === "task_scheduled")) {
        draftTask.current = null;
        setSaveConflict(true);
        setRuntimeError(code === "task_scheduled"
          ? "此策略已关联定时计划。请将当前配置另存为新任务。"
          : "此策略已在其他页面更新。请将当前配置另存为新任务。");
      } else {
        setRuntimeError("交易策略保存失败，请检查能力配置。 ");
      }
      return null;
    } finally {
      savingRef.current = false;
      setSaving(false);
    }
  };

  const startRun = async () => {
    if (!strategyReady || busy || savingRef.current || saveConflict) return;
    // A rejected save never launched a run. Keep the draft editable and do
    // not reconcile it with an unrelated run from the ledger.
    const task = await saveDraft();
    if (!task) return;
    await submitRun(async () => {
      const run = await workspaceApi.runTask(task.id);
      draftTask.current = null;
      setSaved(false);
      if (mountedRef.current) onRunStarted(run);
      return run;
    }, "模拟运行启动未确认，请检查主 Agent 状态和运行记录。");
  };

  const scheduleStrategy = async () => {
    if (!strategyReady || busy || savingRef.current || saveConflict) return;
    const task = await saveDraft();
    if (!task) return;
    const intervalMinutes = draft.cadence === "5m" ? "5" : draft.cadence === "15m" ? "15" : draft.cadence === "1h" ? "60" : "15";
    const state: ScheduledTaskNavigationState = {
      schedulePrefill: {
        sourceLabel: "交易策略",
        kind: "trading",
        name: `${draft.name.trim()}模拟运行计划`,
        market: draft.market,
        strategyRef: task.id,
        strategyName: draft.name.trim(),
        objective: draft.objective,
        scheduleMode: draft.cadence === "1d" ? "daily" : "interval",
        intervalMinutes,
        capabilities,
      },
    };
    if (mountedRef.current) navigate("/schedules?type=trading", { state });
  };

  const renderCapabilityPanel = (className: string) => (
    <AgentCapabilityPanel
      scopeLabel="任务"
      presentation="inline"
      showSkills={false}
      skills={skills}
      selectedSkillIds={capabilities.skillIds}
      onToggleSkill={(id) => toggleCapability("skillIds", id)}
      skillLimitReached={capabilities.skillIds.length >= 3}
      selectedToolIds={capabilities.toolIds}
      onToggleTool={(id) => toggleCapability("toolIds", id)}
      selectedDataSourceIds={capabilities.dataSourceIds}
      onToggleDataSource={(id) => toggleCapability("dataSourceIds", id)}
      selectedMcpIds={capabilities.mcpIds}
      onToggleMcp={(id) => toggleCapability("mcpIds", id)}
      selectedExpertIds={capabilities.expertIds}
      onToggleExpert={(id) => toggleCapability("expertIds", id)}
      selectedExpertTeamIds={capabilities.expertTeamIds}
      onToggleExpertTeam={(id) => toggleCapability("expertTeamIds", id)}
      className={className}
    />
  );

  return (
    <div className="space-y-6 pb-6" data-testid="trading-strategy-workspace">
      <ol className="grid gap-px overflow-hidden rounded-[12px] border border-border bg-border sm:grid-cols-4" aria-label={tx("交易策略配置流程")}>
        {[
          { label: tx("定义策略"), ready: strategyReady },
          { label: tx("设置信号"), ready: true },
          { label: tx("设置研究约束"), ready: true },
          { label: tx("生成提案"), ready: Boolean(activeRun) },
        ].map((step, index) => (
          <li key={step.label} className="flex items-center gap-3 bg-card px-4 py-3">
            <span className={cn("flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-xs font-semibold", step.ready ? "border-primary bg-primary text-primary-foreground" : "border-border bg-background text-muted-text")}>{step.ready ? <Check className="h-3.5 w-3.5" /> : index + 1}</span>
            <span className={step.ready ? "text-sm font-medium text-foreground" : "text-sm text-secondary-text"}>{step.label}</span>
          </li>
        ))}
      </ol>

      <DefaultTaskLauncher kind="trading" market={draft.market} onRunStarted={onRunStarted} />
      <div className="grid items-start gap-5">
        <div className="space-y-5">
          <div className="overflow-hidden rounded-[14px] border border-border bg-card shadow-soft-card">
            <section className="border-b border-border/70 px-5 py-5 sm:px-6" aria-labelledby="trading-definition-heading">
              <h2 id="trading-definition-heading" className="text-base font-semibold text-foreground">{tx("策略定义")}</h2>
              <p className="mt-1 text-sm text-secondary-text">{tx("最近的配置仅用于预填。首次保存会新建策略，已有策略和定时计划保持不变。")}</p>
              <div className="mt-4 grid gap-4 sm:grid-cols-2">
                <label className="text-sm font-medium text-foreground">{tx("策略名称")}<input value={draft.name} onChange={(event) => updateDraft("name", event.target.value)} placeholder={tx("例如：高质量趋势跟踪")} className="mt-2 h-10 w-full rounded-[9px] border border-border bg-background px-3 text-sm text-foreground outline-none focus:border-primary" /></label>
                <label className="text-sm font-medium text-foreground">{tx("候选范围")}<select value={draft.universeMode} onChange={(event) => updateDraft("universeMode", event.target.value as TradingStrategyDraft["universeMode"])} className="mt-2 h-10 w-full rounded-[9px] border border-border bg-background px-3 text-sm text-foreground outline-none focus:border-primary"><option value="screening">{tx("指定选股结果")}</option><option value="watchlist">{tx("我的自选股")}</option><option value="portfolio">{tx("持仓管理中的现有持仓")}</option></select></label>
              </div>
              {draft.universeMode === "screening" && <label className="mt-4 block text-sm font-medium text-foreground"><UiLiteral text={"选股来源"} /><select aria-label={tx("选股来源")} className="min-h-10 rounded-lg border border-border bg-background px-3 py-2 text-sm mt-2 w-full" value={draft.sourceRunId} onChange={e => updateDraft("sourceRunId", e.target.value)}><option value=""><UiLiteral text={"请选择已完成的选股结果"} /></option>{sourceChoices.map(run => <option value={run.id} key={run.id}>{run.taskSnapshot.name} · {new Date(run.createdAt).toLocaleString()}</option>)}</select><span className="mt-1 block text-xs text-muted-text"><UiLiteral text={"启动时冻结该报告的股票与来源日期。历史候选不代表最新行情；没有结果请先完成选股。"} /></span></label>}
              <label className="mt-4 block text-sm font-medium text-foreground">{tx("交易逻辑")}<textarea value={draft.objective} onChange={(event) => updateDraft("objective", event.target.value)} placeholder={tx("例如：从高质量候选池中寻找中期趋势确认的公司；信号冲突时保持现金，并要求专家团复核重大基本面变化")} className="mt-2 min-h-28 w-full resize-y rounded-[9px] border border-border bg-background px-3 py-2.5 text-sm leading-6 text-foreground outline-none focus:border-primary" /></label>
              <div className="mt-4 grid gap-2 sm:grid-cols-3">
                {MARKETS.map((market) => (
                  <button key={market.id} type="button" aria-pressed={draft.market === market.id} onClick={() => updateDraft("market", market.id)} className={cn("flex min-h-16 items-center justify-between rounded-[10px] border px-4 py-3 text-left transition-colors", draft.market === market.id ? "border-primary/35 bg-primary/10" : "border-border bg-background hover:border-primary/25 hover:bg-hover/40")}>
                    <span><span className="block text-sm font-semibold text-foreground">{tx(market.label)}</span><span className="mt-1 block text-xs text-muted-text">{tx(market.description)}</span></span>
                    {draft.market === market.id ? <Check className="h-4 w-4 text-primary" /> : null}
                  </button>
                ))}
              </div>
            </section>

            <section className="border-b border-border/70 px-5 py-5 sm:px-6" aria-labelledby="trading-signal-heading">
              <h2 id="trading-signal-heading" className="text-base font-semibold text-foreground">{tx("信号与运行节奏")}</h2>
              <p className="mt-1 text-sm text-secondary-text">{tx("以下时间参数用于描述研究场景；当前不运行回测或模拟撮合。")}</p>
              <div className="mt-4 grid gap-4 sm:grid-cols-3">
                <label className="text-sm font-medium text-foreground">{tx("信号检查频率")}<select value={draft.cadence} onChange={(event) => updateDraft("cadence", event.target.value as TradingStrategyDraft["cadence"])} className="mt-2 h-10 w-full rounded-[9px] border border-border bg-background px-3 text-sm text-foreground outline-none focus:border-primary"><option value="5m">{tx("每 5 分钟")}</option><option value="15m">{tx("每 15 分钟")}</option><option value="1h">{tx("每小时")}</option><option value="1d">{tx("每日收盘后")}</option></select></label>
                <label className="text-sm font-medium text-foreground">{tx("评估窗口")}<select value={draft.evaluationWindow} onChange={(event) => updateDraft("evaluationWindow", event.target.value as TradingStrategyDraft["evaluationWindow"])} className="mt-2 h-10 w-full rounded-[9px] border border-border bg-background px-3 text-sm text-foreground outline-none focus:border-primary"><option value="7d">{tx("连续 7 天")}</option><option value="30d">{tx("连续 30 天")}</option><option value="90d">{tx("连续 90 天")}</option></select></label>
                <div className="rounded-[10px] border border-success/20 bg-success/5 px-3 py-2.5"><span className="block text-xs text-muted-text">{tx("执行模式")}</span><span className="mt-1 block text-sm font-semibold text-success">{tx("研究提案 · 无订单、无模拟成交")}</span></div>
              </div>
            </section>

            <section className="border-b border-border/70 px-5 py-5 sm:px-6" aria-labelledby="trading-risk-heading">
              <div className="flex items-center gap-2"><ShieldCheck className="h-4 w-4 text-primary" /><h2 id="trading-risk-heading" className="text-base font-semibold text-foreground">{tx("提案风险参数")}</h2></div>
              <p className="mt-1 text-sm text-secondary-text">{tx("目前仅校验参数范围并生成提案，尚未结合账户执行风控评估。")}</p>
              <div className="mt-4 grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                <label className="text-sm font-medium text-foreground">{tx("模拟初始资金")}<input type="number" min="10000" step="0.01" value={draft.initialCapital} onChange={(event) => updateDraft("initialCapital", event.target.value)} className="mt-2 h-10 w-full rounded-[9px] border border-border bg-background px-3 text-sm text-foreground outline-none focus:border-primary" /></label>
                <label className="text-sm font-medium text-foreground">{tx("最大持仓数")}<input type="number" min="1" max="100" value={draft.maxPositions} onChange={(event) => updateDraft("maxPositions", event.target.value)} className="mt-2 h-10 w-full rounded-[9px] border border-border bg-background px-3 text-sm text-foreground outline-none focus:border-primary" /></label>
                <label className="text-sm font-medium text-foreground">{tx("单股仓位上限（%）")}<input type="number" min="0.1" max="100" step="0.1" value={draft.maxPositionPercent} onChange={(event) => updateDraft("maxPositionPercent", event.target.value)} className="mt-2 h-10 w-full rounded-[9px] border border-border bg-background px-3 text-sm text-foreground outline-none focus:border-primary" /></label>
                <label className="text-sm font-medium text-foreground">{tx("单日亏损上限（%）")}<input type="number" min="0.1" max="100" step="0.1" value={draft.maxDailyLossPercent} onChange={(event) => updateDraft("maxDailyLossPercent", event.target.value)} className="mt-2 h-10 w-full rounded-[9px] border border-border bg-background px-3 text-sm text-foreground outline-none focus:border-primary" /></label>
              </div>
              {!numericReady && <p role="alert" className="mt-3 text-sm text-danger">{tx("初始资金至少为 10000；持仓数须为 1–100 的整数；仓位和亏损上限须为 0.1–100 的有效数字。")}</p>}
              <label className="mt-4 flex items-start gap-3 rounded-[10px] border border-border bg-background px-4 py-3 text-sm text-foreground"><input type="checkbox" checked={draft.requireApproval} onChange={(event) => updateDraft("requireApproval", event.target.checked)} className="mt-0.5 h-4 w-4 accent-primary" /><span><span className="font-medium">{tx("要求提案注明人工复核")}</span><span className="mt-1 block text-xs leading-5 text-muted-text">{tx("这是研究约束，当前没有订单确认或成交功能。")}</span></span></label>
            </section>

            <section className="border-b border-border/70 px-5 py-5 sm:px-6" aria-labelledby="trading-skills-heading">
              <h2 id="trading-skills-heading" className="text-base font-semibold text-foreground">{tx("交易策略 Skill（可选）")}</h2>
              <p className="mt-1 text-sm leading-6 text-secondary-text">{tx("交易逻辑与所选 Skill 共同组成这份自定义策略，用于研究信号和生成模拟提案；不另选执行流程，也不改变上方提案风险参数。")}</p>
              <StrategySkillPicker skills={skills} selectedIds={capabilities.skillIds} onToggle={(id) => toggleCapability("skillIds", id)} loading={skillsLoading} error={tx(skillsError)} />
            </section>
            <section className="px-5 py-5 sm:px-6" aria-labelledby="trading-capability-heading">
              <div className="flex flex-col gap-4">
                <div><h2 id="trading-capability-heading" className="text-base font-semibold text-foreground">{tx("专家协作与数据工具")}</h2><p className="mt-1 text-sm text-secondary-text">{tx("已选择")}{" "}{capabilityCount} {" "}{tx("项能力。专家可以参与信号复核和交易提案评审。")}</p></div>
                {renderCapabilityPanel("mt-4 w-full")}
              </div>
              <div className="mt-5 flex flex-col gap-3 border-t border-border/70 pt-5 sm:flex-row sm:items-center sm:justify-between">
                <p className="flex items-start gap-2 text-xs leading-5 text-muted-text"><Database className="mt-0.5 h-3.5 w-3.5 shrink-0" />{tx("策略定义和能力绑定会保存到后端；每次模拟运行都会冻结独立快照。")}</p>
                <div className="flex flex-wrap gap-2">
                  <button type="button" disabled={!strategyReady || saving || busy} className="btn-secondary inline-flex items-center gap-2 disabled:opacity-45" onClick={() => void saveDraft()}>
                    <Save className="h-4 w-4" />{tx(saveConflict ? "另存为新任务" : "保存交易策略")}
                  </button>
                  <button type="button" disabled={!strategyReady || saving || busy || saveConflict} className="btn-secondary inline-flex items-center gap-2 disabled:cursor-not-allowed disabled:opacity-45" onClick={() => void scheduleStrategy()}>
                    <CalendarClock className="h-4 w-4" />{tx("创建定时计划")}
                  </button>
                  <button type="button" disabled={!strategyReady || saving || busy || saveConflict} className="btn-primary inline-flex items-center gap-2 disabled:cursor-not-allowed disabled:opacity-45" onClick={() => void startRun()}>
                    <Play className="h-4 w-4" />{restoring ? tx("恢复运行状态…") : submitting ? tx("正在提交…") : tx("生成交易提案")}
                  </button>
                </div>
              </div>
              {saved ? <p role="status" className="mt-3 text-xs font-medium text-success">{tx("交易策略已保存到后端工作区。")}</p> : null}
            </section>
          </div>

          {taskError && <p role="alert" className="flex items-center gap-3 text-sm text-danger">{tx(taskError)}<button className="btn-secondary" onClick={() => setTaskReadRevision(value => value + 1)}>{tx("重试")}</button></p>}
          {draft.universeMode === "screening" && (sourceError || sourcesError) && <p role="alert" className="flex items-center gap-3 text-sm text-danger">{tx(sourceError || sourcesError)}<button className="btn-secondary" onClick={() => setReadRevision(value => value + 1)}>{tx("重试")}</button></p>}
          {runError || runtimeError ? <p role="alert" className="text-sm text-danger">{tx(runtimeError || runError)}</p> : null}
        </div>

      </div>

    </div>
  );
}
