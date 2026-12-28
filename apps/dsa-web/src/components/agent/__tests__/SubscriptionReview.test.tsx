import { act, fireEvent, render, screen } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import apiClient from '../../../api';
import { agentApi, type AgentReview, type ReviewConnection } from '../../../api/agent';
import { UI_LANGUAGE_STORAGE_KEY } from '../../../utils/uiLanguage';
import { ChatReview } from '../ChatReview';
import { BlockReason, ConnectionStatus, ReviewOutcomes, SubscriptionReview } from '../SubscriptionReview';

function Picker() {
  const [value, setValue] = useState('off');
  return <SubscriptionReview value={value} onChange={setValue} disabled={false} models={[]} />;
}

const claude: ReviewConnection = {
  target: 'claude_code', version: '2.1.357', detected: true, available: false,
  login: 'oauth', isolated_login: 'oauth', subscription_verified: true,
  metering_locked: false, isolation_verified: false, may_check_usage: true,
  error_code: 'metering_unverified',
  handshake: { verified: true, credential: 'claude_ai', plan_verified: true, extra_usage_disabled: false, usage_command: true },
};

const review: AgentReview = {
  request_id: 'review-1', target: 'claude_code', state: 'completed', created_at: '2026-01-02T00:00:00Z',
  evidence: 'abc', fingerprint: 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad', receipt: {
    focus: 'counterexample', origin: 'claude_code', route: 'claude_subscription', tool_count: 0, primary_model: 'gpt-main',
    isolation_verified: true, submitted: true, extra_usage_disabled: true, model: 'claude-sonnet-0-0', opinion: '复核结果',
  },
};

beforeEach(() => {
  localStorage.setItem(UI_LANGUAGE_STORAGE_KEY, 'zh');
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.removeItem(UI_LANGUAGE_STORAGE_KEY);
});

describe('subscription review checks', () => {
  it('reports both WorkBuddy transports separately without implying permission to spend', () => {
    const blocked = { detected: true, error_code: 'billing_status_unavailable' };
    const row: ReviewConnection = {
      ...blocked, target: 'workbuddy', available: false, login: 'unknown', isolated_login: 'unknown',
      subscription_verified: false, metering_locked: false, isolation_verified: false,
      clients: [{ ...blocked, edition: 'cn', version: '5.14.1' }, { ...blocked, edition: 'global', version: '5.12.5' }],
      offline_protocol: { cn: 'initialized', global: 'timeout' },
    };
    render(<ConnectionStatus row={row} />);
    expect(screen.getByText('WorkBuddy 5.14.1').parentElement).toHaveTextContent('离线握手成功');
    expect(screen.getByText('WorkBuddy AI 5.12.5').parentElement).toHaveTextContent('未能验证');
    expect(screen.getAllByText(/客户端未提供可核验的订阅计费状态/)).toHaveLength(2);
    expect(screen.queryByText(/套餐有余量/)).not.toBeInTheDocument();
  });

  it('uses the local diagnostic timeout without sending a prompt', async () => {
    const get = vi.spyOn(apiClient, 'get').mockResolvedValue({ data: [claude] });
    expect(await agentApi.reviewConnections()).toEqual([claude]);
    expect(get).toHaveBeenCalledWith('/api/v1/agent/reviews/connections', { timeout: 45000 });
  });

  it('sends only an empty object for an explicit recheck and invalidates the old choice', async () => {
    vi.spyOn(agentApi, 'reviewConnections').mockResolvedValue([claude]);
    const post = vi.spyOn(apiClient, 'post').mockResolvedValue({ data: [
      { ...claude, error_code: 'quota_exhausted', usage_verified: false, may_check_usage: false },
    ] });
    render(<Picker />);
    fireEvent.change(screen.getByLabelText('本轮协作'), { target: { value: 'check' } });
    await screen.findByText('Claude Code 2.1.357');
    const choice = screen.getByRole('option', { name: '仅 Claude Code 订阅复核一次' });
    expect(choice).toBeEnabled();
    expect(post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '重新核验订阅' }));
    await screen.findByText(/订阅额度已用尽/);
    expect(choice).toBeDisabled();
    expect(post).toHaveBeenCalledTimes(1);
    expect(post).toHaveBeenCalledWith('/api/v1/agent/reviews/subscriptions/check', {}, { timeout: 90000 });
  });

  it('preserves the preflight denial and does not retry a primary without review', async () => {
    const message = '未能确认 Claude Code 的套餐、额度或额外用量状态，未调用主模型。';
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({
      detail: { error: 'claude_subscription_unavailable', message },
    }), { status: 409, headers: { 'Content-Type': 'application/json' } }));
    vi.stubGlobal('fetch', fetch);
    await expect(agentApi.chatStream({
      message: '示例', automatic_review: { focus: 'counterexample', claude_code: true },
    })).rejects.toMatchObject({ parsedError: { status: 409, message } });
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it('ignores a stale positive check after switching off and checking again', async () => {
    let resolve!: (value: ReviewConnection[]) => void;
    const pending = new Promise<ReviewConnection[]>(done => { resolve = done; });
    vi.spyOn(agentApi, 'reviewConnections').mockReturnValueOnce(pending).mockRejectedValueOnce(new Error('offline'));
    render(<Picker />);
    const select = screen.getByLabelText('本轮协作');
    for (const value of ['check', 'off', 'check']) fireEvent.change(select, { target: { value } });
    await screen.findByText(/客户端状态未知/);
    await act(async () => resolve([claude]));
    expect(screen.getByRole('option', { name: '仅 Claude Code 订阅复核一次' })).toBeDisabled();
    expect(screen.queryByText(/已确认隔离登录/)).not.toBeInTheDocument();
  });

  it('does not grant a turn from an older diagnostic that lacks the usage check flag', async () => {
    vi.spyOn(agentApi, 'reviewConnections').mockResolvedValue([{ ...claude, may_check_usage: undefined, available: true }]);
    render(<Picker />);
    fireEvent.change(screen.getByLabelText('本轮协作'), { target: { value: 'check' } });
    await screen.findByText('Claude Code 2.1.357');
    expect(screen.getByRole('option', { name: '仅 Claude Code 订阅复核一次' })).toBeDisabled();
  });

  it('explains why a locally detected key vetoes review without printing account details', () => {
    const { container } = render(<ConnectionStatus row={{
      ...claude, native_credential: 'api_key', error_code: 'api_key_detected', may_check_usage: false,
    }} />);
    expect(container).toHaveTextContent('本机登录检测到 API 密钥，已停用订阅复核');
    expect(container).not.toHaveTextContent('已确认隔离登录');
  });

  it.each([
    ['unsupported_version', 'Claude Code 版本过旧，订阅核验需要 2.1.295 或更高版本'],
    ['auth_token_detected', '检测到认证令牌'],
    ['claude_login_unverified', '无法确认 Claude 订阅登录'],
    ['usage_unavailable', '无法核实套餐额度'],
    ['extra_usage_enabled', '已开启额外用量'],
    ['quota_exhausted', '订阅额度已用尽'],
    ['check_only', '仅检查状态'],
  ])('describes %s without implying that a primary was blocked', (code, expected) => {
    const { container } = render(<BlockReason code={code} />);
    expect(container).toHaveTextContent(expected);
    expect(container).not.toHaveTextContent('不消耗主答额度');
  });
});

describe('Claude review receipts', () => {
  async function open(record: AgentReview) {
    vi.spyOn(agentApi, 'listReviews').mockResolvedValue([record]);
    render(<ChatReview sessionId="session" messageId="3" content="abc" model="gpt-main" models={[]} status={null} />);
    fireEvent.click(screen.getByRole('button', { name: '第二意见' }));
    return screen.findByRole('article');
  }

  it('attributes a verified Claude result to the correct client and model in summary and history', async () => {
    render(<ReviewOutcomes rows={[{ target: 'claude_code', state: 'completed', error_code: null }]} />);
    expect(screen.getByTestId('automatic-reviews')).toHaveTextContent('Claude Code · 已复核');
    const article = await open(review);
    expect(article).toHaveTextContent('Claude Code · claude-sonnet-0-0');
    expect(article).toHaveTextContent('订阅通道 · 无工具调用 · 额外用量已关闭');
    expect(article).toHaveTextContent('复核结果');
    expect(article).not.toHaveTextContent('Codex');
  });

  it.each([
    ['unknown', null, 'unverified_review', '可能已消耗额度'],
    ['failed', null, 'probe_timeout', '可能已消耗额度'],
    ['failed', false, 'quota_exhausted', '订阅额度已用尽'],
  ] as const)('does not retry or show an unverified opinion for %s with submitted=%s', async (state, submitted, error_code, reason) => {
    const request = vi.spyOn(agentApi, 'requestReview').mockRejectedValue(new Error('unexpected retry'));
    const article = await open({ ...review, state, receipt: { ...review.receipt, submitted, error_code } });
    expect(article).toHaveTextContent('Claude Code');
    expect(article).toHaveTextContent(reason);
    expect(article).toHaveTextContent('未自动重试');
    expect(article).not.toHaveTextContent('Codex');
    expect(article).not.toHaveTextContent('复核结果');
    if (submitted === null) expect(article).not.toHaveTextContent('未发送正文');
    fireEvent.click(screen.getByRole('button', { name: '刷新记录' }));
    await act(async () => {});
    expect(request).not.toHaveBeenCalled();
  });

  it('rejects mismatched Claude receipts without presenting opinions or Codex labels', async () => {
    const article = await open({ ...review, receipt: { ...review.receipt, route: 'chatgpt_subscription' } });
    expect(article).toHaveTextContent('复核回执未通过核验');
    expect(article).not.toHaveTextContent('复核结果');
    expect(article).not.toHaveTextContent('Codex');
  });

  it.each([
    { submitted: undefined }, { submitted: null }, { extra_usage_disabled: undefined },
    { extra_usage_disabled: false }, { primary_model: 'gpt-other' }, { origin: 'codex_app_server' },
    { model: 'gpt-5' }, { tool_count: 1 }, { opinion: 'a b c' }, { isolation_verified: false },
  ])('discards a completed Claude opinion with invalid fields %o', async fields => {
    const article = await open({ ...review, receipt: { ...review.receipt, ...fields } });
    expect(article).toHaveTextContent('复核回执未通过核验');
    expect(article).not.toHaveTextContent('复核结果');
    expect(article).not.toHaveTextContent('订阅通道');
  });

  it('checks the evidence fingerprint before showing an opinion', async () => {
    const digest = vi.fn().mockResolvedValue(new Uint8Array(32).buffer);
    vi.stubGlobal('crypto', { subtle: { digest } });
    const article = await open(review);
    expect(digest).toHaveBeenCalledWith('SHA-256', new TextEncoder().encode('abc'));
    expect(article).toHaveTextContent('复核回执未通过核验');
    expect(article).not.toHaveTextContent('复核结果');
  });

  const codex: AgentReview = {
    ...review, target: 'codex_auto', receipt: {
      origin: 'codex_app_server', focus: 'risk', model: 'o3', requested_model: 'o3', account_type: 'chatgpt',
      tool_count: 0, isolation_verified: true, route: 'chatgpt_subscription', model_source: 'turn', opinion: '复核结果',
    },
  };
  it.each(['workbuddy', 'claude_code', 'workbuddy_export', 'manual'] as const)(
    'cannot present a Codex receipt attributed to %s', async target => {
      const article = await open({ ...codex, target });
      expect(article).toHaveTextContent('复核回执未通过核验');
      expect(article).not.toHaveTextContent('复核结果');
      expect(article).not.toHaveTextContent('订阅通道');
    });

  it('preserves a verified Codex review', async () => {
    const article = await open(codex);
    expect(article).toHaveTextContent('Codex · o3');
    expect(article).toHaveTextContent('复核结果');
  });

  it('keeps an imported WorkBuddy opinion distinct from a verified subscription', async () => {
    const article = await open({ ...review, target: 'workbuddy_export', receipt: {
      origin: 'user_import', identity_verified: false, opinion: '手工意见', focus: 'risk',
    } });
    expect(article).toHaveTextContent('用户导入的外部意见');
    expect(article).toHaveTextContent('手工意见');
    expect(article).not.toHaveTextContent('订阅通道');
  });

  it('does not report an impossible WorkBuddy completion or inconsistent history as verified', () => {
    render(<ReviewOutcomes rows={[
      { target: 'workbuddy', state: 'completed', error_code: null },
      { target: 'claude_code', state: 'failed', error_code: 'unverified_review' },
      { target: 'codex_auto', state: 'completed', error_code: 'unverified_review' },
    ]} />);
    expect(screen.queryByText(/已复核/)).not.toBeInTheDocument();
    expect(screen.getAllByText(/回执未核验/)).toHaveLength(3);
  });
});
