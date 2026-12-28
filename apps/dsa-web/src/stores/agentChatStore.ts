import { create } from 'zustand';
import { agentApi, isAbortError } from '../api/agent';
import type { ChatSessionItem, ChatSessionMessage, ChatStreamRequest } from '../api/agent';
import {
  createParsedApiError,
  getParsedApiError,
  isApiRequestError,
  isParsedApiError,
  type ParsedApiError,
} from '../api/error';
import { generateUUID } from '../utils/uuid';

const STORAGE_KEY_SESSION = 'dsa_chat_session_id';
const PRIMARY_AGENT_ROUTE = '/overview';

export interface ProgressStep {
  automatic_reviews?: ChatSessionMessage['automatic_reviews'];
  review_check_failed?: boolean;
  assistant_message_id?: string;
  requested_model?: string;
  model_source?: 'thread' | 'turn' | 'reroute' | 'unknown';
  model?: string;
  route?: string;
  isolation_verified?: boolean;
  type: string;
  step?: number;
  stage?: string;
  tool?: string;
  display_name?: string;
  status?: string;
  success?: boolean;
  duration?: number;
  elapsed?: number;
  timeout?: number;
  remaining?: number;
  minimum?: number;
  reason?: string;
  message?: string;
  content?: string;
  meta?: Record<string, unknown>;
  backend?: string;
  error_code?: string;
  request_id?: string;
  session_id?: string;
}

export interface Message {
  automaticReviews?: ChatSessionMessage['automatic_reviews'];
  reviewCheckFailed?: boolean;
  id: string;
  role: 'user' | 'assistant';
  content: string;
  skills?: string[];
  skill?: string;
  skillNames?: string[];
  skillName?: string;
  thinkingSteps?: ProgressStep[];
  requestedModel?: string;
  modelSource?: ProgressStep['model_source'];
  model?: string;
  route?: string;
  isolationVerified?: boolean;
  backend?: string;
}

function restoreMessage({ id, role, content, receipt, automatic_reviews }: ChatSessionMessage): Message {
  const message = { id, role, content };
  if (role !== 'assistant' || !receipt) return message;
  return {
    ...message, backend: receipt.backend, requestedModel: receipt.requested_model ?? undefined,
    model: receipt.model, modelSource: receipt.model_source, route: receipt.route,
    isolationVerified: receipt.isolation_verified,
    automaticReviews: automatic_reviews,
  };
}

export interface StreamMeta {
  skillNames?: string[];
  skillName?: string;
  onAccepted?: (event: StreamAcceptedEvent) => void;
}

export interface StreamAcceptedEvent {
  type: 'accepted';
  backend: 'litellm' | 'codex_app_server' | 'external_runtime';
  request_id: string;
  session_id: string;
}

type StreamTerminalStatus = 'cancelled' | 'timeout' | null;

type StreamFailureEvent = {
  type: string;
  success?: boolean;
  content?: string;
  error?: unknown;
  message?: unknown;
  backend?: string;
  error_code?: string;
};

function streamFailureFallback(event: StreamFailureEvent, defaultMessage: string): string {
  if (event.backend === 'external_runtime') {
    return '主 Agent 暂时无法完成本次任务，请查看 Agent 设置中的连接状态。';
  }
  return event.backend === 'codex_app_server'
    ? 'Codex Agent 暂时无法完成本次问股，请查看 Agent 设置中的运行状态。'
    : defaultMessage;
}

function getFirstMeaningfulStreamError(...candidates: Array<unknown>): unknown {
  for (const candidate of candidates) {
    if (typeof candidate === 'string') {
      if (candidate.trim() !== '') {
        return candidate;
      }
      continue;
    }

    if (candidate != null) {
      return candidate;
    }
  }

  return undefined;
}

function getStreamFailureError(
  event: StreamFailureEvent,
  fallbackMessage: string,
): ParsedApiError {
  return getParsedApiError(
    getFirstMeaningfulStreamError(
      event.error,
      event.message,
      event.content,
      fallbackMessage,
    ),
  );
}

interface AgentChatState {
  messages: Message[];
  selectedSkillIds: string[] | null;
  loading: boolean;
  progressSteps: ProgressStep[];
  sessionId: string;
  sessions: ChatSessionItem[];
  sessionsLoading: boolean;
  chatError: ParsedApiError | null;
  currentRoute: string;
  completionBadge: boolean;
  hasInitialLoad: boolean;
  abortController: AbortController | null;
  activeRequestId: string | null;
  serverCancellation: boolean;
  stopping: boolean;
  terminalStatus: StreamTerminalStatus;
  stopError: boolean;
}

interface AgentChatActions {
  setSelectedSkillIds: (skillIds: string[]) => void;
  setCurrentRoute: (path: string) => void;
  clearCompletionBadge: () => void;
  loadSessions: () => Promise<void>;
  refreshMessages: () => Promise<void>;
  loadInitialSession: () => Promise<void>;
  switchSession: (targetSessionId: string) => Promise<void>;
  startNewChat: (sessionId?: string) => void;
  stopStream: () => Promise<void>;
  startStream: (payload: ChatStreamRequest, meta?: StreamMeta) => Promise<void>;
}

const getInitialSessionId = (): string =>
  typeof localStorage !== 'undefined'
    ? localStorage.getItem(STORAGE_KEY_SESSION) || generateUUID()
    : generateUUID();

export const useAgentChatStore = create<AgentChatState & AgentChatActions>((set, get) => {
  // Keep request ordering outside resettable identity state.
  let sessionListRevision = 0;
  let conversationRevision = 0;
  // History restores messages independently of a newer explicit Skill choice.
  let skillSelectionRevision = 0;
  const captureConversationRead = () => {
    const { sessionId, messages } = get();
    const revision = conversationRevision;
    return (checkProgress = true) => {
      const current = get();
      return revision === conversationRevision && current.sessionId === sessionId
        && (!checkProgress || (current.messages === messages && !current.loading));
    };
  };
  const deliverServerCancellation = async (requestId: string): Promise<void> => {
    try {
      await agentApi.cancelChatStream(requestId);
    } catch {
      const current = get();
      if (current.activeRequestId === requestId && current.loading) {
        set({ stopping: false, stopError: true });
      }
    }
  };

  return {
  messages: [],
  selectedSkillIds: null,
  loading: false,
  progressSteps: [],
  sessionId: getInitialSessionId(),
  sessions: [],
  sessionsLoading: false,
  chatError: null,
  currentRoute: '',
  completionBadge: false,
  hasInitialLoad: false,
  abortController: null,
  activeRequestId: null,
  serverCancellation: false,
  stopping: false,
  terminalStatus: null,
  stopError: false,

  setSelectedSkillIds: (skillIds) => {
    skillSelectionRevision += 1;
    set({ selectedSkillIds: skillIds });
  },

  setCurrentRoute: (path) => set({ currentRoute: path }),

  clearCompletionBadge: () => set({ completionBadge: false }),

  loadSessions: async () => {
    const ownsRead = captureConversationRead();
    const revision = ++sessionListRevision;
    set({ sessionsLoading: true });
    try {
      const sessions = await agentApi.getChatSessions();
      if (ownsRead() && revision === sessionListRevision) set({ sessions });
    } catch {
      // Ignore load errors
    } finally {
      if (ownsRead(false) && revision === sessionListRevision) set({ sessionsLoading: false });
    }
  },

  loadInitialSession: async () => {
    const { hasInitialLoad } = get();
    if (hasInitialLoad) return;
    const ownsRead = captureConversationRead();
    const selectionRevision = skillSelectionRevision;
    const revision = ++sessionListRevision;
    set({ hasInitialLoad: true, sessionsLoading: true });

    try {
      const sessionList = await agentApi.getChatSessions();
      if (!ownsRead()) return;
      if (revision === sessionListRevision) set({ sessions: sessionList });

      const savedId = localStorage.getItem(STORAGE_KEY_SESSION);
      if (savedId) {
        const sessionExists = sessionList.some((s) => s.session_id === savedId);
        if (sessionExists) {
          const detail = await agentApi.getChatSessionMessages(savedId);
          if (!ownsRead()) return;
          if (detail.messages.length > 0) {
            set({
              messages: detail.messages.map(restoreMessage),
              ...(selectionRevision === skillSelectionRevision
                ? { selectedSkillIds: detail.session_state.selected_skill_ids } : {}),
            });
          }
        } else {
          const selectedSkillIds = get().selectedSkillIds;
          get().startNewChat();
          if (selectionRevision !== skillSelectionRevision) set({ selectedSkillIds });
        }
      } else {
        localStorage.setItem(STORAGE_KEY_SESSION, get().sessionId);
      }
    } catch {
      // Ignore
    } finally {
      if (ownsRead(false) && revision === sessionListRevision) set({ sessionsLoading: false });
    }
  },

  refreshMessages: async () => {
    const { sessionId, loading } = get();
    if (loading) return;
    const ownsRead = captureConversationRead();
    try {
      const detail = await agentApi.getChatSessionMessages(sessionId);
      if (!ownsRead()) return;
      set({ messages: detail.messages.map(restoreMessage) });
      localStorage.setItem(STORAGE_KEY_SESSION, sessionId);
      await get().loadSessions();
    } catch (error) {
      if (ownsRead()) set({ chatError: getParsedApiError(error) });
    }
  },

  switchSession: async (targetSessionId) => {
    const { sessionId, messages, abortController } = get();
    if (targetSessionId === sessionId && messages.length > 0) return;

    conversationRevision += 1;
    abortController?.abort();
    set({
      messages: [],
      selectedSkillIds: null,
      sessionId: targetSessionId,
      loading: false,
      sessionsLoading: false,
      progressSteps: [],
      chatError: null,
      abortController: null,
      activeRequestId: null,
      serverCancellation: false,
      stopping: false,
      terminalStatus: null,
      stopError: false,
    });
    localStorage.setItem(STORAGE_KEY_SESSION, targetSessionId);
    const ownsRead = captureConversationRead();
    const selectionRevision = skillSelectionRevision;

    try {
      const detail = await agentApi.getChatSessionMessages(targetSessionId);
      if (!ownsRead()) {
        return;
      }
      set({
        messages: detail.messages.map(restoreMessage),
        ...(selectionRevision === skillSelectionRevision
          ? { selectedSkillIds: detail.session_state.selected_skill_ids } : {}),
      });
    } catch {
      // Ignore
    }
  },

  startNewChat: (sessionId) => {
    conversationRevision += 1;
    // Abort any in-flight stream so the old request does not keep running
    get().abortController?.abort();
    const newId = sessionId ?? generateUUID();
    set({
      sessionId: newId,
      messages: [],
      selectedSkillIds: null,
      loading: false,
      sessionsLoading: false,
      progressSteps: [],
      chatError: null,
      abortController: null,
      activeRequestId: null,
      serverCancellation: false,
      stopping: false,
      terminalStatus: null,
      stopError: false,
    });
    localStorage.setItem(STORAGE_KEY_SESSION, newId);
  },

  stopStream: async () => {
    const state = get();
    if (!state.loading || state.stopping) return;
    if (!state.serverCancellation || !state.activeRequestId) {
      state.abortController?.abort();
      return;
    }

    set({ stopping: true, stopError: false });
    await deliverServerCancellation(state.activeRequestId);
  },

  startStream: async (payload, meta) => {
    if (get().loading) return;
    conversationRevision += 1;
    const { abortController: prevAc, sessionId: storeSessionId } = get();
    prevAc?.abort();

    const ac = new AbortController();
    const requestId = payload.request_id || generateUUID();
    set({
      abortController: ac,
      activeRequestId: requestId,
      serverCancellation: false,
      stopping: false,
      terminalStatus: null,
      stopError: false,
      sessionsLoading: false,
    });

    const streamSessionId = payload.session_id || storeSessionId;
    const ownsStream = () => {
      const state = get();
      return state.abortController === ac
        && state.activeRequestId === requestId
        && state.sessionId === streamSessionId;
    };
    const skillNames = meta?.skillNames?.length
      ? meta.skillNames
      : [meta?.skillName ?? '通用'];
    const skillName = skillNames.join('、');

    const userMessage: Message = {
      id: Date.now().toString(),
      role: 'user',
      content: payload.message,
      skills: payload.skills,
      skill: payload.skills?.[0],
      skillNames,
      skillName,
    };

    set({
      loading: true,
      progressSteps: [],
      chatError: null,
    });

    // A preflight has no SSE connection yet. Signal the registered request too
    // in case the server sees the HTTP disconnect late. A 404 is possible if
    // the disconnect already cleaned it up or the request never arrived.
    const cancelPreflight = () => {
      void agentApi.cancelChatStream(requestId).catch(() => {});
    };
    if (payload.automatic_review?.claude_code) {
      ac.signal.addEventListener('abort', cancelPreflight, { once: true });
    }
    try {
      const response = await agentApi.chatStream(
        { ...payload, session_id: streamSessionId, request_id: requestId },
        { signal: ac.signal },
      );
      ac.signal.removeEventListener('abort', cancelPreflight);
      const reader = response.body!.getReader();
      const decoder = new TextDecoder();
      let buf = '';
      let finalContent: string | null = null;
      let finalBackend: string | undefined;
      let receipt: Partial<Message> = {};
      let receivedDoneEvent = false;
      let acceptedEvent: StreamAcceptedEvent | null = null;
      const currentProgressSteps: ProgressStep[] = [];
      const protocolError = (message: string) => createParsedApiError({
        title: '请求未被接受',
        message: 'Agent 没有确认接收本次问题，请保留当前内容后重试。',
        rawMessage: message,
        category: 'upstream_network',
      });
      const processLine = (line: string) => {
        if (!line.startsWith('data: ') || !ownsStream() || ac.signal.aborted) return;

        const event = JSON.parse(line.slice(6)) as ProgressStep;
        if (event.type === 'accepted') {
          if (acceptedEvent) {
            throw protocolError('Agent stream emitted accepted more than once.');
          }
          if (
            (event.backend !== 'litellm' && event.backend !== 'codex_app_server' && event.backend !== 'external_runtime')
            || event.request_id !== requestId
            || event.session_id !== streamSessionId
          ) {
            throw protocolError('Agent stream emitted an invalid accepted event.');
          }
          acceptedEvent = event as StreamAcceptedEvent;
          finalBackend = acceptedEvent.backend;
          set((s) => ({
            messages: [...s.messages, { ...userMessage, backend: acceptedEvent!.backend }],
            serverCancellation: acceptedEvent!.backend === 'codex_app_server' || acceptedEvent!.backend === 'external_runtime',
            sessions: s.sessions.some((x) => x.session_id === streamSessionId)
              ? s.sessions
              : [
                  {
                    session_id: streamSessionId,
                    title: payload.message.slice(0, 60),
                    message_count: 1,
                    created_at: new Date().toISOString(),
                    last_active: new Date().toISOString(),
                  },
                  ...s.sessions,
                ],
          }));
          meta?.onAccepted?.(acceptedEvent);
          return;
        }
        if (!acceptedEvent) {
          throw protocolError(`Agent stream emitted ${event.type || 'an unknown event'} before accepted.`);
        }
        if (event.type === 'done') {
          set({ stopError: false });
          receivedDoneEvent = true;
          const doneEvent = event as unknown as StreamFailureEvent;
          if (doneEvent.error_code === 'cancelled') {
            set({ terminalStatus: 'cancelled' });
            return;
          }
          if (doneEvent.error_code === 'timeout') {
            set({ terminalStatus: 'timeout' });
            return;
          }
          if (doneEvent.success === false) {
            throw getStreamFailureError(
              doneEvent,
              streamFailureFallback(doneEvent, '大模型调用出错，请检查 API Key 配置'),
            );
          }
          if (finalBackend === 'codex_app_server') {
            receipt = {
              requestedModel: event.requested_model, model: event.model, modelSource: event.model_source,
              route: event.route, isolationVerified: event.isolation_verified,
              automaticReviews: event.automatic_reviews, reviewCheckFailed: event.review_check_failed,
            };
          }
          if (event.assistant_message_id) receipt.id = event.assistant_message_id;
          finalContent = doneEvent.content ?? '';
          return;
        }

        if (event.type === 'error') {
          set({ stopError: false });
          const failureEvent = event as unknown as StreamFailureEvent;
          throw getStreamFailureError(
            failureEvent,
            streamFailureFallback(failureEvent, '分析出错'),
          );
        }

        currentProgressSteps.push(event);
        set((s) => ({ progressSteps: [...s.progressSteps, event] }));
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const lines = buf.split('\n');
        buf = lines.pop() ?? '';

        for (const line of lines) {
          try {
            processLine(line);
          } catch (parseErr: unknown) {
            if (isParsedApiError(parseErr) || isApiRequestError(parseErr)) {
              throw parseErr;
            }
          }
        }
      }

      if (buf.trim().startsWith('data: ')) {
        try {
          processLine(buf.trim());
        } catch (parseErr: unknown) {
          if (isParsedApiError(parseErr) || isApiRequestError(parseErr)) {
            throw parseErr;
          }
        }
      }

      if (!acceptedEvent && !ac.signal.aborted) {
        throw protocolError('Agent stream ended before accepted.');
      }

      if (!receivedDoneEvent && !ac.signal.aborted) {
        throw createParsedApiError({
          title: '回复未完整返回',
          message: 'Agent 流式响应在完成前中断，请重试。',
          rawMessage: 'Agent stream ended before a done event was received.',
          category: 'upstream_network',
        });
      }

      const { currentRoute } = get();
      const shouldAppend = ownsStream() && !ac.signal.aborted && finalContent !== null;

      if (shouldAppend) {
        set((s) => ({
          messages: [
            ...s.messages,
            {
              id: (Date.now() + 1).toString(),
              role: 'assistant',
              content: finalContent || '（无内容）',
              skills: payload.skills,
              skill: payload.skills?.[0],
              skillNames,
              skillName,
              thinkingSteps: [...currentProgressSteps],
              backend: finalBackend,
              ...receipt,
            },
          ],
        }));
      }

      if (ownsStream() && !ac.signal.aborted && currentRoute !== PRIMARY_AGENT_ROUTE) {
        set({ completionBadge: true });
      }
    } catch (error: unknown) {
      if (isAbortError(error) || !ownsStream() || ac.signal.aborted) {
        // Aborted or superseded requests must not affect the active chat.
      } else {
        set({ chatError: getParsedApiError(error) });
        const { currentRoute } = get();
        if (currentRoute !== PRIMARY_AGENT_ROUTE) {
          set({ completionBadge: true });
        }
      }
    } finally {
      ac.signal.removeEventListener('abort', cancelPreflight);
      if (ownsStream()) {
        set({
          loading: false,
          progressSteps: [],
          abortController: null,
          activeRequestId: null,
          serverCancellation: false,
          stopping: false,
        });
        await get().loadSessions();
      }
    }
  },
  };
});
