import OwnerOverview from '../components/portfolio/OwnerOverview';
import { uiLocale } from '../utils/uiLanguage';
import { useUiLiteral } from '../hooks/useUiLiteral';
import { UiLiteral } from '../components/i18n/UiLiteral';
import { withUiLanguages } from '../i18n/localize';
import React, { useState, useRef, useEffect, useCallback } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import Markdown from 'react-markdown';
import { chartMarkdownComponents } from '../utils/chartMarkdownComponents';
import remarkGfm from 'remark-gfm';
import { ChevronDown, History, Network, Plus } from 'lucide-react';
import { cn } from '../utils/cn';
import { agentApi } from '../api/agent';
import { workspaceApi } from '../api/workspace';
import { systemConfigApi } from '../api/systemConfig';
import apiClient from '../api';
import { useAuth } from '../contexts/AuthContext';
import { ApiErrorAlert, Badge, Button, ConfirmDialog, Drawer, EmptyState, InlineAlert, ScrollArea, Tooltip } from '../components/common';
import { createParsedApiError, getParsedApiError } from '../api/error';
import type { AgentModel, AgentStatusResponse, SkillInfo } from '../api/agent';
import { DashboardStateBlock } from '../components/dashboard';
import {
  useAgentChatStore,
  type Message,
  type ProgressStep,
} from '../stores/agentChatStore';
import { downloadSession, formatSessionAsMarkdown } from '../utils/chatExport';
import type { ChatFollowUpContext } from '../utils/chatFollowUp';
import {
  buildFollowUpPrompt,
  buildWorkspaceFollowUpContext,
  parseFollowUpRecordId,
  resolveChatFollowUpContext,
  sanitizeFollowUpStockCode,
  sanitizeFollowUpStockName,
} from '../utils/chatFollowUp';
import { isNearBottom } from '../utils/chatScroll';
import { getReportText } from '../utils/reportLanguage';
import { extractStockCodesFromMessage } from '../utils/chatStockCode';
import { findMatchingStockCode, includesStockCode, normalizeStockCode } from '../utils/stockCode';
import { useStockIndex } from '../hooks/useStockIndex';
import type { StockIndexItem } from '../types/stockIndex';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import { ChatReview } from '../components/agent/ChatReview';
import { ReviewOutcomes, SubscriptionReview } from '../components/agent/SubscriptionReview';
import { StrategyMessageBlock } from '../components/agent/StrategyMessageBlock';
import StrategyAuthoringPanel from '../components/agent/StrategyAuthoringPanel';
import type { StrategyDraftState } from '../api/strategyDrafts';
import AgentCapabilityPanel from '../components/agent/AgentCapabilityPanel';
import { AgentWorkspacePanel } from '../components/agent/AgentWorkspacePanel';
import ChoiceList from '../components/common/ChoiceList';
import { collaborationChoices, useInlineExpertChat } from '../hooks/useInlineExpertChat';
import { buildPersonalizedQuickQuestions } from '../utils/personalizedQuickQuestions';

// Quick question examples shown on empty state
type ActiveStockContext = Pick<ChatFollowUpContext, 'stock_code' | 'stock_name'>;

export type AgentWorkspaceMode = 'general' | 'trading';

const WORKSPACE_COPY: Record<AgentWorkspaceMode, Record<'zh' | 'en' | 'ko' | 'ja' | 'zh-TW', {
  title: string;
  subtitle: string;
  taskTypeLabel: string;
  emptyTitle: string;
  emptyDescription: string;
  placeholder: string;
}>> = {
  general: withUiLanguages({
    zh: { title: '投研助理', subtitle: '研究公司、比较观点，或完善你的策略想法', taskTypeLabel: '自然语言任务', emptyTitle: '从一个研究问题开始', emptyDescription: '输入公司名称、股票代码或研究目标，也可以选择下方示例。研究方法和补充工具可在会话能力中调整。', placeholder: '输入目标，例如：分析 600519' },
    en: { title: 'Research assistant', subtitle: 'Research companies, compare perspectives, or develop a strategy idea', taskTypeLabel: 'Natural-language task', emptyTitle: 'Start with a research question', emptyDescription: 'Enter a company, symbol, or research goal, or choose an example below. Adjust research methods and supporting tools in session capabilities.', placeholder: 'Describe a goal, for example: analyze 600519' },
  }),
  trading: withUiLanguages({
    zh: { title: '投研助理 · 交易推演', subtitle: '围绕持仓、信号和风险约束形成可复核的交易提案', taskTypeLabel: '交易决策', emptyTitle: '描述你的交易目标与约束', emptyDescription: '输入账户范围、标的、持仓目标和风险边界。Agent 可以调用当前会话能力生成交易提案，但不会绕过风险检查或审批。', placeholder: '输入交易目标，例如：基于当前持仓生成 600519 的调仓提案' },
    en: { title: 'Research assistant · Trade simulation', subtitle: 'Form reviewable proposals from positions, signals, and risk limits', taskTypeLabel: 'Trading decision', emptyTitle: 'Describe your trading objective and constraints', emptyDescription: 'Provide the account scope, symbol, position objective, and risk limits. The Agent can draft a proposal but cannot bypass risk checks or approval.', placeholder: 'Describe a trading goal, for example: rebalance 600519' },
  }),
};

const WORKSPACE_STARTERS: Record<Exclude<AgentWorkspaceMode, 'general'>, string[]> = {
  trading: [
    '基于当前持仓生成一份调仓提案',
    '检查 600519 的交易信号与风险约束',
    '为候选股票生成仅供审批的目标仓位建议',
  ],
};

const WORKSPACE_ARTIFACTS: Record<AgentWorkspaceMode, string[]> = {
  general: ['ResearchReport', 'CandidateList', 'StrategySpec'],
  trading: ['TradeProposal', 'RiskAssessment'],
};

type PreviewCapabilitySelection = {
  toolIds: string[];
  dataSourceIds: string[];
  mcpIds: string[];
  expertIds: number[];
  expertTeamIds: number[];
};

const EMPTY_CAPABILITY_PREVIEW: PreviewCapabilitySelection = {
  toolIds: [],
  dataSourceIds: [],
  mcpIds: [],
  expertIds: [],
  expertTeamIds: [],
};

const toggleArrayValue = <T,>(items: T[], value: T): T[] => (
  items.includes(value) ? items.filter((item) => item !== value) : [...items, value]
);

const QUICK_QUESTIONS: Array<{
  label: string;
  skill: string;
  labelEn: string;
  stockContext?: ActiveStockContext;
}> = [
  { label: '用缠论分析茅台', labelEn: 'Analyze Kweichow Moutai with Chan theory', skill: 'chan_theory', stockContext: { stock_code: '600519', stock_name: '贵州茅台' } },
  { label: '波浪理论看宁德时代', labelEn: 'Map CATL with Elliott-wave theory', skill: 'wave_theory', stockContext: { stock_code: '300750', stock_name: '宁德时代' } },
  { label: '分析比亚迪趋势', labelEn: 'Review BYD’s trend', skill: 'bull_trend', stockContext: { stock_code: '002594', stock_name: '比亚迪' } },
  { label: '用箱体震荡分析 A 股中芯国际 688981', labelEn: 'Identify SMIC’s range and breakout levels', skill: 'box_oscillation', stockContext: { stock_code: '688981', stock_name: '中芯国际' } },
  { label: '分析腾讯 hk00700', labelEn: 'Review Tencent’s trend', skill: 'bull_trend', stockContext: { stock_code: 'HK00700', stock_name: '腾讯控股' } },
  { label: '用情绪周期分析东方财富', labelEn: 'Assess Eastmoney’s sentiment cycle', skill: 'emotion_cycle', stockContext: { stock_code: '300059', stock_name: '东方财富' } },
];

const MAX_SELECTED_SKILLS = 3;
const CONTEXT_COMPRESSION_CONFIG_KEY = 'AGENT_CONTEXT_COMPRESSION_ENABLED';
const STRONG_COMPARE_STOCK_MESSAGE_RE = /比较|对比|\bvs\b|和[^，。,.!?！？]{0,40}比/i;
const WEAK_COMPARE_STOCK_MESSAGE_RE = /差异(?!化)|区别|不同|相比|对照|比一比/;
const CHOICE_COMPARE_STOCK_MESSAGE_RE = /哪个|哪只|哪一个|谁更|更值得|更适合|怎么选|选哪|二选一/;
const LINKED_COMPARE_STOCK_MESSAGE_RE = /(?:和|与|跟|同)[^，。,.!?！？]{0,40}(?:差异(?!化)|区别|不同|相比|对照|比一比)/;
const SWITCH_STOCK_MESSAGE_RE = /换成|改看|分析|看看|研究|诊断/;

type ActiveStockResolution = {
  context: ActiveStockContext;
  useForCurrentSend: boolean;
};

function mentionsStockName(message: string, term: string): boolean {
  // Latin aliases must be whole words. For example, NVE occurs in both
  // "investments" and "fx_unverified". Chinese names can adjoin other text.
  const name = term.toLocaleLowerCase();
  let index = message.indexOf(name);
  if (index < 0 || /[\u3400-\u9fff]/.test(name)) return index >= 0;
  while (index >= 0) {
    if (!/\w/.test(message.charAt(index - 1)) && !/\w/.test(message.charAt(index + name.length))) {
      return true;
    }
    index = message.indexOf(name, index + 1);
  }
  return false;
}

const resolveUniqueStockNameContext = (
  message: string,
  index: StockIndexItem[],
): ActiveStockContext | null => {
  const normalizedMessage = message.trim().toLocaleLowerCase();
  if (!normalizedMessage) return null;

  const matches = new Map<string, ActiveStockContext>();
  for (const item of index) {
    if (!item.active) continue;
    const terms = [item.nameZh, item.nameEn, ...(item.aliases || [])]
      .map((term) => term?.trim())
      .filter((term): term is string => Boolean(term))
      .filter((term) => /[\u3400-\u9fff]/.test(term) ? term.length >= 2 : term.length >= 3);
    if (!terms.some((term) => mentionsStockName(normalizedMessage, term))) {
      continue;
    }
    const stockCode = normalizeStockCode(item.canonicalCode);
    matches.set(stockCode, { stock_code: stockCode, stock_name: item.nameZh || null });
  }

  return matches.size === 1 ? [...matches.values()][0] : null;
};

const getMessageSkillNames = (msg: Message): string[] => {
  if (msg.skillNames?.length) return msg.skillNames;
  if (msg.skillName) return [msg.skillName];
  if (msg.skills?.length) return msg.skills;
  if (msg.skill) return [msg.skill];
  return [];
};

const getMessageSkillLabel = (msg: Message): string => getMessageSkillNames(msg).join('、');

const formatRunElapsed = (seconds: number): string => {
  if (seconds < 60) return `${seconds} 秒`;
  const minutes = Math.floor(seconds / 60);
  const remainingSeconds = seconds % 60;
  return remainingSeconds > 0 ? `${minutes} 分 ${remainingSeconds} 秒` : `${minutes} 分钟`;
};

const isStageDoneSuccessful = (status?: string): boolean => {
  if (!status) return true;
  const normalized = status.trim().toLowerCase();
  return ['completed', 'success', 'succeeded', 'done'].includes(normalized);
};

const getStageDoneLabel = (step: ProgressStep): string => {
  const stage = step.stage || 'stage';
  if (step.message) return step.message;
  if (isStageDoneSuccessful(step.status)) return `${stage} completed`;
  return `${stage} ${step.status || 'finished'}`;
};

const getPipelineBudgetSkippedLabel = (step: ProgressStep): string => {
  if (step.message) return step.message;
  return `${step.stage || 'pipeline'} skipped: insufficient budget`;
};

const isCompareStockMessage = (
  message: string,
  stockCodes: string[],
  currentStockCode?: string | null,
): boolean => {
  if (STRONG_COMPARE_STOCK_MESSAGE_RE.test(message)) {
    return true;
  }
  const current = currentStockCode ? normalizeStockCode(currentStockCode) : null;
  const newStockCodes = current
    ? stockCodes.filter((code) => code !== current)
    : stockCodes;
  if (newStockCodes.length >= 2) {
    return true;
  }
  if (CHOICE_COMPARE_STOCK_MESSAGE_RE.test(message) && stockCodes.length >= 2) {
    return true;
  }
  if (!WEAK_COMPARE_STOCK_MESSAGE_RE.test(message)) {
    return false;
  }
  if (stockCodes.length >= 2) {
    return true;
  }
  if (!currentStockCode) {
    return false;
  }
  const hasNewStock = stockCodes.some((code) => code !== current);
  return hasNewStock && LINKED_COMPARE_STOCK_MESSAGE_RE.test(message);
};

const resolveActiveStockContextFromMessage = (
  message: string,
  currentContext: ActiveStockContext | null,
): ActiveStockResolution | null => {
  const stockCodes = extractStockCodesFromMessage(message);
  const stockCode = stockCodes[0] ?? null;
  if (!stockCode) {
    return null;
  }

  const isCompare = isCompareStockMessage(message, stockCodes, currentContext?.stock_code);
  const isSwitch = SWITCH_STOCK_MESSAGE_RE.test(message);
  const currentStockCode = currentContext?.stock_code
    ? normalizeStockCode(currentContext.stock_code)
    : null;
  const newStockCodes = currentStockCode
    ? stockCodes.filter((code) => code !== currentStockCode)
    : stockCodes;
  // Explicit switches can mention the old stock; use the single new code when present.
  const targetStockCode = isSwitch && newStockCodes.length === 1
    ? newStockCodes[0]
    : stockCode;
  const isDifferentStock = currentStockCode !== targetStockCode;

  // Compare messages and implicit follow-ups must not rewrite the active stock context.
  if (isCompare || (currentContext && !isSwitch)) {
    return null;
  }

  return {
    context: {
      stock_code: targetStockCode,
      stock_name: currentContext && !isDifferentStock
        ? currentContext.stock_name
        : null,
    },
    // Only explicit switches should affect the context sent with the current request.
    useForCurrentSend: isSwitch && isDifferentStock,
  };
};

const restoreActiveStockContextFromMessages = (messages: Message[]): ActiveStockContext | null => {
  let restoredContext: ActiveStockContext | null = null;
  for (const message of messages) {
    if (message.role !== 'user') {
      continue;
    }
    const resolution = resolveActiveStockContextFromMessage(message.content, restoredContext);
    if (resolution) {
      restoredContext = resolution.context;
    }
  }
  return restoredContext;
};

const ChatPage: React.FC<{ workspace?: AgentWorkspaceMode; defaultDiscussion?: boolean }> = ({ workspace = 'general', defaultDiscussion = false }) => {
  const uiLiteral = useUiLiteral();
  const { role } = useAuth();
  const { t, localize, language } = useUiLanguage();
  const workspaceCopy = WORKSPACE_COPY[workspace][language];
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const discussionMode = searchParams.get('mode') === 'discussion';
  const [input, setInput] = useState('');
  const [strategyState, setStrategyState] = useState<StrategyDraftState | null>(null);
  const [skills, setSkills] = useState<SkillInfo[]>([]);
  const [defaultSkillIds, setDefaultSkillIds] = useState<string[]>([]);
  const [showSkillDesc, setShowSkillDesc] = useState<string | null>(null);
  const [mobileSkillPickerOpen, setMobileSkillPickerOpen] = useState(false);
  const [capabilityPanelOpen, setCapabilityPanelOpen] = useState(false);
  const [capabilityPreviewBySession, setCapabilityPreviewBySession] = useState<Record<string, PreviewCapabilitySelection>>({});
  const [expandedThinking, setExpandedThinking] = useState<Set<string>>(new Set());
  const [deleteConfirmId, setDeleteConfirmId] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [sending, setSending] = useState(false);
  const [isFollowUpContextLoading, setIsFollowUpContextLoading] = useState(false);
  const [sendToast, setSendToast] = useState<{
    type: 'success' | 'error';
    message: string;
  } | null>(null);
  const [contextCompressionEnabled, setContextCompressionEnabled] = useState(false);
  const [contextCompressionLoaded, setContextCompressionLoaded] = useState(false);
  const [contextCompressionSaving, setContextCompressionSaving] = useState(false);
  const [contextCompressionConfigVersion, setContextCompressionConfigVersion] = useState('');
  const [contextCompressionMaskToken, setContextCompressionMaskToken] = useState('******');
  const [contextCompressionError, setContextCompressionError] = useState<string | null>(null);
  const [copiedMessages, setCopiedMessages] = useState<Set<string>>(new Set());
  const [showJumpToBottom, setShowJumpToBottom] = useState(false);
  const [watchlistCodes, setWatchlistCodes] = useState<string[]>([]);
  const [isWatchlistActioning, setIsWatchlistActioning] = useState(false);
  const [watchlistMessage, setWatchlistMessage] = useState<string | null>(null);
  const [activeStockCode, setActiveStockCode] = useState<string | null>(null);
  const [activeStockContext, setActiveStockContext] = useState<ActiveStockContext | null>(null);
  const [agentStatus, setAgentStatus] = useState<AgentStatusResponse | null>(null);
  const [agentStatusError, setAgentStatusError] = useState<string | null>(null);
  const [agentStatusChecking, setAgentStatusChecking] = useState(true);
  const [codexModels, setCodexModels] = useState<AgentModel[]>([]);
  const [codexModel, setCodexModel] = useState('');
  const [reviewChoice, setReviewChoice] = useState<{ session: string; model: string; value: string }>();
  const [modelListFailed, setModelListFailed] = useState(false);
  const [modelRechecked, setModelRechecked] = useState(false);
  const [runElapsedSeconds, setRunElapsedSeconds] = useState(0);
  const runtimeOwnsStockContext = agentStatus?.backend === 'codex_app_server' || agentStatus?.backend === 'external_runtime';
  const { index: stockIndex } = useStockIndex(
    runtimeOwnsStockContext || workspace === 'general',
  );
  const watchlistMessageTimerRef = useRef<number | null>(null);
  const copyResetTimerRef = useRef<Partial<Record<string, number>>>({});
  const messagesViewportRef = useRef<HTMLDivElement>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const isMountedRef = useRef(true);
  const sendToastTimerRef = useRef<number | null>(null);
  const followUpHydrationTokenRef = useRef(0);
  const followUpContextRef = useRef<ChatFollowUpContext | null>(null);
  const shouldStickToBottomRef = useRef(true);
  const pendingScrollBehaviorRef = useRef<ScrollBehavior>('auto');
  const agentStatusRequestIdRef = useRef(0);

  // Get localized text (default to Chinese)
  const text = getReportText(language);

  // Cleanup timers on unmount
  useEffect(() => {
    const timers = copyResetTimerRef.current;
    return () => {
      if (sendToastTimerRef.current !== null) {
        window.clearTimeout(sendToastTimerRef.current);
      }
      Object.values(timers).forEach((timerId) => {
        if (timerId !== undefined) {
          window.clearTimeout(timerId);
        }
      });
    };
  }, []);

  // Set page title
  useEffect(() => {
    document.title = `${workspaceCopy.title} - AI Stock`;
  }, [workspaceCopy.title]);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
    };
  }, []);

  const loadWatchlist = useCallback(async () => {
    try {
      const codes = await systemConfigApi.getWatchlist();
      if (isMountedRef.current) {
        setWatchlistCodes(codes);
      }
    } catch {
      // ignore error silently
    }
  }, []);

  useEffect(() => {
    void loadWatchlist();
  }, [loadWatchlist]);

  const stockInWatchlist = useCallback(
    (stockCode: string) => includesStockCode(watchlistCodes, stockCode),
    [watchlistCodes],
  );

  const handleToggleWatchlist = useCallback(
    async (stockCode: string) => {
      if (!stockCode || isWatchlistActioning) return;
      setIsWatchlistActioning(true);
      setWatchlistMessage(null);
      try {
        const existingStockCode = findMatchingStockCode(watchlistCodes, stockCode);
        if (existingStockCode) {
          const codes = await systemConfigApi.removeFromWatchlist(existingStockCode);
          if (isMountedRef.current) {
            setWatchlistCodes(codes);
            setWatchlistMessage(`已从自选中移除 ${stockCode}`);
          }
        } else {
          const codes = await systemConfigApi.addToWatchlist(stockCode);
          if (isMountedRef.current) {
            setWatchlistCodes(codes);
            setWatchlistMessage(`已加入自选 ${stockCode}`);
          }
        }
      } catch {
        if (isMountedRef.current) {
          setWatchlistMessage('操作失败，请重试');
        }
      } finally {
        if (isMountedRef.current) {
          setIsWatchlistActioning(false);
          if (watchlistMessageTimerRef.current !== null) {
            window.clearTimeout(watchlistMessageTimerRef.current);
          }
          watchlistMessageTimerRef.current = window.setTimeout(() => {
            if (isMountedRef.current) {
              setWatchlistMessage(null);
            }
          }, 3000);
        }
      }
    },
    [isWatchlistActioning, watchlistCodes],
  );

  const {
    messages,
    selectedSkillIds: sessionSelectedSkillIds,
    loading,
    progressSteps,
    sessionId,
    sessions,
    sessionsLoading,
    chatError,
    stopping,
    terminalStatus,
    stopError,
    setSelectedSkillIds,
    loadSessions,
    loadInitialSession,
    switchSession,
    stopStream,
    startStream,
    clearCompletionBadge,
  } = useAgentChatStore();
  const authoringActive = strategyState?.sessionId === sessionId;
  const expertChat = useInlineExpertChat(sessionId);
  const selectedSkillIds = sessionSelectedSkillIds ?? defaultSkillIds;
  const capabilitySessionKey = sessionId || 'new-session';
  const capabilityPreview = capabilityPreviewBySession[capabilitySessionKey] ?? EMPTY_CAPABILITY_PREVIEW;

  const updateDataSourcePreview = useCallback((sourceId: string) => {
    setCapabilityPreviewBySession((current) => {
      const existing = current[capabilitySessionKey] ?? EMPTY_CAPABILITY_PREVIEW;
      return {
        ...current,
        [capabilitySessionKey]: {
          ...existing,
          dataSourceIds: toggleArrayValue(existing.dataSourceIds, sourceId),
        },
      };
    });
  }, [capabilitySessionKey]);

  const updateToolPreview = useCallback((toolId: string) => {
    setCapabilityPreviewBySession((current) => {
      const existing = current[capabilitySessionKey] ?? EMPTY_CAPABILITY_PREVIEW;
      return {
        ...current,
        [capabilitySessionKey]: {
          ...existing,
          toolIds: toggleArrayValue(existing.toolIds, toolId),
        },
      };
    });
  }, [capabilitySessionKey]);

  const updateMcpPreview = useCallback((mcpId: string) => {
    setCapabilityPreviewBySession((current) => {
      const existing = current[capabilitySessionKey] ?? EMPTY_CAPABILITY_PREVIEW;
      return {
        ...current,
        [capabilitySessionKey]: {
          ...existing,
          mcpIds: toggleArrayValue(existing.mcpIds, mcpId),
        },
      };
    });
  }, [capabilitySessionKey]);

  const updateExpertPreview = useCallback((expertId: number) => {
    setCapabilityPreviewBySession((current) => {
      const existing = current[capabilitySessionKey] ?? EMPTY_CAPABILITY_PREVIEW;
      return {
        ...current,
        [capabilitySessionKey]: {
          ...existing,
          expertIds: toggleArrayValue(existing.expertIds, expertId),
        },
      };
    });
  }, [capabilitySessionKey]);

  const updateExpertTeamPreview = useCallback((teamId: number) => {
    setCapabilityPreviewBySession((current) => {
      const existing = current[capabilitySessionKey] ?? EMPTY_CAPABILITY_PREVIEW;
      return {
        ...current,
        [capabilitySessionKey]: {
          ...existing,
          expertTeamIds: toggleArrayValue(existing.expertTeamIds, teamId),
        },
      };
    });
  }, [capabilitySessionKey]);

  const closeCapabilityPanel = useCallback(() => {
    setCapabilityPanelOpen(false);
    window.requestAnimationFrame(() => document.getElementById('chat-capability-trigger')?.focus());
  }, []);

  useEffect(() => {
    if (!capabilityPanelOpen) return;
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') closeCapabilityPanel();
    };
    window.addEventListener('keydown', handleEscape);
    return () => window.removeEventListener('keydown', handleEscape);
  }, [capabilityPanelOpen, closeCapabilityPanel]);

  useEffect(() => {
    if (activeStockContext || messages.length === 0) {
      return;
    }
    const restoredContext = restoreActiveStockContextFromMessages(messages);
    if (!restoredContext) {
      return;
    }
    setActiveStockContext(restoredContext);
    setActiveStockCode(restoredContext.stock_code);
  }, [activeStockContext, messages, sessionId]);

  const syncScrollState = useCallback(() => {
    const viewport = messagesViewportRef.current;
    if (!viewport) return;
    const nearBottom = isNearBottom({
      scrollTop: viewport.scrollTop,
      clientHeight: viewport.clientHeight,
      scrollHeight: viewport.scrollHeight,
    });
    shouldStickToBottomRef.current = nearBottom;
    setShowJumpToBottom((prev) => (nearBottom ? false : prev));
  }, []);

  const scrollToBottom = useCallback((behavior: ScrollBehavior = 'auto') => {
    messagesEndRef.current?.scrollIntoView({ behavior });
  }, []);

  const requestScrollToBottom = useCallback((behavior: ScrollBehavior = 'auto') => {
    shouldStickToBottomRef.current = true;
    pendingScrollBehaviorRef.current = behavior;
    setShowJumpToBottom(false);
  }, []);

  const handleMessagesScroll = useCallback(() => {
    syncScrollState();
  }, [syncScrollState]);

  useEffect(() => {
    syncScrollState();
  }, [syncScrollState, sessionId]);

  useEffect(() => {
    if (!messages.length && !progressSteps.length && !loading) return;
    const behavior = pendingScrollBehaviorRef.current;
    const shouldAutoScroll = shouldStickToBottomRef.current;
    if (!shouldAutoScroll) {
      if (messages.length > 0 || progressSteps.length > 0 || loading) {
        setShowJumpToBottom(true);
      }
      return;
    }

    const frame = window.requestAnimationFrame(() => {
      scrollToBottom(behavior);
      pendingScrollBehaviorRef.current = loading ? 'auto' : 'smooth';
    });

    return () => window.cancelAnimationFrame(frame);
  }, [messages, progressSteps, loading, sessionId, scrollToBottom]);

  useEffect(() => {
    if (!loading) {
      pendingScrollBehaviorRef.current = 'smooth';
      setRunElapsedSeconds(0);
      return;
    }

    const startedAt = Date.now();
    setRunElapsedSeconds(0);
    const intervalId = window.setInterval(() => {
      setRunElapsedSeconds(Math.floor((Date.now() - startedAt) / 1000));
    }, 1000);
    return () => window.clearInterval(intervalId);
  }, [loading]);

  useEffect(() => {
    clearCompletionBadge();
  }, [clearCompletionBadge]);

  useEffect(() => {
    loadInitialSession();
  }, [loadInitialSession]);

  useEffect(() => {
    agentApi.getSkills()
      .then((res) => {
        const enabledIds = new Set(res.skills.map((skill) => skill.id));
        setSkills(res.skills);
        const defaultId =
          (enabledIds.has(res.default_skill_id) ? res.default_skill_id : '') ||
          res.skills[0]?.id ||
          '';
        setDefaultSkillIds(defaultId ? [defaultId] : []);
      })
      .catch((error) => {
        console.error('Failed to load chat skills:', error);
      });
  }, []);

  useEffect(() => {
    let active = true;
    void workspaceApi.getCapabilities()
      .then((catalog) => {
        if (!active) return;
        setCapabilityPreviewBySession((current) => {
          if (current[capabilitySessionKey]) return current;
          const defaults = catalog.defaults.chat;
          return {
            ...current,
            [capabilitySessionKey]: {
              toolIds: defaults.toolIds,
              dataSourceIds: defaults.dataSourceIds,
              mcpIds: defaults.mcpIds,
              expertIds: [],
              expertTeamIds: [],
            },
          };
        });
      })
      .catch((error) => {
        console.error('Failed to load default Chat capabilities:', error);
      });
    return () => {
      active = false;
    };
  }, [capabilitySessionKey]);

  const loadAgentStatus = useCallback(async (refresh = false) => {
    const requestId = agentStatusRequestIdRef.current + 1;
    agentStatusRequestIdRef.current = requestId;
    setAgentStatusChecking(true);
    try {
      const status = await agentApi.getStatus(refresh);
      if (!isMountedRef.current || agentStatusRequestIdRef.current !== requestId) return;
      setAgentStatus(status);
      setAgentStatusError(null);
      setModelListFailed(false);
      if (status.backend === 'codex_app_server' && status.available && status.modelCount) {
        try {
          const models = (await agentApi.getModels()).filter((item) => item.provider === status.backend);
          if (!isMountedRef.current || agentStatusRequestIdRef.current !== requestId) return;
          setCodexModels(models);
          setModelListFailed(!models.length);
        } catch {
          if (!isMountedRef.current || agentStatusRequestIdRef.current !== requestId) return;
          setCodexModels([]);
          setModelListFailed(true);
        }
      } else {
        setCodexModels([]);
        if (status.backend !== 'codex_app_server') setCodexModel('');
      }
    } catch (error: unknown) {
      if (!isMountedRef.current || agentStatusRequestIdRef.current !== requestId) return;
      setAgentStatus(null);
      setAgentStatusError(getParsedApiError(error).message);
    } finally {
      if (isMountedRef.current && agentStatusRequestIdRef.current === requestId) {
        setAgentStatusChecking(false);
      }
    }
  }, []);

  useEffect(() => {
    void loadAgentStatus();
  }, [loadAgentStatus]);

  useEffect(() => {
    let active = true;

    if (role === 'member') {
      void apiClient.get('/api/v1/workspace/chat-settings').then(({ data }) => {
        if (active) { setContextCompressionEnabled(Boolean(data.enabled)); setContextCompressionLoaded(true); setContextCompressionError(null); }
      }).catch(error => { if (active) setContextCompressionError(getParsedApiError(error).message); });
      return () => { active = false; };
    }
    void systemConfigApi.getConfig(false)
      .then((config) => {
        if (!active) {
          return;
        }
        const enabledItem = config.items.find((item) => item.key === CONTEXT_COMPRESSION_CONFIG_KEY);
        setContextCompressionEnabled(String(enabledItem?.value ?? '').trim().toLowerCase() === 'true');
        setContextCompressionConfigVersion(config.configVersion);
        setContextCompressionMaskToken(config.maskToken || '******');
        setContextCompressionLoaded(true);
        setContextCompressionError(null);
      })
      .catch((error) => {
        if (!active) {
          return;
        }
        const parsed = getParsedApiError(error);
        setContextCompressionLoaded(false);
        setContextCompressionError(parsed.message || '无法读取上下文压缩配置');
        console.error('Failed to load context compression setting:', error);
      });

    return () => {
      active = false;
    };
  }, [role]);

  const updateContextCompressionEnabled = useCallback(
    async (nextEnabled: boolean) => {
      if (!contextCompressionLoaded || contextCompressionSaving) {
        return;
      }

      const previousEnabled = contextCompressionEnabled;
      setContextCompressionEnabled(nextEnabled);
      setContextCompressionSaving(true);
      setContextCompressionError(null);

      try {
        if (role === 'member') {
          await apiClient.put('/api/v1/workspace/chat-settings', { enabled: nextEnabled });
          return;
        }
        const result = await systemConfigApi.update({
          configVersion: contextCompressionConfigVersion,
          maskToken: contextCompressionMaskToken,
          reloadNow: true,
          items: [
            {
              key: CONTEXT_COMPRESSION_CONFIG_KEY,
              value: nextEnabled ? 'true' : 'false',
            },
          ],
        });
        setContextCompressionConfigVersion(result.configVersion || contextCompressionConfigVersion);
      } catch (error) {
        const parsed = getParsedApiError(error);
        setContextCompressionEnabled(previousEnabled);
        setContextCompressionError(parsed.message || '上下文压缩设置保存失败');
      } finally {
        setContextCompressionSaving(false);
      }
    },
    [
      role,
      contextCompressionConfigVersion,
      contextCompressionEnabled,
      contextCompressionLoaded,
      contextCompressionMaskToken,
      contextCompressionSaving,
    ],
  );

  const availableSkillIds = React.useMemo(() => new Set(skills.map((skill) => skill.id)), [skills]);
  const defaultQuickQuestions = QUICK_QUESTIONS.filter((question) => availableSkillIds.has(question.skill));
  const personalizedQuickQuestions = React.useMemo(() => buildPersonalizedQuickQuestions({
    sessions,
    messages,
    stockIndex,
    availableSkillIds,
    language,
  }), [availableSkillIds, language, messages, sessions, stockIndex]);
  const quickQuestions = personalizedQuickQuestions.length > 0 ? personalizedQuickQuestions : defaultQuickQuestions.map((question) => ({ ...question, label: localize(question.label, question.labelEn) }));
  const showingPersonalizedQuickQuestions = personalizedQuickQuestions.length > 0;
  const workspaceStarters = workspace === 'general' ? [] : WORKSPACE_STARTERS[workspace];
  const selectedSkillIdSet = new Set(selectedSkillIds);
  const skillLimitReached = selectedSkillIds.length >= MAX_SELECTED_SKILLS;
  const agentConfirmedUnavailable = Boolean(agentStatus && !agentStatus.available);
  const codexSelectionInvalid = agentStatus?.backend === 'codex_app_server' && Boolean(codexModel)
    && !expertChat.enabled && !codexModels.some((item) => item.model === codexModel);
  const canPlan = !messages.length && !authoringActive && !expertChat.enabled && !!codexModel &&
    !codexSelectionInvalid && agentStatus?.backend === 'codex_app_server' && agentStatus.available &&
    agentStatus.route === 'chatgpt_subscription' && agentStatus.accountType === 'chatgpt' && agentStatus.isolationVerified;
  const reviewMode = canPlan && reviewChoice?.session === sessionId && reviewChoice.model === codexModel
    ? reviewChoice.value : 'off';
  const reviewer = reviewMode.startsWith('codex:') ? reviewMode.slice(6) : '';
  const missingReviewer = !!reviewer && !codexModels.some(item => item.model === reviewer);
  const agentAvailable = Boolean(agentStatus?.available) && !agentStatusChecking && !codexSelectionInvalid && !missingReviewer;
  const needsModel = agentConfirmedUnavailable && agentStatus?.message === 'no_agent_primary';
  const showSetup = needsModel && !messages.length && !loading && !expertChat.running && !input.trim();
  const configureModel = () => navigate('/settings?tab=model&setup=channels');
  const codexError = agentStatus?.backend === 'codex_app_server' ? ({
    login_required: localize('请在运行 AIStock 的电脑上使用 ChatGPT 账号登录 Codex，再重新检查。', 'Sign into Codex with ChatGPT on the AIStock host, then check again.'),
    subscription_required: localize('无法确认 ChatGPT 订阅通道。已停止调用，不会改用 API。', 'ChatGPT subscription routing is unverified. API fallback is off.'),
    model_unavailable: localize('当前模型不可用，请刷新模型列表。', 'Model unavailable. Refresh the model list.'),
    capability_unsupported: localize('当前环境不支持本机 Codex，或无法确认只读隔离。', 'This host does not support isolated Codex sessions.'),
    protocol_error: localize('Codex 启动或协议检查失败，请在主机上检查运行权限和版本。', 'Codex startup failed. Check permissions and version on the host.'),
  } as Record<string, string>)[agentStatus.errorCode || ''] : undefined;
  const agentUnavailableMessage = codexError || (agentStatus?.errorCode === 'agent_mode_disabled'
    ? t('chat.agentModeDisabled')
    : agentStatus?.errorCode === 'platform_unsupported'
      ? t('chat.agentPlatformUnsupported')
      : agentStatus?.backend === 'codex_app_server'
        ? t('chat.codexUnavailableMessage')
        : t('chat.defaultUnavailableMessage'));
  const agentUnavailableError = agentConfirmedUnavailable
    ? createParsedApiError({
        title: t('chat.agentBackendUnavailableTitle'),
        message: agentUnavailableMessage,
        rawMessage: `${agentStatus?.errorCode || 'capability_unsupported'}: ${agentStatus?.message || ''}`,
        category: 'upstream_network',
      })
    : null;

  const getSkillNames = useCallback(
    (skillIds: string[]) => skillIds.map((id) => skills.find((s) => s.id === id)?.name || id),
    [skills],
  );

  const normalizeSelectedSkillIds = useCallback((skillIds: string[]) => {
    const enabledIds = new Set(skills.map((skill) => skill.id));
    const normalized: string[] = [];
    for (const skillId of skillIds) {
      const cleaned = skillId.trim();
      if (cleaned && enabledIds.has(cleaned) && !normalized.includes(cleaned)) {
        normalized.push(cleaned);
      }
    }
    return normalized.slice(0, MAX_SELECTED_SKILLS);
  }, [skills]);

  const toggleSkillSelection = useCallback((skillId: string) => {
    if (selectedSkillIds.includes(skillId)) {
      setSelectedSkillIds(selectedSkillIds.filter((id) => id !== skillId));
      return;
    }
    if (selectedSkillIds.length < MAX_SELECTED_SKILLS) {
      setSelectedSkillIds([...selectedSkillIds, skillId]);
    }
  }, [selectedSkillIds, setSelectedSkillIds]);

  const handleStartNewChat = useCallback(() => {
    followUpHydrationTokenRef.current += 1;
    setIsFollowUpContextLoading(false);
    followUpContextRef.current = null;
    setActiveStockContext(null);
    setActiveStockCode(null);
    requestScrollToBottom('auto');
    useAgentChatStore.getState().startNewChat();
    setSidebarOpen(false);
  }, [requestScrollToBottom]);

  const handleSwitchSession = useCallback((targetSessionId: string) => {
    if (targetSessionId === sessionId) {
      setSidebarOpen(false);
      return;
    }
    followUpHydrationTokenRef.current += 1;
    setIsFollowUpContextLoading(false);
    followUpContextRef.current = null;
    setActiveStockContext(null);
    setActiveStockCode(null);
    requestScrollToBottom('auto');
    switchSession(targetSessionId);
    setSidebarOpen(false);
  }, [requestScrollToBottom, sessionId, switchSession]);

  const confirmDelete = useCallback(() => {
    if (!deleteConfirmId) return;
    agentApi.deleteChatSession(deleteConfirmId)
      .then(() => {
        loadSessions();
        if (deleteConfirmId === sessionId) {
          handleStartNewChat();
        }
      })
      .catch((error) => {
        console.error('Failed to delete chat session:', error);
        setSendToast({ type: 'error', message: localize(
          '无法删除会话。如果回答或复核仍在运行，请先停止或等待结束。',
          'Could not delete the session. Stop any running answer or review, or wait for it to finish.',
        ) });
      });
    setDeleteConfirmId(null);
  }, [deleteConfirmId, sessionId, loadSessions, handleStartNewChat, localize]);

  // Handle follow-up from report page: ?stock=600519&name=贵州茅台&recordId=xxx
  useEffect(() => {
    // Discussion owns its own run/source query parameters and must not be
    // consumed by the legacy single-Agent report hydration effect.
    if (discussionMode) {
      const legacyRun = searchParams.get('run');
      if (legacyRun && legacyRun !== 'new') setSearchParams((current) => {
        const next = new URLSearchParams(current);
        next.set('runId', legacyRun); next.delete('run'); next.delete('mode');
        return next;
      });
      return;
    }
    const runId = searchParams.get('runId');
    if (runId && /^[a-zA-Z0-9_-]{1,64}$/.test(runId)) {
      const hydrationToken = ++followUpHydrationTokenRef.current;
      followUpContextRef.current = null;
      setIsFollowUpContextLoading(true);
      void workspaceApi.getRun(runId).then((run) => {
        if (!isMountedRef.current || followUpHydrationTokenRef.current !== hydrationToken) return;
        const context = buildWorkspaceFollowUpContext(run);
        followUpContextRef.current = context;
        setActiveStockCode(context.stock_code || null);
        setActiveStockContext(context.stock_code ? context : null);
        setInput(`请基于「${run.taskSnapshot.name}」这份已有报告解释关键结论、证据缺口和风险，不重新运行分析。报告：/runs/${run.id}`);
      }).catch(() => {
        if (isMountedRef.current && followUpHydrationTokenRef.current === hydrationToken) {
          setSendToast({ type: 'error', message: '报告读取失败，未附加研究上下文。请返回报告重试。' });
        }
      }).finally(() => {
        if (isMountedRef.current && followUpHydrationTokenRef.current === hydrationToken) setIsFollowUpContextLoading(false);
      });
      setSearchParams(defaultDiscussion ? { mode: 'direct' } : {}, { replace: true });
      return;
    }
    const stock = sanitizeFollowUpStockCode(searchParams.get('stock'));
    const name = sanitizeFollowUpStockName(searchParams.get('name'));
    const recordId = parseFollowUpRecordId(searchParams.get('recordId'));

    if (!stock) {
      setSearchParams(defaultDiscussion ? { mode: 'direct' } : {}, { replace: true });
      return;
    }

    const hydrationToken = ++followUpHydrationTokenRef.current;
    setInput(buildFollowUpPrompt(stock, name));
    setActiveStockCode(stock);
    setActiveStockContext({
      stock_code: stock,
      stock_name: name,
    });
    followUpContextRef.current = {
      stock_code: stock,
      stock_name: name,
    };
    if (recordId !== undefined) {
      setIsFollowUpContextLoading(true);
    }
    void resolveChatFollowUpContext({
      stockCode: stock,
      stockName: name,
      recordId,
    }).then((context) => {
      if (!isMountedRef.current || followUpHydrationTokenRef.current !== hydrationToken) {
        return;
      }
      followUpContextRef.current = context;
    }).finally(() => {
      if (isMountedRef.current && followUpHydrationTokenRef.current === hydrationToken) {
        setIsFollowUpContextLoading(false);
      }
    });
    setSearchParams(defaultDiscussion ? { mode: 'direct' } : {}, { replace: true });
  }, [searchParams, setSearchParams, defaultDiscussion, discussionMode]);

  const handleSend = useCallback(
    async (
      overrideMessage?: string,
      overrideSkillIds?: string[],
      overrideStockContext?: ActiveStockContext,
    ) => {
      const msgText = (overrideMessage ?? input).trim();
      if (!msgText || loading || expertChat.pending || !agentAvailable || !agentStatus) return;
      if (overrideMessage !== undefined) {
        setInput(msgText);
      }
      const requestedSkillIds = overrideSkillIds ?? selectedSkillIds;
      const planned = reviewMode !== 'off';
      const usedSkillIds = planned ? [] : normalizeSelectedSkillIds(requestedSkillIds);
      const usedSkillNames = usedSkillIds.length > 0 ? getSkillNames(usedSkillIds) : ['通用'];
      const runtimeStockContext = runtimeOwnsStockContext
        ? overrideStockContext
        : undefined;

      let nextActiveStockContext = runtimeStockContext ?? activeStockContext;
      let useActiveContextForThisSend = Boolean(runtimeStockContext);
      const stockResolution = runtimeStockContext
        ? null
        : resolveActiveStockContextFromMessage(msgText, activeStockContext);
      if (stockResolution) {
        nextActiveStockContext = stockResolution.context;
        useActiveContextForThisSend = stockResolution.useForCurrentSend;
      } else if (
        runtimeOwnsStockContext
        && !runtimeStockContext
        && (!nextActiveStockContext || SWITCH_STOCK_MESSAGE_RE.test(msgText))
      ) {
        const nameContext = resolveUniqueStockNameContext(msgText, stockIndex);
        if (nameContext) {
          nextActiveStockContext = nameContext;
          useActiveContextForThisSend = true;
        }
      }
      const contextForSend = useActiveContextForThisSend
        ? nextActiveStockContext
        : followUpContextRef.current ?? nextActiveStockContext ?? undefined;

      const payload = {
        message: msgText,
        ...(agentStatus.backend === 'codex_app_server' && codexModel ? { model: codexModel } : {}),
        session_id: sessionId,
        skills: usedSkillIds,
        capabilities: {
          skillIds: usedSkillIds,
          toolIds: planned ? [] : capabilityPreview.toolIds,
          mcpIds: planned ? [] : capabilityPreview.mcpIds,
          dataSourceIds: planned ? [] : capabilityPreview.dataSourceIds,
          expertIds: [],
          expertTeamIds: [],
        },
        context: planned ? undefined : language !== 'zh' ? { ...contextForSend, report_language: language } : contextForSend ?? undefined,
        ...(planned ? { automatic_review: reviewMode === 'claude_code'
          ? { focus: 'counterexample' as const, claude_code: true as const }
          : { focus: 'counterexample' as const, ...(reviewer ? { codex_model: reviewer } : {}) },
        } : {}),
      };
      if (expertChat.enabled && !authoringActive) {
        const source = followUpContextRef.current?.previous_analysis_summary;
        const sourceRunId = source && typeof source === 'object' && 'sourceRunId' in source && typeof source.sourceRunId === 'string'
          ? source.sourceRunId : undefined;
        await expertChat.send(msgText, payload.capabilities, () => {
          followUpHydrationTokenRef.current += 1;
          followUpContextRef.current = null;
          setIsFollowUpContextLoading(false);
          setInput('');
          requestScrollToBottom('smooth');
        }, sourceRunId);
        return;
      }
      // Consent covers one submission, even when a preflight rejects it or
      // the user stops before the first SSE event. Keep the draft until accepted.
      setReviewChoice(undefined);
      await startStream(payload, {
        skillNames: usedSkillNames,
        skillName: usedSkillNames.join('、'),
        onAccepted: () => {
          followUpHydrationTokenRef.current += 1;
          followUpContextRef.current = null;
          setIsFollowUpContextLoading(false);
          if (nextActiveStockContext) {
            setActiveStockContext(nextActiveStockContext);
            setActiveStockCode(nextActiveStockContext.stock_code);
          }
          setInput('');
          setMobileSkillPickerOpen(false);
          requestScrollToBottom('smooth');
        },
      });
    },
    [activeStockContext, authoringActive, agentAvailable, agentStatus, capabilityPreview, codexModel, expertChat, getSkillNames, input, language, loading, normalizeSelectedSkillIds, requestScrollToBottom, reviewMode, reviewer, runtimeOwnsStockContext, selectedSkillIds, sessionId, startStream, stockIndex],
  );

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing) return;
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSend();
    }
  };

  const handleQuickQuestion = (q: Pick<(typeof QUICK_QUESTIONS)[0], 'label' | 'skill' | 'stockContext'>) => {
    setSelectedSkillIds([q.skill]);
    handleSend(q.label, [q.skill], q.stockContext);
  };

  const showSendFeedback = useCallback((nextToast: { type: 'success' | 'error'; message: string }, durationMs: number) => {
    if (sendToastTimerRef.current !== null) {
      window.clearTimeout(sendToastTimerRef.current);
    }
    setSendToast(nextToast);
    sendToastTimerRef.current = window.setTimeout(() => {
      setSendToast(null);
      sendToastTimerRef.current = null;
    }, durationMs);
  }, []);

  const toggleThinking = (msgId: string) => {
    setExpandedThinking((prev) => {
      const next = new Set(prev);
      if (next.has(msgId)) next.delete(msgId);
      else next.add(msgId);
      return next;
    });
  };

  const copyMessageToClipboard = async (msgId: string, content: string) => {
    try {
      await navigator.clipboard.writeText(content);
      setCopiedMessages((prev) => new Set(prev).add(msgId));
      const existingTimer = copyResetTimerRef.current[msgId];
      if (existingTimer !== undefined) {
        window.clearTimeout(existingTimer);
      }
      copyResetTimerRef.current[msgId] = window.setTimeout(() => {
        setCopiedMessages((prev) => {
          const next = new Set(prev);
          next.delete(msgId);
          return next;
        });
        delete copyResetTimerRef.current[msgId];
      }, 2000);
    } catch (err) {
      console.error('Copy failed:', err);
    }
  };

  const downloadMessageAsMarkdown = useCallback((msg: Message) => {
    const skillLabel = getMessageSkillLabel(msg);
    const heading = msg.role === 'user' ? '# 用户消息' : `# AI 回复${skillLabel ? ` · ${skillLabel}` : ''}`;
    const content = [heading, '', msg.content].join('\n');
    const blob = new Blob([content], { type: 'text/markdown;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = `${msg.role === 'user' ? 'user' : 'assistant'}-message-${msg.id}.md`;
    document.body.appendChild(anchor);
    anchor.click();
    document.body.removeChild(anchor);
    URL.revokeObjectURL(url);
  }, []);

  const getCurrentStage = (steps: ProgressStep[]): string => {
    if (steps.length === 0) return '正在连接...';
    const last = steps[steps.length - 1];
    if (last.type === 'thinking') return last.message || 'AI 正在思考...';
    if (last.type === 'tool_start')
      return `${last.display_name || last.tool}...`;
    if (last.type === 'tool_done')
      return `${last.display_name || last.tool} 完成`;
    if (last.type === 'stage_start')
      return last.message || `Starting ${last.stage || 'stage'}...`;
    if (last.type === 'stage_done')
      return getStageDoneLabel(last);
    if (last.type === 'pipeline_timeout')
      return last.message || `${last.stage || 'pipeline'} timed out`;
    if (last.type === 'pipeline_budget_skipped')
      return getPipelineBudgetSkippedLabel(last);
    if (last.type === 'generating')
      return last.message || '正在生成最终分析...';
    return '处理中...';
  };

  const renderThinkingBlock = (msg: Message) => {
    if (!msg.thinkingSteps || msg.thinkingSteps.length === 0) return null;
    const isExpanded = expandedThinking.has(msg.id);
    const toolSteps = msg.thinkingSteps.filter((s) => s.type === 'tool_done');
    const totalDuration = toolSteps.reduce(
      (sum, s) => sum + (s.duration || 0),
      0,
    );
    const summary = `${toolSteps.length} 个工具调用 · ${totalDuration.toFixed(1)}s`;

    return (
      <button
        onClick={() => toggleThinking(msg.id)}
        className="flex items-center gap-2 text-xs text-muted-text hover:text-secondary-text transition-colors mb-2 w-full text-left"
      >
        <svg
          className={`w-3 h-3 transition-transform flex-shrink-0 ${isExpanded ? 'rotate-90' : ''}`}
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2}
            d="M9 5l7 7-7 7"
          />
        </svg>
        <span className="flex items-center gap-1.5">
          <span className="opacity-60"><UiLiteral text={"思考过程"} /></span>
          <span className="text-muted-text/50">·</span>
          <span className="opacity-50">{summary}</span>
        </span>
      </button>
    );
  };

  const renderThinkingDetails = (steps: ProgressStep[]) => (
    <div className="mb-3 pl-5 border-l border-border/40 space-y-1.5 animate-fade-in">
      {steps.map((step, idx) => {
        let statusClass = 'chat-progress-item-muted';
        let iconClass = 'chat-progress-dot-muted';
        let text = '';
        if (step.type === 'thinking') {
          text = step.message || `第 ${step.step} 步：思考`;
          statusClass = 'chat-progress-item-thinking';
          iconClass = 'chat-progress-dot-thinking';
        } else if (step.type === 'tool_start') {
          text = `${step.display_name || step.tool}...`;
          statusClass = 'chat-progress-item-tool';
          iconClass = 'chat-progress-dot-tool';
        } else if (step.type === 'tool_done') {
          text = `${step.display_name || step.tool} (${step.duration}s)`;
          statusClass = step.success ? 'chat-progress-item-success' : 'chat-progress-item-danger';
          iconClass = step.success ? 'chat-progress-dot-success' : 'chat-progress-dot-danger';
        } else if (step.type === 'stage_start') {
          text = step.message || `Starting ${step.stage || 'stage'}...`;
          statusClass = 'chat-progress-item-thinking';
          iconClass = 'chat-progress-dot-thinking';
        } else if (step.type === 'stage_done') {
          const isSuccess = isStageDoneSuccessful(step.status);
          text = getStageDoneLabel(step);
          statusClass = isSuccess ? 'chat-progress-item-success' : 'chat-progress-item-danger';
          iconClass = isSuccess ? 'chat-progress-dot-success' : 'chat-progress-dot-danger';
        } else if (step.type === 'pipeline_timeout') {
          text = step.message || `${step.stage || 'pipeline'} timed out`;
          statusClass = 'chat-progress-item-danger';
          iconClass = 'chat-progress-dot-danger';
        } else if (step.type === 'pipeline_budget_skipped') {
          text = getPipelineBudgetSkippedLabel(step);
          statusClass = 'chat-progress-item-muted';
          iconClass = 'chat-progress-dot-muted';
        } else if (step.type === 'generating') {
          text = step.message || '生成分析';
          statusClass = 'chat-progress-item-generating';
          iconClass = 'chat-progress-dot-generating';
        } else {
          text = step.message || step.type;
        }
        return (
          <div
            key={idx}
            className={cn('chat-progress-item', statusClass)}
          >
            <span className={cn('chat-progress-dot', iconClass)} />
            <span className="leading-relaxed">{text}</span>
          </div>
        );
      })}
    </div>
  );

  const sidebarContent = (
    <>
      <div className="border-b border-border/75 p-3">
        <div className="mb-3 flex items-center gap-2 px-1">
          <History className="h-4 w-4 text-muted-text" aria-hidden="true" />
          <h2 className="text-sm font-semibold text-foreground">{localize('对话', 'Conversations')}</h2>
        </div>
        <Button
          variant="action-primary"
          size="sm"
          onClick={handleStartNewChat}
          className="w-full justify-start"
          aria-label={localize('开启新对话', 'Start a new conversation')}
        >
          <Plus className="h-4 w-4" aria-hidden="true" />
          {localize('新建对话', 'New conversation')}
        </Button>
      </div>
      <ScrollArea testId="chat-session-list-scroll" viewportClassName="p-3">
        {sessionsLoading ? (
          <DashboardStateBlock
            loading
            compact
            title={localize('加载对话中...', 'Loading conversations…')}
            className="rounded-2xl border border-dashed border-border/50 bg-surface/30"
          />
        ) : sessions.length === 0 ? (
          <DashboardStateBlock
            compact
            title={localize('暂无历史对话', 'No previous conversations')}
            description={localize('开始提问后，这里会保留会话记录。', 'Your conversations will appear here after your first question.')}
            className="rounded-2xl border border-dashed border-border/50 bg-surface/30"
          />
        ) : (
          <div className="space-y-2">
            {sessions.map((s) => (
              <div key={s.session_id} className="session-item-row">
                <button
                  type="button"
                  onClick={() => handleSwitchSession(s.session_id)}
                  className={`session-item ${s.session_id === sessionId ? 'active' : ''}`}
                  aria-label={localize(`切换到对话 ${s.title}`, `Open conversation: ${s.title}`)}
                  aria-current={s.session_id === sessionId ? 'page' : undefined}
                >
                  <div className="indicator" />
                  <div className="content">
                    <span className="title">{s.title}</span>
                    <div className="mt-0.5 flex items-center gap-2">
                      <span className="meta">
                        {localize(`${s.message_count} 条对话`, `${s.message_count} messages`)}
                      </span>
                      {s.last_active && (
                        <>
                          <span className="separator" />
                          <span className="meta">
                            {new Date(s.last_active).toLocaleDateString(uiLocale(language), { month: 'short', day: 'numeric' })}
                          </span>
                        </>
                      )}
                    </div>
                  </div>
                </button>
                <button
                  type="button"
                  className="delete-btn"
                  onClick={() => {
                    setDeleteConfirmId(s.session_id);
                  }}
                  aria-label={localize(`删除对话 ${s.title}`, `Delete conversation: ${s.title}`)}
                >
                  <svg
                    className="w-3.5 h-3.5"
                    fill="none"
                    stroke="currentColor"
                    viewBox="0 0 24 24"
                  >
                    <path
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      strokeWidth={2}
                      d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16"
                    />
                  </svg>
                </button>
              </div>
            ))}
          </div>
        )}
      </ScrollArea>
    </>
  );

  const selectedSkillSummary = selectedSkillIds.length > 0
    ? getSkillNames(selectedSkillIds).join('、')
    : localize('通用分析', 'General analysis');

  return (
    <div
      data-testid="chat-workspace"
      className="conversation-workspace flex min-w-0 overflow-hidden"
    >
      <Drawer isOpen={sidebarOpen} onClose={() => setSidebarOpen(false)}
        title={localize('历史对话', 'Conversation history')} side="left" width="max-w-sm" zIndex={60}>
        <div className="flex h-full min-h-0 flex-col">{sidebarContent}</div>
      </Drawer>

      {/* Delete confirmation dialog */}
      <ConfirmDialog
        isOpen={Boolean(deleteConfirmId)}
        title={localize('删除对话', 'Delete conversation')}
        message={localize('删除后，该对话将不可恢复，确认删除吗？', 'This conversation cannot be recovered after deletion. Continue?')}
        confirmText={localize('删除', 'Delete')}
        cancelText={localize('取消', 'Cancel')}
        isDanger
        onConfirm={confirmDelete}
        onCancel={() => setDeleteConfirmId(null)}
      />

      <Drawer isOpen={capabilityPanelOpen} onClose={closeCapabilityPanel}
        title={localize('本次会话能力', 'Session capabilities')} width="max-w-lg" zIndex={60}>
            <AgentWorkspacePanel
              taskTypeLabel={authoringActive ? localize('策略创建', 'Strategy authoring') : workspaceCopy.taskTypeLabel}
              artifactTypes={authoringActive ? ['Skill'] : WORKSPACE_ARTIFACTS[workspace]}
              artifactStatus={authoringActive ? strategyState?.skillId ? localize('已保存', 'Saved') : localize('草稿', 'Draft') : undefined}
              skills={skills}
              selectedSkillIds={selectedSkillIds}
              selectedToolCount={capabilityPreview.toolIds.length}
              selectedDataSourceCount={capabilityPreview.dataSourceIds.length}
              selectedMcpCount={capabilityPreview.mcpIds.length}
              selectedExpertCount={expertChat.selection.expertIds.length}
              selectedExpertTeamCount={0}
              activeStockCode={activeStockCode}
              hasConversation={messages.length > 0}
              isRunning={loading || expertChat.pending}
            />
            {agentStatus?.backend === 'codex_app_server' && capabilityPreview.toolIds.includes('get_portfolio_snapshot') && (
              <p role="status" className="mb-2 text-xs leading-5 text-secondary-text">
                {localize('在问题中写明一个账户编号，例如「账户 #1」。Codex 可读取该账户的持仓和已保存的收盘价。编号见持仓管理。',
                  'Specify one account in your message, e.g. “Account #1”. Codex can read its positions and saved closes. Find the number in Holdings.')}
              </p>
            )}
            <AgentCapabilityPanel
              skills={skills}
              selectedSkillIds={selectedSkillIds}
              onToggleSkill={toggleSkillSelection}
              skillLimitReached={skillLimitReached}
              selectedToolIds={capabilityPreview.toolIds}
              onToggleTool={updateToolPreview}
              selectedDataSourceIds={capabilityPreview.dataSourceIds}
              onToggleDataSource={updateDataSourcePreview}
              selectedMcpIds={capabilityPreview.mcpIds}
              onToggleMcp={updateMcpPreview}
              selectedExpertIds={capabilityPreview.expertIds}
              showExperts={false}
              onToggleExpert={updateExpertPreview}
              selectedExpertTeamIds={capabilityPreview.expertTeamIds}
              onToggleExpertTeam={updateExpertTeamPreview}
              presentation="inline"
            />
      </Drawer>

      {/* Main Agent workspace */}
      <div className="flex h-full min-w-0 flex-1 overflow-hidden bg-card">
        <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
        <header className="relative z-20 flex-shrink-0 border-b border-border/75 px-4 py-3 md:px-5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex min-w-0 flex-1 items-center gap-3">
              <button
                type="button"
                onClick={() => setSidebarOpen(true)}
                className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-lg border border-border bg-background text-secondary-text transition-colors hover:bg-hover hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                aria-label={localize('历史对话', 'Conversation history')}
                aria-expanded={sidebarOpen}
              >
                <History className="h-4 w-4" aria-hidden="true" />
              </button>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h1 className="sr-only shrink-0 text-base font-semibold tracking-[-0.015em] text-foreground sm:not-sr-only">{workspaceCopy.title}</h1>
                  <StrategyAuthoringPanel compact key={sessionId} sessionId={sessionId} messageCount={messages.length} loading={loading || expertChat.pending}
                    hasDiscussion={messages.length > 0 || !!input.trim()} onMode={setStrategyState}
                    onCreated={(id, carry) => {
                      const seed = carry ? [...messages.slice(-6).map((message) => `${message.role}: ${message.content}`), input].join('\n\n').slice(-12000) : input;
                      handleStartNewChat();
                      useAgentChatStore.getState().startNewChat(id);
                      expertChat.update({ expertIds: [] });
                      setInput(seed);
                    }} />
                  <span className={cn(
                    'hidden shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border px-2 py-0.5 text-[10px] font-medium sm:inline-flex',
                    agentAvailable ? 'border-success/25 bg-success/5 text-success' : 'border-border bg-background text-muted-text',
                  )}>
                    <span className={cn('h-1.5 w-1.5 rounded-full', agentAvailable ? 'bg-success' : 'bg-muted-text')} />
                    {agentStatusChecking ? localize('检查中', 'Checking') : agentAvailable ? localize('可用', 'Available') : localize('不可用', 'Unavailable')}
                  </span>
                  {agentStatus && agentStatus.backend !== 'external_runtime' ? (
                <Badge
                  variant={agentStatus.backend === 'codex_app_server' ? 'warning' : 'history'}
                  size="sm"
                  className="hidden shrink-0 whitespace-nowrap sm:inline-flex"
                >
                  {t(agentStatus.backend === 'codex_app_server'
                    ? 'chat.codexBackendBadge'
                    : 'chat.defaultBackendBadge')}
                </Badge>
                  ) : null}
                </div>
                <p className="mt-0.5 hidden truncate text-[11px] text-muted-text sm:block">{workspaceCopy.subtitle}</p>
              </div>
            </div>
            <div className="flex shrink-0 flex-wrap items-center justify-end gap-2">
              <Button
                id="chat-capability-trigger"
                variant="secondary"
                size="sm"
                onClick={() => setCapabilityPanelOpen(true)}
                aria-label={localize('打开本次会话能力', 'Open session capabilities')}
                aria-expanded={capabilityPanelOpen}
              >
                <Network className="h-4 w-4" aria-hidden="true" />
                <span>{localize('能力', 'Capabilities')}</span>
              </Button>
              {messages.length > 0 ? (
                <>
                <Tooltip content={localize('导出会话为 Markdown 文件', 'Export conversation as a Markdown file')}>
                  <span className="inline-flex">
                    <Button
                      variant="action-primary"
                      size="sm"
                      onClick={() => downloadSession(messages, language)}
                      aria-label={localize('导出会话为 Markdown 文件', 'Export conversation as a Markdown file')}
                    >
                      <svg
                        className="w-4 h-4"
                        fill="none"
                        stroke="currentColor"
                        viewBox="0 0 24 24"
                      >
                        <path
                          strokeLinecap="round"
                          strokeLinejoin="round"
                          strokeWidth={2}
                          d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4"
                        />
                      </svg>
                      <span className="hidden sm:inline">{localize('导出会话', 'Export')}</span>
                    </Button>
                  </span>
                </Tooltip>
                <Tooltip content={localize('发送到已配置的通知机器人/邮箱', 'Send to configured notification channels')}>
                  <span className="inline-flex">
                    <Button
                      variant="action-primary"
                      size="sm"
                      disabled={sending}
                      onClick={async () => {
                        if (sending) return;
                        setSending(true);
                        setSendToast(null);
                        try {
                          const content = formatSessionAsMarkdown(messages, language);
                          await agentApi.sendChat(content);
                          showSendFeedback({ type: 'success', message: localize('已发送到通知渠道', 'Sent to notification channels') }, 3000);
                        } catch (err) {
                          const parsed = getParsedApiError(err);
                          showSendFeedback({
                            type: 'error',
                            message: parsed.message || localize('发送失败', 'Send failed'),
                          }, 5000);
                        } finally {
                          setSending(false);
                        }
                      }}
                      aria-label={localize('发送到已配置的通知机器人/邮箱', 'Send to configured notification channels')}
                    >
                      {sending ? (
                        <svg
                          className="w-4 h-4 animate-spin"
                          fill="none"
                          viewBox="0 0 24 24"
                        >
                          <circle
                            className="opacity-25"
                            cx="12"
                            cy="12"
                            r="10"
                            stroke="currentColor"
                            strokeWidth="4"
                          />
                          <path
                            className="opacity-75"
                            fill="currentColor"
                            d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4z"
                          />
                        </svg>
                      ) : (
                        <svg
                          className="w-4 h-4"
                          fill="none"
                          stroke="currentColor"
                          viewBox="0 0 24 24"
                        >
                          <path
                            strokeLinecap="round"
                            strokeLinejoin="round"
                            strokeWidth={2}
                            d="M12 19l9 2-9-18-9 18 9-2zm0 0v-8"
                          />
                        </svg>
                      )}
                      <span className="hidden sm:inline">{localize('发送', 'Send')}</span>
                    </Button>
                  </span>
                </Tooltip>
                </>
              ) : null}
            </div>
          </div>
          {agentStatus?.backend === 'codex_app_server' && agentStatus.isolationVerified === true ? (
            <div className="flex flex-wrap items-center gap-2 rounded-xl border border-border bg-surface px-3 py-2 text-xs">
              <span className="font-medium text-foreground">Codex</span>
              {agentStatus.route === 'chatgpt_subscription' && (
                <span className="text-muted-text">{localize('ChatGPT 订阅 · 只读隔离', 'ChatGPT subscription · Read only')}</span>
              )}
              {!expertChat.enabled && (
                <select className="min-w-0 max-w-full rounded-md border border-border bg-background px-2 py-1 text-foreground"
                  aria-label={localize('选择 Codex 模型', 'Choose Codex model')}
                  value={codexModel} disabled={loading || agentStatusChecking}
                  onChange={(e) => { setReviewChoice(undefined); setCodexModel(e.target.value); }}>
                  <option value="">{localize('使用 Codex 默认模型', 'Codex default model')}</option>
                  {codexSelectionInvalid && <option value={codexModel} disabled>{codexModel}</option>}
                  {codexModels.map(({ model }) => <option key={model} value={model}>{model}</option>)}
                </select>
              )}
              <button type="button" className="text-primary hover:underline" disabled={loading || agentStatusChecking}
                onClick={() => void loadAgentStatus(true)}>{localize('刷新连接', 'Refresh connection')}</button>
              {canPlan && !loading && <SubscriptionReview key={sessionId + ':' + codexModel} value={reviewMode} disabled={agentStatusChecking}
                models={codexModels.filter(item => item.model !== codexModel)}
                onChange={value => setReviewChoice({ session: sessionId, model: codexModel, value })} />}
              {missingReviewer && <span role="alert">{localize('复核模型已不可用，请重新选择。', 'Reviewer unavailable. Select again.')}</span>}
              {(modelListFailed || codexSelectionInvalid) && (
                <span role="alert" className="text-warning">{localize('未能确认模型，请刷新或选择默认模型。', 'Model unconfirmed. Refresh or choose the default.')}</span>
              )}
            </div>
          ) : agentStatus?.backend === 'codex_app_server' ? (
            <InlineAlert
              variant="warning"
              title={t('chat.codexLimitedTitle')}
              message={t('chat.codexLimitedMessage')}
              action={(
                <Button
                  variant="action-primary"
                  size="sm"
                  onClick={() => navigate('/settings?category=agent')}
                >
                  {t('chat.codexChangeBackend')}
                </Button>
              )}
              className="rounded-xl px-3 py-2 text-xs shadow-none"
            />
          ) : null}
          {sendToast ? (
            <InlineAlert
              variant={sendToast.type === 'success' ? 'success' : 'danger'}
              title={sendToast.type === 'success' ? uiLiteral('发送成功') : uiLiteral('发送失败')}
              message={sendToast.message}
              className="max-w-md rounded-xl px-3 py-2 text-xs shadow-none"
            />
          ) : null}
        </header>

        <div className="relative z-10 flex min-h-0 flex-1 flex-col overflow-hidden bg-background/55">
          {/* Messages */}
          <ScrollArea
            className="relative z-10 flex-1"
            viewportRef={messagesViewportRef}
            onScroll={handleMessagesScroll}
            viewportClassName="p-4 md:p-6"
            testId="chat-message-scroll"
          >
            <div className={cn('mx-auto w-full min-w-0 max-w-5xl space-y-6', messages.length === 0 && !loading && !expertChat.running && 'h-full')}>
            {showSetup ? (
              <section aria-labelledby="model-setup-title" className="mx-auto flex min-h-full max-w-xl flex-col justify-center py-5 md:py-10">
                <h2 id="model-setup-title" className="text-xl font-semibold text-foreground">
                  {uiLiteral('连接模型，开始个股研究')}
                </h2>
                <p className="mt-3 text-sm leading-6 text-secondary-text">
                  {uiLiteral('尚未配置默认模型。添加模型渠道，测试连接并保存后，即可在这里提问。')}
                </p>
                <div className="mt-5 flex flex-wrap items-center gap-3">
                  {role !== 'member' && <Button variant="secondary" onClick={() => navigate('/settings?tab=agent')}>
                    {localize('接入本机 Codex', 'Connect local Codex')}
                  </Button>}
                  <Button variant="primary" onClick={configureModel}>{uiLiteral('配置模型')}</Button>
                  <Button variant="secondary" disabled={agentStatusChecking} onClick={() => {
                    setModelRechecked(true);
                    void loadAgentStatus(true);
                  }}>
                    {agentStatusChecking ? t('chat.statusCheckingTitle') : t('chat.recheckAgentStatus')}
                  </Button>
                </div>
                {modelRechecked && (
                  <p role="status" className="mt-3 text-sm text-secondary-text">
                    {agentStatusChecking ? t('chat.statusCheckingTitle') : uiLiteral('重新检查后仍未找到默认模型。请确认已保存模型配置。')}
                  </p>
                )}
                {workspace === 'general' && !authoringActive && <OwnerOverview />}
                <div className="mt-7 border-t border-border pt-5">
                  <p className="mb-3 text-sm leading-6 text-secondary-text">
                    {uiLiteral('先用示例数据体验研究报告和专家讨论，无需配置模型。')}
                  </p>
                  <Button variant="secondary" onClick={() => navigate('/try')}>{uiLiteral('体验示例报告')}</Button>
                </div>
              </section>
            ) : messages.length === 0 && !loading && !expertChat.running ? (
              <div className="flex min-h-full items-center justify-center px-2 py-5">
                <EmptyState
                  title={workspaceCopy.emptyTitle}
                  description={workspaceCopy.emptyDescription}
                  className="max-w-[42rem] border-0 bg-transparent shadow-none"
                  icon={(
                    <svg
                      className="h-8 w-8"
                      fill="none"
                      stroke="currentColor"
                      viewBox="0 0 24 24"
                    >
                      <path
                        strokeLinecap="round"
                        strokeLinejoin="round"
                        strokeWidth={1.5}
                        d="M9.663 17h4.673M12 3v1m6.364 1.636l-.707.707M21 12h-1M4 12H3m3.343-5.657l-.707-.707m2.828 9.9a5 5 0 117.072 0l-.548.547A3.374 3.374 0 0014 18.469V19a2 2 0 11-4 0v-.531c0-.895-.356-1.754-.988-2.386l-.548-.547z"
                      />
                    </svg>
                  )}
                  action={(
                    <div className="flex w-full min-w-0 max-w-xl flex-col items-center gap-3">
                      {workspace === 'general' && !authoringActive && <OwnerOverview />}
                      {workspace === 'general' && showingPersonalizedQuickQuestions ? (
                        <p className="text-xs font-medium text-muted-text">{localize('根据你最近关注的股票生成', 'Based on stocks you recently researched')}</p>
                      ) : null}
                      <div className="flex flex-wrap justify-center gap-2">
                      {workspace === 'general' ? quickQuestions.map((q, i) => (
                        <button key={i} onClick={() => handleQuickQuestion(q)} disabled={!agentAvailable} className="quick-question-btn disabled:cursor-not-allowed disabled:opacity-60">
                          {q.label}
                        </button>
                      )) : workspaceStarters.map((prompt) => (
                        <button key={prompt} onClick={() => void handleSend(prompt)} disabled={!agentAvailable} className="quick-question-btn disabled:cursor-not-allowed disabled:opacity-60">
                          {prompt}
                        </button>
                      ))}
                      </div>
                    </div>
                  )}
                />
              </div>
            ) : (
              messages.map((msg) => {
                const skillLabel = getMessageSkillLabel(msg);
                return (
                <div
                  key={msg.id}
                  className={`flex gap-4 ${msg.role === 'user' ? 'flex-row-reverse' : ''}`}
                >
                  <div
                    className={cn(
                      'flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-[10px] font-bold shadow-sm transition-all',
                      msg.role === 'user' ? 'chat-avatar-user' : 'chat-avatar-ai'
                    )}
                  >
                    {msg.role === 'user' ? 'U' : 'AI'}
                  </div>
                  <div
                    className={cn(
                      'group/message min-w-0 w-fit max-w-[min(100%,48rem)] overflow-hidden px-5 py-3.5 transition-colors',
                      msg.role === 'user' ? 'chat-bubble-user' : 'chat-bubble-ai'
                    )}
                  >
                    {msg.role === 'assistant' && (skillLabel || (msg.backend && msg.backend !== 'external_runtime')) && (
                      <div className="mb-2 flex flex-wrap gap-2">
                        {skillLabel ? <Badge variant="info" className="chat-skill-badge shadow-none" aria-label={uiLiteral(`技能 ${skillLabel}`)}>
                          <svg
                            className="w-3 h-3"
                            fill="none"
                            stroke="currentColor"
                            viewBox="0 0 24 24"
                          >
                            <path
                              strokeLinecap="round"
                              strokeLinejoin="round"
                              strokeWidth={2}
                              d="M13 10V3L4 14h7v7l9-11h-7z"
                            />
                          </svg>
                          {skillLabel}
                        </Badge> : null}
                        {msg.backend === 'codex_app_server' && msg.route && (
                          <span className="self-center break-all text-xs text-muted-text">
                            {msg.requestedModel && msg.requestedModel !== msg.model
                              ? localize('申请 ' + msg.requestedModel + ' · ', 'Requested ' + msg.requestedModel + ' · ') : ''}
                            {msg.modelSource === 'thread' && msg.model
                              ? localize('会话模型 ' + msg.model, 'Session model ' + msg.model)
                              : msg.model ? localize('实际 ' + msg.model, 'Used ' + msg.model) : localize('实际模型未确认', 'Unconfirmed model')}
                            {msg.route === 'chatgpt_subscription' && msg.isolationVerified
                              ? localize(' · 订阅通道 · 只读', ' · Subscription · Read only') : ''}
                          </span>
                        )}
                        {msg.backend && msg.backend !== 'external_runtime' ? (
                          <Badge variant={msg.backend === 'codex_app_server' ? 'warning' : 'history'} size="sm">
                            {t(msg.backend === 'codex_app_server'
                              ? 'chat.codexBackendBadge'
                              : 'chat.defaultBackendBadge')}
                          </Badge>
                        ) : null}
                      </div>
                    )}
                    {msg.role === 'assistant' && renderThinkingBlock(msg)}
                    {msg.role === 'assistant' &&
                      expandedThinking.has(msg.id) &&
                      msg.thinkingSteps &&
                      renderThinkingDetails(msg.thinkingSteps)}
                    {msg.role === 'assistant' ? (
                      <div className="relative">
                        <div className="mb-3 flex flex-wrap justify-end gap-2">
                          {msg.automaticReviews?.length ? <ReviewOutcomes rows={msg.automaticReviews} /> : null}
                          {msg.reviewCheckFailed && <span className="text-xs text-warning">
                            {localize('协作检查未完成，请查看第二意见记录。', 'Checks incomplete. See review history.')}
                          </span>}
                          {/^[1-9]\d*$/.test(msg.id) && !authoringActive && (
                            <ChatReview sessionId={sessionId} messageId={msg.id} content={msg.content}
                              model={msg.model || ''} models={codexModels} status={agentStatus} />
                          )}
                          <button
                            type="button"
                            onClick={() => copyMessageToClipboard(msg.id, msg.content)}
                            className="chat-copy-btn"
                            aria-label={copiedMessages.has(msg.id) ? text.copied : text.copy}
                          >
                            {copiedMessages.has(msg.id) ? text.copied : text.copy}
                          </button>
                          <button
                            type="button"
                            onClick={() => downloadMessageAsMarkdown(msg)}
                            className="chat-copy-btn"
                            aria-label={uiLiteral("导出此条消息为 Markdown")}
                          >
                            <UiLiteral text={"导出"} /></button>
                        </div>
                        <div className="chat-prose report-reading">
                          <Markdown remarkPlugins={[remarkGfm]} components={authoringActive ? { ...chartMarkdownComponents, pre: StrategyMessageBlock } : chartMarkdownComponents}>
                            {msg.content}
                          </Markdown>
                        </div>
                      </div>
                    ) : (
                      msg.content
                        .split('\n')
                        .map((line, i) => (
                          <p
                            key={i}
                            className="mb-1 last:mb-0 leading-relaxed"
                          >
                            {line || '\u00A0'}
                          </p>
                        ))
                    )}
                  </div>
                </div>
                );
              })
            )}

            {loading && (
              <div className="flex gap-4">
                <div className="w-8 h-8 rounded-full bg-elevated text-foreground flex items-center justify-center flex-shrink-0 text-xs font-bold">
                  AI
                </div>
                <div
                  role="status"
                  aria-live="polite"
                  className="min-w-[240px] max-w-[min(100%,48rem)] overflow-hidden rounded-2xl rounded-tl-sm border border-white/6 bg-card/72 px-5 py-4"
                >
                  <div className="flex items-center gap-2.5 text-sm text-secondary-text">
                    <div className="relative w-4 h-4 flex-shrink-0">
                      <div className="absolute inset-0 rounded-full border-2 border-cyan/20" />
                      <div className="absolute inset-0 rounded-full border-2 border-cyan border-t-transparent animate-spin" />
                    </div>
                    <span className="text-secondary-text">
                      {getCurrentStage(progressSteps)}
                    </span>
                  </div>
                  <p className="mt-2 pl-6 text-xs text-muted-text">
                    <UiLiteral text={"已运行 "} />{formatRunElapsed(runElapsedSeconds)}<UiLiteral text={"，可随时停止"} /></p>
                </div>
              </div>
            )}

            {expertChat.running && expertChat.run && <div role="status" className="chat-bubble-ai max-w-3xl px-5 py-4">
              <p className="text-sm font-medium"><UiLiteral text={"专家正在协作 · "} />{expertChat.run.taskSnapshot.name}</p>
              <p className="mt-2 text-xs text-secondary-text"><UiLiteral text={"在后台执行，切换页面不会中断。完成后报告会保存在本次对话。"} /></p>
            </div>}
            <div ref={messagesEndRef} />
            </div>
          </ScrollArea>

          {showJumpToBottom && (
            <div className="pointer-events-none absolute bottom-[5.75rem] right-4 z-20 md:bottom-24 md:right-6">
              <button
                type="button"
                className="pointer-events-auto chat-copy-btn shadow-soft-card"
                onClick={() => {
                  requestScrollToBottom('smooth');
                  scrollToBottom('smooth');
                }}
                aria-label={uiLiteral("查看最新消息")}
              >
                <svg
                  className="h-3.5 w-3.5"
                  fill="none"
                  stroke="currentColor"
                  viewBox="0 0 24 24"
                >
                  <path
                    strokeLinecap="round"
                    strokeLinejoin="round"
                    strokeWidth={2}
                    d="M19 14l-7 7m0 0l-7-7m7 7V3"
                  />
                </svg>
                <UiLiteral text={"有新消息"} /></button>
            </div>
          )}

          {/* Input area */}
          <div hidden={showSetup} className="relative z-20 shrink-0 border-t border-border/75 bg-card p-3 md:p-4">
            <div className="mx-auto w-full max-w-5xl space-y-3">
              {chatError ? <ApiErrorAlert error={chatError} /> : null}
              {terminalStatus === 'cancelled' ? (
                <div role="status" className="rounded-xl border border-slate-500/20 bg-slate-500/5 px-4 py-3 text-sm">
                  {t('chat.analysisStopped')}
                </div>
              ) : null}
              {terminalStatus === 'timeout' ? (
                <div role="status" className="rounded-xl border border-amber-500/20 bg-amber-500/5 px-4 py-3 text-sm">
                  {t('chat.analysisTimedOut')}
                </div>
              ) : null}
              {stopError ? (
                <div role="alert" className="rounded-xl border border-amber-500/20 bg-amber-500/5 px-4 py-3 text-sm">
                  {t('chat.stopRequestFailed')}
                </div>
              ) : null}
              {agentUnavailableError ? (
                <div className="space-y-2">
                  <ApiErrorAlert
                    error={agentUnavailableError}
                    actionLabel={needsModel ? uiLiteral('配置模型') : t('chat.openAgentSettings')}
                    onAction={needsModel ? configureModel : () => navigate('/settings?category=agent')}
                  />
                  <Button variant="secondary" size="sm" onClick={() => void loadAgentStatus(true)}>
                    {t('chat.recheckAgentStatus')}
                  </Button>
                </div>
              ) : null}
              {agentStatusError ? (
                <InlineAlert
                  variant="warning"
                  title={t('chat.statusUnavailableTitle')}
                  message={t('chat.statusUnavailableMessage')}
                  action={(
                    <Button variant="secondary" size="sm" onClick={() => void loadAgentStatus(true)}>
                      {t('chat.recheckAgentStatus')}
                    </Button>
                  )}
                  className="rounded-xl px-3 py-2 text-xs shadow-none"
                />
              ) : null}
              {agentStatusChecking ? (
                <InlineAlert
                  variant="info"
                  title={t('chat.statusCheckingTitle')}
                  message={t('chat.statusCheckingMessage')}
                  className="rounded-xl px-3 py-2 text-xs shadow-none"
                />
              ) : null}
              {isFollowUpContextLoading ? (
                <InlineAlert
                  variant="info"
                  title={localize('追问上下文加载中', 'Follow-up context loading')}
                  message={localize('正在加载历史分析上下文；现在可直接发送追问。', 'Loading prior analysis context. You can send a follow-up now.')}
                  className="rounded-xl px-3 py-2 text-xs shadow-none"
                />
              ) : null}
              <div data-testid="chat-composer-settings" className="grid max-h-[min(15rem,30dvh)] min-h-0 grid-cols-3 items-start gap-2 overflow-y-auto overscroll-contain">
              <details className="group min-w-0 rounded-lg border border-border bg-background open:col-span-3">
                <summary className="min-h-11 cursor-pointer list-none rounded-lg px-3 py-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
                  <span className="flex items-center justify-between gap-2"><span className="truncate font-medium">{localize('会话设置', 'Conversation settings')}</span><ChevronDown className="h-4 w-4 shrink-0 text-secondary-text transition-transform group-open:rotate-180 motion-reduce:transition-none" aria-hidden="true" /></span>
                  <span className="block text-xs text-secondary-text">
                    {contextCompressionSaving
                      ? localize('保存中...', 'Saving...')
                      : contextCompressionEnabled
                        ? localize('压缩已启用', 'Compression on')
                        : localize('压缩未启用', 'Compression off')}
                  </span>
                </summary>
                <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border px-3 py-3">
                <label
                  className={cn(
                    'inline-flex items-center gap-2 text-sm',
                    contextCompressionLoaded && !contextCompressionSaving
                      ? 'cursor-pointer text-foreground'
                      : 'cursor-not-allowed text-muted-text',
                  )}
                >
                  <input
                    type="checkbox"
                    checked={contextCompressionEnabled}
                    disabled={!contextCompressionLoaded || contextCompressionSaving}
                    onChange={(event) => void updateContextCompressionEnabled(event.target.checked)}
                    className="chat-skill-checkbox"
                  />
                  <span className="font-medium">{localize('上下文压缩', 'Context compression')}</span>
                  <span className="text-xs text-muted-text">{localize('节省长会话 token', 'Save tokens in long conversations')}</span>
                </label>
                <span className="text-xs text-muted-text">
                  {contextCompressionSaving
                    ? localize('保存中...', 'Saving...')
                    : contextCompressionEnabled
                      ? localize('已启用', 'Enabled')
                      : localize('未启用', 'Disabled')}
                </span>
                </div>
              </details>
              {skills.length > 0 && (
                <div className={cn('min-w-0 space-y-2', mobileSkillPickerOpen && 'col-span-3')}>
                  <button
                    type="button"
                    className="flex min-h-11 w-full items-center justify-between gap-2 rounded-lg border border-border bg-background px-3 py-2 text-left text-sm text-foreground hover:bg-hover focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                    aria-label={mobileSkillPickerOpen ? localize('收起策略选择', 'Collapse strategy selection') : localize('展开策略选择', 'Expand strategy selection')}
                    aria-expanded={mobileSkillPickerOpen}
                    aria-controls="chat-skill-picker-panel"
                    onClick={() => setMobileSkillPickerOpen((open) => !open)}
                  >
                    <span className="min-w-0">
                      <span className="block font-medium">Skills</span>
                      <span className="block truncate text-xs text-secondary-text">{selectedSkillSummary}</span>
                    </span>
                    <ChevronDown
                      className={cn(
                        'h-4 w-4 flex-shrink-0 text-muted-text transition-transform',
                        mobileSkillPickerOpen ? 'rotate-180' : '',
                      )}
                      aria-hidden="true"
                    />
                  </button>
                  <div
                    id="chat-skill-picker-panel"
                    data-testid="chat-skill-picker-panel"
                    className={cn(
                      mobileSkillPickerOpen ? 'flex' : 'hidden',
                      'max-h-40 flex-wrap items-start gap-x-5 gap-y-2 overflow-y-auto rounded-[10px] border border-border bg-background px-3 py-2',
                    )}
                  >
                    <span className="text-xs text-muted-text font-medium uppercase tracking-wider flex-shrink-0 mt-1">
                      Skills
                    </span>
                    <label className="flex items-center gap-1.5 text-sm cursor-pointer group mt-0.5">
                      <input
                        type="checkbox"
                        name="general-analysis"
                        value=""
                        checked={selectedSkillIds.length === 0}
                        onChange={() => setSelectedSkillIds([])}
                        className="chat-skill-checkbox"
                      />
                      <span
                        className={`transition-colors text-sm ${selectedSkillIds.length === 0 ? 'text-foreground font-medium' : 'text-secondary-text group-hover:text-foreground'}`}
                      >
                        {localize('通用分析', 'General analysis')}
                      </span>
                    </label>
                    {skills.map((s) => {
                      const checked = selectedSkillIdSet.has(s.id);
                      const disabled = !checked && skillLimitReached;
                      return (
                        <label
                          key={s.id}
                          className={`flex items-center gap-1.5 cursor-pointer group relative mt-0.5 ${disabled ? 'opacity-60 cursor-not-allowed' : ''}`}
                          onMouseEnter={() => setShowSkillDesc(s.id)}
                          onMouseLeave={() => setShowSkillDesc(null)}
                        >
                          <input
                            type="checkbox"
                            name="skills"
                            value={s.id}
                            checked={checked}
                            disabled={disabled}
                            onChange={() => toggleSkillSelection(s.id)}
                            className="chat-skill-checkbox"
                          />
                          <span
                            className={`transition-colors text-sm ${checked ? 'text-foreground font-medium' : 'text-secondary-text group-hover:text-foreground'}`}
                          >
                            {s.name}
                          </span>
                          {showSkillDesc === s.id && s.description && (
                            <div className="skill-desc-tooltip">
                              <p className="skill-title">{s.name}</p>
                              <p>{s.description}</p>
                            </div>
                          )}
                        </label>
                      );
                    })}
                  </div>
                </div>
              )}

              {!authoringActive && <details className="group min-w-0 rounded-lg border border-border bg-background open:col-span-3">
                <summary className="min-h-11 cursor-pointer list-none rounded-lg px-3 py-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary">
                  <span className="flex items-center justify-between gap-2"><span className="truncate font-medium">{localize('专家协作', 'Expert collaboration')}</span><ChevronDown className="h-4 w-4 shrink-0 text-secondary-text transition-transform group-open:rotate-180 motion-reduce:transition-none" aria-hidden="true" /></span>
                  <span className="block break-words text-xs text-secondary-text">{expertChat.selection.expertIds.length} · {expertChat.enabled ? uiLiteral(collaborationChoices.find((choice) => choice.id === expertChat.selection.mode)?.name || expertChat.selection.mode) : localize('普通对话', 'Direct chat')}</span>
                </summary>
                <section aria-label={localize('对话专家设置', 'Conversation expert settings')} className="grid grid-cols-1 items-start gap-3 border-t border-border px-3 py-3 sm:grid-cols-2">
                  <ChoiceList label={localize('选择专家', 'Choose experts')} multiple limit={6}
                    loading={!expertChat.catalog && !expertChat.error} disabled={loading || expertChat.pending}
                    placeholder={localize('不选专家 · 直接对话', 'No experts · direct chat')}
                    items={(expertChat.catalog?.experts || []).filter((expert) => expert.enabled).map((expert) => ({ id: String(expert.id), name: expert.name, description: expert.style }))}
                    selectedIds={expertChat.selection.expertIds.map(String)}
                    onSelect={(id) => expertChat.update({ expertIds: toggleArrayValue(expertChat.selection.expertIds, Number(id)) })} />
                  <ChoiceList label={localize('协作方式', 'Collaboration mode')} items={collaborationChoices}
                    disabled={!expertChat.enabled || loading || expertChat.pending}
                    selectedIds={expertChat.enabled ? [expertChat.selection.mode] : []} placeholder={localize('普通对话', 'Direct chat')}
                    onSelect={(mode) => expertChat.update({ mode })} />
                </section>
              </details>}
              </div>
              {contextCompressionError ? (
                <InlineAlert
                  variant="danger"
                  title={localize('上下文压缩设置未保存', 'Context compression settings were not saved')}
                  message={contextCompressionError}
                  className="rounded-xl px-3 py-2 text-xs shadow-none"
                />
              ) : null}

            {activeStockCode && (
              <div className="flex items-center gap-2">
                <span className="text-xs text-muted-text font-mono">{activeStockCode}</span>
                <Button
                  variant="secondary"
                  size="xsm"
                  isLoading={isWatchlistActioning}
                  onClick={() => void handleToggleWatchlist(activeStockCode)}
                  className="text-[11px]"
                >
                  {stockInWatchlist(activeStockCode) ? localize('从自选删除', 'Remove from watchlist') : localize('加入自选', 'Add to watchlist')}
                </Button>
                {watchlistMessage && (
                  <span className="text-[11px] text-secondary-text animate-in fade-in">{watchlistMessage}</span>
                )}
              </div>
            )}


              {!authoringActive && expertChat.enabled && <button type="button" disabled={loading || expertChat.pending} className="text-xs text-primary hover:underline" onClick={() => expertChat.update({ expertIds: [] })}>{localize('取消专家选择，使用普通对话', 'Clear experts and use direct chat')}</button>}
              {(expertChat.error || (expertChat.enabled && expertChat.runError)) && <div role="alert" className="text-xs text-warning">
                {expertChat.error || expertChat.runError}
                {!expertChat.catalog && <button type="button" onClick={expertChat.retry} className="ml-2 text-primary">{localize('重试目录', 'Retry catalog')}</button>}
              </div>}
              <div className="flex items-end gap-2">
                <textarea
                  aria-label={localize('向投研助理描述任务', 'Describe a task for the research assistant')}
                  value={input}
                  onChange={(e) => setInput(e.target.value)}
                  onKeyDown={handleKeyDown}
                  placeholder={authoringActive ? localize('描述策略目标，或继续修改当前草稿…', 'Describe your strategy or revise the current draft…') : workspaceCopy.placeholder}
                  disabled={loading || expertChat.pending || !agentAvailable}
                  rows={1}
                  className="input-surface input-focus-glow min-h-[46px] max-h-[min(200px,25dvh)] flex-1 resize-none rounded-[10px] border bg-background px-4 py-3 text-sm transition-all focus:outline-none disabled:cursor-not-allowed disabled:opacity-60"
                  style={{ height: 'auto' }}
                  onInput={(e) => {
                    const t = e.target as HTMLTextAreaElement;
                    t.style.height = 'auto';
                    t.style.height = `${Math.min(t.scrollHeight, 200)}px`;
                  }}
                />
                {expertChat.running ? <Button variant="danger-subtle" onClick={() => void expertChat.cancel()}>{localize('停止专家协作', 'Stop expert collaboration')}</Button> : loading && runtimeOwnsStockContext ? (
                  <Button
                    variant="danger-subtle"
                    onClick={stopStream}
                    disabled={stopping}
                    className="flex-shrink-0"
                  >
                    {stopping ? t('chat.stoppingAnalysis') : t('chat.stopAnalysis')}
                  </Button>
                ) : (
                  <Button
                    variant="primary"
                    onClick={() => handleSend()}
                    disabled={!input.trim() || loading || expertChat.pending || (!authoringActive && expertChat.blocked) || !agentAvailable}
                    isLoading={loading || expertChat.pending}
                    className="btn-primary flex-shrink-0"
                  >
                    {localize('发送', 'Send')}
                  </Button>
                )}
              </div>
            </div>
          </div>
        </div>
        </div>

      </div>
    </div>
  );
};

export default ChatPage;
