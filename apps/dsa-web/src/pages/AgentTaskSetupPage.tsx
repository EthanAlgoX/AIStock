import { agentApi, type AgentModel } from '../api/agent';
import ResearchExecutionReceipt from '../components/agent/ResearchExecutionReceipt';
import { RESEARCH_MARKETS, type ResearchMarket, localizedStockName } from '../utils/markets';
import { suffixMarket, normalizeStockCode } from '../utils/stockCode';
import { useUiLanguage } from "../contexts/UiLanguageContext";
import {
  ArrowRight,
  CalendarClock,
  Check,
  CircleAlert,
  Database,
  LoaderCircle,
  Network,
  Play,
  Search,
  SlidersHorizontal,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { workspaceApi, type WorkspaceRun, type WorkspaceSkill } from "../api/workspace";
import { useWorkspaceRun } from "../hooks/useWorkspaceRun";
import { loadResearchStrategies } from "../api/researchStrategies";
import { strategyDraftsApi } from "../api/strategyDrafts";
import WorkflowArtifact from "../components/agent/WorkflowArtifact";
import { visibleWorkspaceArtifacts, workspaceRunLabel } from "../utils/workspaceOutcome";
import AgentCapabilityPanel from "../components/agent/AgentCapabilityPanel";
import ResearchStrategySelector, { type ResearchStrategyOption } from "../components/agent/ResearchStrategySelector";
import { AppPage, PageHeader } from "../components/common";
import ChoiceList from "../components/common/ChoiceList";
import DefaultTaskLauncher from "../components/agent/DefaultTaskLauncher";
import { useStockIndex } from "../hooks/useStockIndex";
import {
  countAgentCapabilities,
  EMPTY_AGENT_CAPABILITIES,
  normalizeAgentCapabilities,
  type AgentCapabilityBindings,
} from "../types/capabilities";
import type { StockIndexItem } from "../types/stockIndex";
import type { ScheduledTaskNavigationState } from "../types/scheduledTasks";
import { cn } from "../utils/cn";

type WorkspaceMode = "research" | "screening";
type MarketId = ResearchMarket;

type PersistedTaskWorkspace = {
  market: MarketId;
  query: string;
  selectedStock: StockIndexItem | null;
  objective: string;
  industry: string;
  candidateCount: string;
  capabilities: AgentCapabilityBindings;
  strategyVersionId?: string;
  deepResearchCount?: string;
  deepResearchVersionId?: string;
  runId?: string;
  customResearch?: boolean;
};

const TASK_DRAFT_KEYS: Record<WorkspaceMode, string> = {
  research: "dsa.research-task-draft.v1",
  screening: "dsa.screening-task-draft.v1",
};

const EMPTY_TASK_WORKSPACE: PersistedTaskWorkspace = {
  market: "CN",
  query: "",
  selectedStock: null,
  objective: "",
  industry: "",
  candidateCount: "20",
  capabilities: EMPTY_AGENT_CAPABILITIES,
};

const readTaskWorkspace = (mode: WorkspaceMode): PersistedTaskWorkspace => {
  if (typeof window === "undefined") return EMPTY_TASK_WORKSPACE;
  try {
    const stored = window.localStorage.getItem(TASK_DRAFT_KEYS[mode]);
    if (!stored) return EMPTY_TASK_WORKSPACE;
    const parsed = JSON.parse(stored) as Partial<PersistedTaskWorkspace>;
    return {
      ...EMPTY_TASK_WORKSPACE,
      ...parsed,
      capabilities: normalizeAgentCapabilities(parsed.capabilities),
    };
  } catch {
    return EMPTY_TASK_WORKSPACE;
  }
};

const persistTaskWorkspace = (mode: WorkspaceMode, workspace: PersistedTaskWorkspace) => {
  window.localStorage.setItem(TASK_DRAFT_KEYS[mode], JSON.stringify(workspace));
};

const MARKETS = RESEARCH_MARKETS;

const COPY = {
  research: {
    eyebrow: "Agent research task",
    title: "个股研究",
    description: "选择股票与研究策略，再按需邀请专家。预设策略已包含研究方法，自定义组合时才选择 Skill。",
    action: "运行单股分析",
  },
  screening: {
    eyebrow: "Agent screening task",
    title: "策略选股",
    description: "选择筛选策略，按需深研候选股票。筛选规则负责候选排名，Agent 与专家负责研究和解读。",
    action: "运行选股任务",
  },
} as const;

const marketMatches = (item: StockIndexItem, market: MarketId) => (
  market === "CN" ? item.market === "CN" || item.market === "BSE" : item.market === market
);

const toggleValue = <T,>(items: T[], value: T) => (
  items.includes(value) ? items.filter((item) => item !== value) : [...items, value]
);

export default function AgentTaskSetupPage({ mode, embedded = false, onRunStarted }: { mode: WorkspaceMode; embedded?: boolean; onRunStarted?: (run: WorkspaceRun) => void }) {
  const { translate: tx, language } = useUiLanguage();
  const copy = COPY[mode];
  const [runModels, setRunModels] = useState<AgentModel[]>([]);
  const [chosenModel, setChosenModel] = useState('');
  const [codexProblem, setCodexProblem] = useState('');
  const [checkingModel, setCheckingModel] = useState(mode === 'research');
  useEffect(() => {
    if (mode !== 'research') return;
    let active = true;
    setCheckingModel(true);
    setCodexProblem('');
    setRunModels([]);
    setChosenModel('');
    void agentApi.getStatus().then(async (status) => {
      if (!active || status.backend !== 'codex_app_server') return;
      if (!status.available || !status.isolationVerified || status.route !== 'chatgpt_subscription') {
        setCodexProblem(status.message || '本机 Codex 订阅或隔离未确认，请在投研助理检查连接。');
        return;
      }
      const items = (await agentApi.getModels()).filter((item) => item.provider === 'codex_app_server');
      if (!active) return;
      setRunModels(items);
      if (!items.length) setCodexProblem('Codex 未返回可用模型，请在投研助理刷新连接。');
    }).catch(() => {
      if (active) setCodexProblem('暂时无法确认研究模型，请刷新连接后再运行。');
    }).finally(() => { if (active) setCheckingModel(false); });
    return () => { active = false; };
  }, [mode]);
  const pinnedModel = mode === 'research'
    ? chosenModel || runModels.find(item => item.isPrimary)?.model || runModels[0]?.model
    : undefined;
  const modelBlocked = mode === 'research' && (checkingModel || Boolean(codexProblem));
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const sourceSession = searchParams.get("sourceSession");
  const [sourceSkillId, setSourceSkillId] = useState("");
  const [sourceError, setSourceError] = useState("");
  const initialWorkspace = useMemo(() => readTaskWorkspace(mode), [mode]);
  const [market, setMarket] = useState<MarketId>(initialWorkspace.market);
  const [query, setQuery] = useState(initialWorkspace.query);
  const [selectedStock, setSelectedStock] = useState<StockIndexItem | null>(initialWorkspace.selectedStock);
  const [objective, setObjective] = useState(initialWorkspace.objective);
  const [industry, setIndustry] = useState(initialWorkspace.industry);
  const [candidateCount, setCandidateCount] = useState(initialWorkspace.candidateCount);
  const [deepResearchCount, setDeepResearchCount] = useState(initialWorkspace.deepResearchCount || "0");
  const [deepResearchVersionId, setDeepResearchVersionId] = useState(initialWorkspace.deepResearchVersionId || "");
  const [customRequested, setCustomRequested] = useState(initialWorkspace.customResearch ?? initialWorkspace.capabilities.skillIds.length > 0);
  const [skills, setSkills] = useState<WorkspaceSkill[]>([]);
  const [skillsLoading, setSkillsLoading] = useState(true);
  const [skillsError, setSkillsError] = useState("");
  const [capabilities, setCapabilities] = useState<AgentCapabilityBindings>(initialWorkspace.capabilities);
  const { activeRun, runError, submitting, restoring, busy, startRun } = useWorkspaceRun(mode, !embedded);
  const showRunPreview = Boolean(activeRun || submitting || runError);
  const [workflows, setWorkflows] = useState<ResearchStrategyOption[]>([]);
  const [preferredVersionId, setStrategyVersionId] = useState(initialWorkspace.strategyVersionId || "");
  const [versionSelectedByUser, setVersionSelectedByUser] = useState(false);
  const [workflowsLoading, setWorkflowsLoading] = useState(true);
  const compatibleWorkflows = workflows.filter((item) => item.market.toUpperCase() === market && item.currentStrategyPurpose === (mode === "research" ? "research_report" : "candidate_screening"));
  const researchWorkflows = workflows.filter((item) => item.market.toUpperCase() === market && item.currentStrategyPurpose === "research_report");
  const researchVersionId = String((researchWorkflows.find((item) => String(item.currentPublishedVersionId) === deepResearchVersionId) || researchWorkflows.find((item) => item.name === "单股研究 · A股配置") || researchWorkflows[0])?.currentPublishedVersionId || "");
  const importedResearchVersionId = mode === "research" && sourceSkillId && !versionSelectedByUser
    ? compatibleWorkflows.find((item) => !item.fixedSkillIds.length)?.currentPublishedVersionId : undefined;
  const effectivePreferredVersionId = importedResearchVersionId ? String(importedResearchVersionId) : preferredVersionId;
  const strategyVersionId = String((compatibleWorkflows.find((item) => String(item.currentPublishedVersionId) === effectivePreferredVersionId)
    || compatibleWorkflows.find((item) => item.name === (mode === "research" ? "单股研究 · A股配置" : "多因子选股 · A股配置")) || compatibleWorkflows[0])?.currentPublishedVersionId || "");
  const [workflowError, setWorkflowError] = useState("");
  useEffect(() => {
    if (!sourceSession) return;
    let active = true;
    strategyDraftsApi.sync(sourceSession).then((source) => {
      if (!active) return;
      if (!source?.skillId || source.kind !== mode) {
        setSourceError("请先在投研助理保存对应类型的策略 Skill。");
        return;
      }
      setSourceError("");
      setSourceSkillId(source.skillId);
      setCapabilities((current) => ({ ...current, skillIds: [source.skillId!] }));
      setObjective(source.draft.objective || "");
      if (mode === "research") setCustomRequested(true);
    }).catch(() => { if (active) setSourceError("无法读取投研助理中的策略，请返回后重试。"); });
    return () => { active = false; };
  }, [sourceSession, mode]);

  const stockIndex = useStockIndex(mode === "research", market);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);
  const [restoredRunId, setRestoredRunId] = useState<string | null>(initialWorkspace.runId || null);

  if (activeRun && restoredRunId !== activeRun.id) {
    setRestoredRunId(activeRun.id);
    const task = activeRun.taskSnapshot;
    const stock = String(task.subject.stock || "");
    setMarket(task.market === "GLOBAL" ? "CN" : task.market);
    setObjective(task.objective);
    setIndustry(String(task.subject.industry || ""));
    setCandidateCount(String(task.config.candidateCount || "20"));
    setDeepResearchCount(String(task.config.deepResearchCount || 0));
    setDeepResearchVersionId(String(task.config.deepResearchVersionId || ""));
    setStrategyVersionId(task.config.strategyVersionId ? String(task.config.strategyVersionId) : "");
    setCapabilities(task.capabilities);
    setCustomRequested(task.capabilities.skillIds.length > 0);
    if (mode === "research" && stock) {
      setQuery(stock);
      setSelectedStock({ canonicalCode: stock, displayCode: stock, nameZh: String(task.subject.stockName || stock), market: task.market === "GLOBAL" ? "CN" : task.market, assetType: task.market === "CRYPTO" ? "crypto" : "stock", active: true });
    }
  }

  useEffect(() => {
    persistTaskWorkspace(mode, { market, query, selectedStock, objective, industry, candidateCount, capabilities, strategyVersionId, deepResearchCount, deepResearchVersionId: researchVersionId, customResearch: customRequested, runId: activeRun?.id });
  }, [mode, market, query, selectedStock, objective, industry, candidateCount, capabilities, strategyVersionId, deepResearchCount, researchVersionId, customRequested, activeRun?.id]);

  useEffect(() => {
    let active = true;
    void loadResearchStrategies(mode).then((configured) => {
      if (active) setWorkflows(configured);
    }).catch(() => { if (active) setWorkflowError("策略目录读取失败，请刷新后重试。"); })
      .finally(() => { if (active) setWorkflowsLoading(false); });
    return () => { active = false; };
  }, [mode]);

  useEffect(() => {
    let active = true;
    void workspaceApi.getCapabilities()
      .then((catalog) => {
        if (!active) return;
        setSkills(catalog.skills.filter((skill) => skill.enabled));
        const valid = {
          skillIds: new Set(catalog.skills.filter((item) => item.enabled).map((item) => item.id)),
          toolIds: new Set(catalog.tools.filter((item) => item.enabled).map((item) => item.id)),
          mcpIds: new Set(catalog.mcpServers.filter((item) => item.selectable).map((item) => item.id)),
          dataSourceIds: new Set(catalog.dataSources.filter((item) => item.selectable).map((item) => item.sourceId)),
          expertIds: new Set(catalog.experts.filter((item) => item.enabled).map((item) => item.id)),
          expertTeamIds: new Set(catalog.expertTeams.filter((item) => item.enabled).map((item) => item.id)),
        };
        setCapabilities((current) => ({
          ...(() => {
            const selected = countAgentCapabilities(current) > 0 ? current : catalog.defaults[mode];
            return {
              skillIds: selected.skillIds.filter((id) => valid.skillIds.has(id)),
              toolIds: selected.toolIds.filter((id) => valid.toolIds.has(id)),
              mcpIds: selected.mcpIds.filter((id) => valid.mcpIds.has(id)),
              dataSourceIds: selected.dataSourceIds.filter((id) => valid.dataSourceIds.has(id)),
              expertIds: selected.expertIds.filter((id) => valid.expertIds.has(id)),
              expertTeamIds: selected.expertTeamIds.filter((id) => valid.expertTeamIds.has(id)),
            };
          })(),
        }));
      })
      .catch(() => {
        if (active) setSkillsError("Skill 目录读取失败，可先使用通用能力或稍后重试。");
      })
      .finally(() => {
        if (active) setSkillsLoading(false);
      });
    return () => {
      active = false;
    };
  }, [mode]);

  const suggestions = useMemo(() => {
    if (mode !== "research") return [];
    const keyword = query.trim().toLocaleLowerCase();
    const code = normalizeStockCode(query);
    const explicit = suffixMarket(code);
    if (explicit === market && !stockIndex.index.some(s => s.canonicalCode === code)) {
      return [{canonicalCode:code,displayCode:code,nameZh:code,nameEn:code,market,assetType: market === "CRYPTO" ? "crypto" as const : "stock" as const,active:true}];
    }
    return stockIndex.index
      .filter((item) => item.active && item.assetType === (market === "CRYPTO" ? "crypto" : "stock") && marketMatches(item, market))
      .filter((item) => {
        if (!keyword) return true;
        return [item.canonicalCode, item.displayCode, item.nameZh, item.nameEn, item.pinyinFull, item.pinyinAbbr, ...(item.aliases || [])]
          .some((value) => value?.toLocaleLowerCase().includes(keyword));
      })
      .sort((a, b) => (b.popularity || 0) - (a.popularity || 0))
      .slice(0, 8);
  }, [market, mode, query, stockIndex.index]);

  const skillVersionId = mode === "research" ? strategyVersionId : Number(deepResearchCount) > 0 ? researchVersionId : "";
  const fixedSkillIds = workflows.find((item) => String(item.currentPublishedVersionId) === skillVersionId)?.fixedSkillIds || [];
  const customResearch = Boolean(skillVersionId) && customRequested && fixedSkillIds.length === 0;
  const sourceUnavailable = Boolean(sourceSkillId) && !skillsLoading && !skills.some((item) => item.id === sourceSkillId);
  const effectiveCapabilities = {
    ...capabilities,
    skillIds: customResearch || (mode === "screening" && !!sourceSkillId) ? capabilities.skillIds : [],
    toolIds: [mode === "research" ? "run_stock_research" : "run_stock_screening", ...(mode === "screening" && Number(deepResearchCount) ? ["run_stock_research"] : [])],
    mcpIds: [],
    dataSourceIds: [],
  };
  const capabilityCount = countAgentCapabilities({ ...effectiveCapabilities, skillIds: fixedSkillIds.length ? fixedSkillIds : effectiveCapabilities.skillIds });
  const canRun = Boolean(strategyVersionId) && !workflowsLoading && !workflowError
    && (!sourceSession || (!!sourceSkillId && !sourceError && !sourceUnavailable && (mode !== "research" || customResearch)))
    && (mode !== "screening" || deepResearchCount === "0" || Boolean(researchVersionId))
    && (!customResearch || (!skillsLoading && !skillsError && capabilities.skillIds.length > 0 && capabilities.skillIds.length <= 3))
    && (mode === "research" ? Boolean(selectedStock) : Boolean(objective.trim()));
  const selectionReady = mode === "research" ? Boolean(selectedStock) : Boolean(objective.trim());

  const changeMarket = (next: MarketId) => {
    setMarket(next);
    setVersionSelectedByUser(false);
    setSelectedStock(null);
    setQuery("");
  };

  const selectStock = (stock: StockIndexItem) => {
    setSelectedStock(stock);
    setQuery(`${localizedStockName(stock, language)} · ${stock.displayCode}`);
  };

  const scheduleCurrentTask = () => {
    if (!canRun) return;
    persistTaskWorkspace(mode, {
      market,
      query,
      selectedStock,
      objective,
      industry,
      candidateCount,
      capabilities,
      strategyVersionId,
      deepResearchCount,
      deepResearchVersionId: researchVersionId,
      customResearch: customRequested,
      runId: activeRun?.id,
    });
    const marketLabel = MARKETS.find((item) => item.id === market)?.label || market;
    const stockName = selectedStock?.nameZh || selectedStock?.nameEn || selectedStock?.displayCode;
    const state: ScheduledTaskNavigationState = {
      schedulePrefill: {
        sourceLabel: copy.title,
        kind: mode,
        name: mode === "research" ? `每日${stockName || "个股"}分析` : `${marketLabel}每日选股`,
        market,
        stock: selectedStock?.canonicalCode,
        stockName,
        objective,
        industry,
        candidateCount,
        strategyVersionId: strategyVersionId ? Number(strategyVersionId) : undefined,
        deepResearchCount: mode === "screening" ? Number(deepResearchCount) : 0,
        deepResearchVersionId: mode === "screening" && Number(deepResearchCount) ? Number(researchVersionId) : undefined,
        capabilities: effectiveCapabilities,
      },
    };
    navigate(`/schedules?type=${mode}`, { state });
  };

  const runCurrentTask = async () => {
    if (!canRun || busy || modelBlocked) return;
    await startRun(async () => {
      const task = await workspaceApi.createTask({
        kind: mode,
        name: mode === "research"
          ? `${selectedStock ? localizedStockName(selectedStock, language) : ""} · ${tx("个股研究")}`
          : `${tx(MARKETS.find((item) => item.id === market)?.label || market)} · ${tx("策略选股")}`,
        market,
        objective: objective.trim() || tx("分析 {0} 的商业质量、估值与风险", selectedStock?.canonicalCode || ""),
        subject: mode === "research" ? {
          stock: selectedStock?.canonicalCode,
          stockName: selectedStock?.nameZh || selectedStock?.nameEn,
        } : { industry: industry.trim() || null },
        config: {
          reportLanguage: language,
          ...(mode === "screening" ? { candidateCount: Number(candidateCount) } : {}),
          ...(strategyVersionId ? { strategyVersionId: Number(strategyVersionId) } : {}),
          ...(mode === "screening" && Number(deepResearchCount) ? { deepResearchCount: Number(deepResearchCount), deepResearchVersionId: Number(researchVersionId) } : {}),
        },
        capabilities: effectiveCapabilities,
      });
      const run = await workspaceApi.runTask(task.id, pinnedModel, task.version, task.kind);
      setRestoredRunId(run.id);
      if (mountedRef.current) onRunStarted?.(run);
      return run;
    }, "任务启动未确认，请检查 Agent 状态和能力配置，并查看运行记录。");
  };

  const renderResearchStrategy = (label: string, options: ResearchStrategyOption[], versionId: string, setVersion: (id: string) => void) => (
    <ResearchStrategySelector label={label} options={options} versionId={versionId} custom={customResearch}
      onChange={(id, custom) => { setVersionSelectedByUser(true); setVersion(id); setCustomRequested(custom); }}
      skills={skills} selectedSkillIds={capabilities.skillIds}
      onToggleSkill={(id) => setCapabilities((current) => ({ ...current, skillIds: toggleValue(current.skillIds, id) }))}
      loading={workflowsLoading} skillsLoading={skillsLoading} skillsError={tx(skillsError)} />
  );

  const renderCapabilityPanel = (className: string) => (
    <AgentCapabilityPanel
      scopeLabel="任务"
      presentation="inline"
      showSkills={false}
      formalWorkflow
      skills={skills}
      selectedSkillIds={capabilities.skillIds}
      onToggleSkill={(id) => setCapabilities((current) => ({ ...current, skillIds: toggleValue(current.skillIds, id) }))}
      skillLimitReached={capabilities.skillIds.length >= 3}
      selectedToolIds={capabilities.toolIds}
      onToggleTool={(id) => setCapabilities((current) => ({ ...current, toolIds: toggleValue(current.toolIds, id) }))}
      selectedDataSourceIds={capabilities.dataSourceIds}
      onToggleDataSource={(id) => setCapabilities((current) => ({ ...current, dataSourceIds: toggleValue(current.dataSourceIds, id) }))}
      selectedMcpIds={capabilities.mcpIds}
      onToggleMcp={(id) => setCapabilities((current) => ({ ...current, mcpIds: toggleValue(current.mcpIds, id) }))}
      selectedExpertIds={capabilities.expertIds}
      onToggleExpert={(id) => setCapabilities((current) => ({ ...current, expertIds: toggleValue(current.expertIds, id) }))}
      selectedExpertTeamIds={capabilities.expertTeamIds}
      onToggleExpertTeam={(id) => setCapabilities((current) => ({ ...current, expertTeamIds: toggleValue(current.expertTeamIds, id) }))}
      className={className}
    />
  );

  const Container = embedded ? "div" : AppPage;
  return (
    <Container className="space-y-6 pb-6" data-testid={`${mode}-task-workspace`}>
      {!embedded && <PageHeader
        eyebrow={copy.eyebrow}
        title={tx(copy.title)}
        description={tx(copy.description)}
        actions={<Link to="/capabilities/skills" className="btn-secondary inline-flex items-center gap-2"><SlidersHorizontal className="h-4 w-4" />{tx("管理工作区能力")}</Link>}
      />}

      <ol className="flex flex-wrap gap-x-5 gap-y-2 border-b border-border pb-3" aria-label={tx("{0}操作流程", tx(copy.title))}>
        {[
          { label: tx("选择范围"), ready: true },
          { label: mode === "research" ? tx("选择股票") : tx("描述筛选目标"), ready: selectionReady },
          { label: tx("策略与协作"), ready: canRun },
          { label: tx("生成成果"), ready: activeRun?.status === "completed" },
        ].map((step, index) => (
          <li key={step.label} className="flex items-center gap-2 py-1">
            <span className={cn("flex h-6 w-6 shrink-0 items-center justify-center rounded-full border text-xs font-semibold", step.ready ? "border-primary bg-primary text-primary-foreground" : "border-border bg-background text-muted-text")}>
              {step.ready ? <Check className="h-3.5 w-3.5" /> : index + 1}
            </span>
            <span className={step.ready ? "text-sm font-medium text-foreground" : "text-sm text-secondary-text"}>{step.label}</span>
          </li>
        ))}
      </ol>

      <div className="grid items-start gap-5">
        <div className="overflow-hidden rounded-[14px] border border-border bg-card shadow-soft-card">
          <section className="border-b border-border/70 px-5 py-5 sm:px-6" aria-labelledby={`${mode}-market-heading`}>
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:gap-5">
              <label id={`${mode}-market-heading`} className="shrink-0 text-sm font-medium text-foreground" htmlFor={`${mode}-market`}>{tx("选择市场")}</label>
              <select id={`${mode}-market`} value={market} onChange={(event) => changeMarket(event.target.value as MarketId)} className="min-h-11 w-full rounded-lg border border-border bg-background px-3 text-sm text-foreground outline-none focus-visible:border-primary focus-visible:ring-2 focus-visible:ring-primary/30 sm:w-56">
                {MARKETS.map((item) => <option key={item.id} value={item.id}>{tx(item.label)}</option>)}
              </select>
              <p className="text-xs leading-5 text-secondary-text">{tx("市场决定可选股票范围与默认数据路由。")}</p>
            </div>
          </section>

          {mode === "research" ? (
            <section className="border-b border-border/70 px-5 py-5 sm:px-6" aria-labelledby="stock-selection-heading">
              <h2 id="stock-selection-heading" className="text-base font-semibold text-foreground">{tx("选择股票")}</h2>
              <p className="mt-1 text-sm text-secondary-text">{tx("搜索代码、名称或拼音，从当前市场中选择一只股票。")}</p>
              <label className="relative mt-4 block">
                <Search className="pointer-events-none absolute left-3 top-3 h-4 w-4 text-muted-text" />
                <input aria-label={tx("搜索股票")} value={query} onChange={(event) => { setQuery(event.target.value); setSelectedStock(null); }} placeholder={stockIndex.loading ? tx("正在加载股票目录…") : tx("输入股票代码或名称")} className="h-10 w-full rounded-[9px] border border-border bg-background pl-9 pr-3 text-sm text-foreground outline-none focus:border-primary" />
              </label>
              {stockIndex.error ? <p className="mt-2 flex items-center gap-2 text-xs text-warning"><CircleAlert className="h-3.5 w-3.5" />{tx("股票目录使用了降级数据，搜索范围可能有限。")}</p> : null}
              {!selectedStock ? (
                <div className="mt-3 divide-y divide-border/60 overflow-hidden rounded-[10px] border border-border" role="listbox" aria-label={tx("股票搜索结果")}>
                  {stockIndex.loading && !suggestions.length ? <p className="flex items-center gap-2 px-4 py-6 text-sm text-secondary-text"><LoaderCircle className="h-4 w-4 animate-spin" />{tx("正在读取股票目录…")}</p> : suggestions.length ? suggestions.map((stock) => (
                    <button key={stock.canonicalCode} type="button" role="option" aria-selected="false" onClick={() => selectStock(stock)} className="flex w-full items-center justify-between gap-4 bg-background px-4 py-3 text-left transition-colors hover:bg-hover/60">
                      <span className="min-w-0"><span className="block truncate text-sm font-medium text-foreground">{localizedStockName(stock, language)}</span><span className="mt-0.5 block text-xs text-muted-text">{stock.canonicalCode}</span></span>
                      <ArrowRight className="h-4 w-4 shrink-0 text-muted-text" />
                    </button>
                  )) : <p className="px-4 py-6 text-center text-sm text-muted-text">{tx("当前市场没有匹配股票。")}</p>}
                </div>
              ) : (
                <div className="mt-3 flex items-center justify-between gap-4 rounded-[10px] border border-success/25 bg-success/5 px-4 py-3">
                  <span><span className="block text-sm font-medium text-foreground">{localizedStockName(selectedStock, language)}</span><span className="mt-0.5 block text-xs text-muted-text">{selectedStock.canonicalCode}</span></span>
                  <span className="text-xs font-medium text-success">{tx("已选择")}{" "}</span>
                </div>
              )}
              <label className="mt-4 block text-sm font-medium text-foreground">{tx("关注问题（可选）")}<textarea value={objective} onChange={(event) => setObjective(event.target.value)} placeholder={tx("例如：重点分析盈利质量、估值风险和未来两个季度的催化因素")} className="mt-2 min-h-24 w-full resize-y rounded-[9px] border border-border bg-background px-3 py-2.5 text-sm leading-6 text-foreground outline-none focus:border-primary" /></label>
            </section>
          ) : (
            <section className="border-b border-border/70 px-5 py-5 sm:px-6" aria-labelledby="screening-objective-heading">
              <h2 id="screening-objective-heading" className="text-base font-semibold text-foreground">{tx("描述筛选目标")}</h2>
              <p className="mt-1 text-sm text-secondary-text">{tx("候选名单由所选筛选策略决定；关注问题与行业只用于解读，不会改变入选条件。")}</p>
              <label className="mt-4 block text-sm font-medium text-foreground">{tx("分析关注点（不会自动变为筛选规则）")}<textarea value={objective} onChange={(event) => setObjective(event.target.value)} placeholder={tx("例如：重点解释候选公司的盈利增长与估值风险。")} className="mt-2 min-h-24 w-full resize-y rounded-[9px] border border-border bg-background px-3 py-2.5 text-sm leading-6 text-foreground outline-none focus:border-primary" /></label>
              <div className="mt-4 grid gap-4 sm:grid-cols-2">
                <label className="block text-sm font-medium text-foreground">{tx("行业关注点（仅用于解读）")}<input value={industry} onChange={(event) => setIndustry(event.target.value)} placeholder={tx("例如：半导体")} className="mt-2 h-10 w-full rounded-[9px] border border-border bg-background px-3 text-sm text-foreground outline-none focus:border-primary" /></label>
                <label className="block text-sm font-medium text-foreground">{tx("候选数量")}{strategyVersionId ? <p className="mt-2 text-sm font-normal text-secondary-text">{tx("使用正式策略中保存的数量")}</p> : <select value={candidateCount} onChange={(event) => setCandidateCount(event.target.value)} className="mt-2 h-10 w-full rounded-[9px] border border-border bg-background px-3 text-sm text-foreground outline-none focus:border-primary"><option value="10">{tx("10 只")}</option><option value="20">{tx("20 只")}</option><option value="50">{tx("50 只")}</option></select>}</label>
              </div>
            </section>
          )}

          <section className="px-5 py-5 sm:px-6" aria-labelledby={`${mode}-run-heading`}>
            <div className="mb-6 space-y-5">
              {mode === "research" ? renderResearchStrategy(tx("研究策略"), compatibleWorkflows, strategyVersionId, setStrategyVersionId) : <>
                <ChoiceList label={tx("筛选策略")} selectedIds={strategyVersionId ? [strategyVersionId] : []} onSelect={setStrategyVersionId}
                  items={compatibleWorkflows.map((item) => ({ id: String(item.currentPublishedVersionId), name: item.name, description: item.description, badge: `v${item.currentPublishedVersionNumber}` }))}
                  loading={workflowsLoading} disabled={!compatibleWorkflows.length} placeholder={tx("当前市场暂无可用筛选策略")} />
                <p className="text-sm leading-6 text-secondary-text">{tx(compatibleWorkflows.find((item) => String(item.currentPublishedVersionId) === strategyVersionId)?.description || "")} {" "}{tx("筛选策略决定股票池、过滤条件、排序和候选数量；Skill 不会替代这些规则。")}</p>
                <label className="block text-sm font-medium">{tx("候选深研数量")}<select value={deepResearchCount} onChange={(event) => setDeepResearchCount(event.target.value)} className="mt-2 block h-10 w-full rounded-lg border border-border bg-background px-3">{[0, 1, 2, 3].map((count) => <option key={count} value={count}>{count ? tx("按原始排名深研前 {0} 只", String(count)) : tx("仅筛选与解读")}</option>)}</select></label>
                {Number(deepResearchCount) > 0 && renderResearchStrategy(tx("候选深研策略"), researchWorkflows, researchVersionId, setDeepResearchVersionId)}
                <p className="text-sm leading-6 text-secondary-text">{tx("候选深研负责逐股生成研究报告，与前面的筛选规则分工不同。额外调用数据和模型，最多 3 只；不改写原排名。")}</p>
              </>}
              {customResearch && !capabilities.skillIds.length && <p role="status" className="text-sm text-warning">{tx("请至少选择一个 Skill，或切回预设研究策略。")}</p>}
              {sourceSession && <p role="status" className="text-sm leading-6 text-secondary-text">{tx("已载入投研助理保存的方法。请选择可用研究方法；选股 Skill 仅用于解读，不会改变所选筛选规则。")}</p>}
              {sourceError && <p role="alert" className="text-sm text-warning">{tx(sourceError)}</p>}
              {sourceUnavailable && <p role="alert" className="text-sm text-warning">{tx("策略 Skill 已不可用，请返回投研助理重新保存。")}</p>}
              <details className="text-sm leading-6 text-secondary-text"><summary className="cursor-pointer py-2 font-medium">{tx("方法与数据说明")}</summary><p className="mt-2 max-w-2xl">{tx("所选方法负责取数、计算与报告生成，模型解读本次证据，专家协作可选。新建研究无需手动发布策略；运行详情保留本次配置与数据来源。")}</p></details>
              {workflowError && <p role="alert" className="text-sm text-warning">{tx(workflowError)}</p>}
              {!workflowsLoading && !strategyVersionId && !workflowError && <p role="alert" className="text-sm text-warning">{tx("当前市场暂无可用方法。请切换市场，或前往投研助理讨论。")}</p>}
            </div>
            {mode === "research" && runModels.length > 0 && <div className="space-y-2 border-t border-border py-3">
              <label className="flex flex-wrap items-center justify-between gap-2 text-sm">
                {tx("本次手动研究的 Codex 模型")}
                <select disabled={busy} className="max-w-full rounded-lg border border-border bg-background px-3 py-2"
                  value={pinnedModel} onChange={event => setChosenModel(event.target.value)}>
                  {runModels.map(item => <option key={item.model} value={item.model}>{item.model}</option>)}
                </select>
              </label>
              <p className="text-xs leading-5 text-secondary-text">{tx("正式报告与后续解读分别调用 Codex，使用订阅额度，不切换至 API。定时任务不继承本次选择。")}</p>
            </div>}
            {mode === "research" && checkingModel && <p role="status" className="text-sm text-secondary-text">{tx("正在确认研究模型…")}</p>}
            {mode === "research" && codexProblem && <p role="alert" className="text-sm text-warning">{tx(codexProblem)}</p>}
            <details className="border-t border-border pt-2">
              <summary className="cursor-pointer py-2 text-sm font-medium text-foreground"><span className="inline-flex items-center gap-2"><Network className="h-4 w-4 text-secondary-text" /><span id={`${mode}-run-heading`}>{tx("专家协作与数据工具")}</span><span className="font-normal text-secondary-text">{tx("已选择")}{" "}{capabilityCount} {tx("项能力")}</span></span></summary>
              <p className="mt-2 max-w-2xl text-sm text-secondary-text">{tx("可选专家进行独立评审；不修改所选研究方法与筛选规则。")}</p>
              {renderCapabilityPanel("mt-4 w-full")}
            </details>
            {skillsError ? <p role="alert" className="mt-2 text-xs text-warning">{tx(skillsError)}</p> : null}

            <div className="mt-5 flex flex-col gap-3 border-t border-border/70 pt-5 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex items-start gap-2 text-xs leading-5 text-secondary-text"><Database className="mt-0.5 h-3.5 w-3.5 shrink-0" /><span>{tx("运行后保存报告与数据来源，切换页面不会中断。")}</span></div>
              <div className="flex flex-wrap justify-end gap-2">
                <button type="button" disabled={!canRun} onClick={scheduleCurrentTask} className="btn-secondary inline-flex shrink-0 items-center justify-center gap-2 disabled:cursor-not-allowed disabled:opacity-45"><CalendarClock className="h-4 w-4" />{mode === "research" ? tx("定时分析") : tx("定时更新")}</button>
                <button type="button" disabled={!canRun || busy || modelBlocked} onClick={() => void runCurrentTask()} className="btn-primary inline-flex shrink-0 items-center justify-center gap-2 disabled:cursor-not-allowed disabled:opacity-45"><Play className="h-4 w-4" />{restoring ? tx("恢复运行状态…") : submitting ? tx("正在提交…") : busy ? tx("运行中…") : tx(copy.action)}</button>
              </div>
            </div>
          </section>

          {showRunPreview && !embedded ? (
            <section aria-live="polite" className="border-t border-warning/25 bg-warning/5 px-5 py-4 sm:px-6">
              <p className="text-sm font-semibold text-foreground">{submitting ? tx("正在创建任务") : activeRun ? tx("任务 {0}", String(workspaceRunLabel(activeRun))) : restoring ? tx("正在恢复运行状态") : tx("任务启动未确认")}</p>
              <p className="mt-1 text-sm leading-6 text-secondary-text">
                {activeRun ? activeRun.taskSnapshot.name : mode === "research"
                  ? tx("{0} · {1} · {2} 项能力", tx(MARKETS.find((item) => item.id === market)?.label || market), String(selectedStock?.nameZh || selectedStock?.canonicalCode), String(capabilityCount || tx("通用")))
                  : strategyVersionId ? tx("{0} · 按所选策略筛选 · {1} 项能力", compatibleWorkflows.find((item) => String(item.currentPublishedVersionId) === strategyVersionId)?.name || tx("策略选股"), String(capabilityCount))
                    : tx("{0} · {1} · Top {2} · {3} 项能力", tx(MARKETS.find((item) => item.id === market)?.label || market), String(industry.trim() || tx("全行业")), String(candidateCount), String(capabilityCount || tx("通用")))}
                。{activeRun ? tx("任务在后台执行，切换页面不会中断。") : tx("正在与后台确认任务状态。")}
              </p>
              {activeRun ? <Link className="mt-2 inline-block text-xs text-primary" to={`/runs/${activeRun.id}`}>{tx("查看本次运行详情")}</Link> : null}
              <details className="mt-4 border-t border-border pt-2"><summary className="cursor-pointer py-2 text-xs font-medium text-secondary-text">{tx("运行详情与数据来源")}</summary><div className="mt-2 grid gap-px overflow-hidden rounded-[10px] border border-border bg-border sm:grid-cols-3">
                <div className="bg-card px-4 py-3"><span className="text-[11px] text-muted-text">{tx("任务定义")}</span><p className="mt-1 text-xs font-medium text-foreground">{activeRun ? `Task · ${activeRun.taskId.slice(0, 8)}` : tx("正在保存")}</p></div>
                <div className="bg-card px-4 py-3"><span className="text-[11px] text-muted-text">{tx("数据上下文")}</span><p className="mt-1 text-xs font-medium text-foreground">{activeRun?.dataSnapshotId ? `Snapshot · ${activeRun.dataSnapshotId.slice(0, 8)}` : tx("正在创建")}</p></div>
                <div className="bg-card px-4 py-3"><span className="text-[11px] text-muted-text">{tx("预期成果")}</span><p className="mt-1 text-xs font-medium text-foreground">{mode === "research" ? "ResearchReport" : "ScreenSpec · CandidateList"}</p></div>
              </div></details>
              {runError || activeRun?.errorMessage ? <p role="alert" className="mt-3 text-xs text-danger">{tx(runError || activeRun?.errorMessage || "")}</p> : null}
              {activeRun && <ResearchExecutionReceipt run={activeRun} />}
              {activeRun?.artifacts?.length ? <div className="mt-4 space-y-3">{visibleWorkspaceArtifacts(activeRun.artifacts).map((artifact) => <WorkflowArtifact key={artifact.id} artifact={artifact} />)}</div> : null}
              <Link to="/runs" className="mt-4 inline-flex items-center gap-1.5 text-sm font-medium text-primary hover:underline">{tx("查看任务与运行")}{" "}<ArrowRight className="h-3.5 w-3.5" /></Link>
            </section>
          ) : null}
        </div>

      </div>

      {!embedded && <DefaultTaskLauncher kind={mode} market={market} stock={mode === "research" ? selectedStock?.canonicalCode : undefined} presentation="disclosure" onRunStarted={onRunStarted} />}

      {embedded && runError ? <p role="alert" className="text-sm text-danger">{tx(runError)}</p> : null}
    </Container>
  );
}
