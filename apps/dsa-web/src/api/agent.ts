import apiClient from './index';
import { API_BASE_URL } from '../utils/constants';
import { createApiError, isApiRequestError, parseApiError } from './error';
import { toCamelCase } from './utils';
import type { AgentBackendStatusResponse } from '../types/systemConfig';
import type { AgentCapabilityBindings } from '../types/capabilities';

export interface ChatStreamOptions {
  signal?: AbortSignal;
}

export function isAbortError(error: unknown): boolean {
  return typeof error === 'object'
    && error !== null
    && 'name' in error
    && error.name === 'AbortError';
}

export interface ChatRequest {
  message: string;
  skills?: string[];
  capabilities?: AgentCapabilityBindings;
}

export interface ChatStreamRequest extends ChatRequest {
  automatic_review?:
    | { focus: ReviewFocus; codex_model?: string; claude_code?: never }
    | { focus: ReviewFocus; claude_code: true; codex_model?: never };
  model?: string;
  session_id?: string;
  request_id?: string;
  context?: unknown;
}

export interface CancelChatStreamResponse {
  accepted: boolean;
  request_id: string;
}

export interface ChatResponse {
  success: boolean;
  content: string;
  session_id: string;
  error?: string;
}

export interface AgentStatusResponse extends AgentBackendStatusResponse {
  accountType?: 'chatgpt' | 'apiKey' | 'none' | 'unknown';
  route?: 'chatgpt_subscription' | 'api_key' | 'custom' | 'unknown';
  isolationVerified?: boolean;
  modelCount?: number;
}

export type ReviewFocus = 'evidence' | 'counterexample' | 'risk';
export type ReviewTarget = 'codex_app_server' | 'manual' | 'claude_code_export' | 'workbuddy_export';

interface ReviewClient {
  detected: boolean;
  version?: string | null;
  error_code: string;
}

interface ClaudeHandshake {
  verified: boolean;
  credential: 'none' | 'auth_token' | 'api_key' | 'claude_ai' | 'other';
  plan_verified: boolean;
  extra_usage_disabled: boolean;
  usage_command: boolean;
}

export type ReviewConnection = ReviewClient & {
  available: boolean;
  login: 'unknown' | 'none' | 'oauth' | 'api_key' | 'auth_token' | 'other';
  isolated_login: 'unknown' | 'none' | 'oauth' | 'api_key' | 'auth_token' | 'other';
  subscription_verified: boolean;
  metering_locked: boolean;
  isolation_verified: boolean;
} & ({
  target: 'claude_code';
  may_check_usage?: boolean;
  native_credential?: 'none' | 'api_key' | 'claude_ai' | 'other';
  usage_verified?: boolean;
  handshake?: ClaudeHandshake;
  isolated_handshake?: ClaudeHandshake;
} | {
  target: 'workbuddy';
  clients?: (ReviewClient & { edition: 'cn' | 'global' })[];
  offline_protocol?: Partial<Record<'cn' | 'global', 'initialized' | 'unsupported' | 'untrusted' | 'timeout' | 'failed'>>;
});

export interface AutomaticOutcome {
  target: ReviewConnection['target'] | 'codex_auto';
  state: AgentReview['state'];
  error_code: string | null;
}

export interface AgentReview {
  request_id: string;
  target: ReviewTarget | AutomaticOutcome['target'];
  state: 'running' | 'cancelled' | 'awaiting_import' | 'completed' | 'failed' | 'unknown' | 'blocked';
  evidence: string;
  fingerprint: string;
  created_at: string;
  receipt?: { opinion?: string; origin?: string; model?: string; error_code?: string | null; focus?: ReviewFocus;
    connection?: ReviewConnection; submitted?: boolean | null; extra_usage_disabled?: boolean;
    requested_model?: string | null; model_source?: string; tool_count?: number; isolation_verified?: boolean; route?: string;
    primary_model?: string; account_type?: string; identity_verified?: boolean };
}

export interface AgentModel {
  deploymentId: string;
  model: string;
  provider: string;
  isPrimary: boolean;
}

export interface SkillInfo {
  id: string;
  name: string;
  description: string;
}

export interface SkillsResponse {
  skills: SkillInfo[];
  default_skill_id: string;
}

export interface ChatSessionItem {
  session_id: string;
  title: string;
  message_count: number;
  created_at: string | null;
  last_active: string | null;
}

export interface ChatSessionMessage {
  automatic_reviews?: AutomaticOutcome[];
  id: string;
  role: 'user' | 'assistant';
  content: string;
  created_at: string | null;
  receipt?: {
    backend: 'codex_app_server'; route: 'chatgpt_subscription'; isolation_verified: true;
    requested_model: string | null; model: string; model_source: 'turn' | 'thread'; tool_count: number;
  };
}

export interface ChatSessionDetail {
  session_id: string;
  messages: ChatSessionMessage[];
  session_state: {
    selected_skill_ids: string[] | null;
  };
}

export const agentApi = {
  async chat(payload: ChatRequest): Promise<ChatResponse> {
    const response = await apiClient.post<ChatResponse>('/api/v1/agent/chat', payload, {
      timeout: 120000,
    });
    return response.data;
  },
  async getSkills(): Promise<SkillsResponse> {
    const response = await apiClient.get<SkillsResponse>('/api/v1/agent/skills');
    return response.data;
  },
  async getStatus(refresh = false): Promise<AgentStatusResponse> {
    const response = await apiClient.get<Record<string, unknown>>(refresh ? '/api/v1/agent/status?refresh=true' : '/api/v1/agent/status');
    return toCamelCase<AgentStatusResponse>(response.data);
  },
  async reviewConnections(): Promise<ReviewConnection[]> {
    return (await apiClient.get<ReviewConnection[]>('/api/v1/agent/reviews/connections', { timeout: 45000 })).data;
  },

  async checkReviewSubscriptions(): Promise<ReviewConnection[]> {
    return (await apiClient.post<ReviewConnection[]>('/api/v1/agent/reviews/subscriptions/check', {}, { timeout: 90000 })).data;
  },
  async listReviews(sessionId: string, messageId: string): Promise<AgentReview[]> {
    return (await apiClient.get<AgentReview[]>('/api/v1/agent/reviews', {
      params: { session_id: sessionId, message_id: messageId },
    })).data;
  },
  async requestReview(payload: { request_id: string; message_id: number; session_id: string;
    target: ReviewTarget; evidence: string; model?: string; focus?: ReviewFocus }): Promise<AgentReview> {
    return (await apiClient.post<AgentReview>('/api/v1/agent/reviews', payload, { timeout: 90000 })).data;
  },
  async cancelReview(id: string): Promise<AgentReview> {
    return (await apiClient.post<AgentReview>('/api/v1/agent/reviews/' + encodeURIComponent(id) + '/cancel')).data;
  },
  async importReview(payload: { request_id: string; fingerprint: string; opinion: string }): Promise<AgentReview> {
    return (await apiClient.post<AgentReview>('/api/v1/agent/reviews/' + payload.request_id + '/receipt', payload)).data;
  },
  async getModels(): Promise<AgentModel[]> {
    const { data } = await apiClient.get('/api/v1/agent/models');
    return toCamelCase<{ models: AgentModel[] }>(data).models;
  },
  async getChatSessions(limit = 50): Promise<ChatSessionItem[]> {
    const response = await apiClient.get<{ sessions: ChatSessionItem[] }>('/api/v1/agent/chat/sessions', { params: { limit } });
    return response.data.sessions;
  },
  async getChatSessionMessages(sessionId: string): Promise<ChatSessionDetail> {
    const response = await apiClient.get<ChatSessionDetail>(`/api/v1/agent/chat/sessions/${sessionId}`);
    return response.data;
  },
  async deleteChatSession(sessionId: string): Promise<void> {
    await apiClient.delete(`/api/v1/agent/chat/sessions/${sessionId}`);
  },
  async sendChat(content: string): Promise<{ success: boolean }> {
    const response = await apiClient.post<{
      success: boolean;
      error?: string;
      message?: string;
    }>('/api/v1/agent/chat/send', { content });
    const data = response.data;
    if (data.success === false) {
      throw new Error(data.message || '发送失败');
    }
    return { success: true };
  },
  async chatStream(
    payload: ChatStreamRequest,
    options?: ChatStreamOptions,
  ): Promise<Response> {
    const base = API_BASE_URL || '';
    const url = `${base}/api/v1/agent/chat/stream`;
    try {
      const response = await fetch(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
        credentials: 'include',
        signal: options?.signal,
      });

      if (response.ok) {
        return response;
      }

      const contentType = response.headers.get('content-type') || '';
      let responseData: unknown = null;
      if (contentType.includes('application/json')) {
        responseData = await response.json().catch(() => null);
      } else {
        responseData = await response.text().catch(() => null);
      }

      const parsed = parseApiError({
        response: {
          status: response.status,
          statusText: response.statusText,
          data: responseData,
        },
      });
      throw createApiError(parsed, {
        response: {
          status: response.status,
          statusText: response.statusText,
          data: responseData,
        },
      });
    } catch (error: unknown) {
      if (isApiRequestError(error)) {
        throw error;
      }
      if (isAbortError(error)) {
        throw error;
      }

      const parsed = parseApiError(error);
      throw createApiError(parsed, { cause: error });
    }
  },
  async cancelChatStream(requestId: string): Promise<CancelChatStreamResponse> {
    const response = await apiClient.post<CancelChatStreamResponse>(
      `/api/v1/agent/chat/stream/${encodeURIComponent(requestId)}/cancel`,
    );
    return response.data;
  },
};
