import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { CheckCircle2, CircleAlert, CircleDashed, RefreshCw } from 'lucide-react';
import { agentApi, type AgentStatusResponse } from '../../api/agent';
import { systemConfigApi } from '../../api/systemConfig';
import { getParsedApiError, type ParsedApiError } from '../../api/error';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type {
  AgentBackendStatusResponse,
  SystemConfigUpdateItem,
} from '../../types/systemConfig';
import { ApiErrorAlert, Badge, Button } from '../common';
import { SettingsAlert } from './SettingsAlert';

interface AgentBackendStatusPanelProps {
  items: SystemConfigUpdateItem[];
  maskToken: string;
  selectedBackend: string;
  agentArch: string;
  disabled?: boolean;
  onUseSingleAgent: () => void;
  onEnableAgentMode: () => void;
}

function backendLabel(backendId: string, t: ReturnType<typeof useUiLanguage>['t']): string {
  if (backendId === 'external_runtime') return t('settings.agentBackendExternalRuntimeLabel');
  return backendId === 'codex_app_server'
    ? t('settings.agentBackendCodexLabel')
    : t('settings.agentBackendDefaultLabel');
}

function statusMessage(status: AgentBackendStatusResponse, t: ReturnType<typeof useUiLanguage>['t']): string {
  if (status.available) return t('settings.agentBackendCanTryDescription');
  if (status.backend === 'external_runtime' && status.errorCode === 'invalid_config') return t('settings.agentBackendExternalRuntimeConfigMissing');
  if (status.backend === 'external_runtime' && status.errorCode === 'authentication_failed') return t('settings.agentBackendExternalRuntimeAuthFailed');
  if (status.backend === 'external_runtime') return t('settings.agentBackendExternalRuntimeUnavailable');
  if (status.errorCode === 'command_not_found') return t('settings.agentBackendCommandNotFound');
  if (status.errorCode === 'unsupported_agent_arch') return t('settings.agentBackendSingleOnly');
  if (status.errorCode === 'agent_mode_disabled') return t('settings.agentBackendModeDisabled');
  if (status.errorCode === 'platform_unsupported') return t('settings.agentBackendPlatformUnsupported');
  if (status.errorCode === 'invalid_timeout') return t('settings.agentBackendInvalidTimeout');
  return t('settings.agentBackendUnavailableDescription');
}

function StatusIcon({ status }: { status: AgentBackendStatusResponse }) {
  if (status.available) {
    return <CheckCircle2 className="h-4 w-4 text-success" aria-hidden="true" />;
  }
  if (status.errorCode) {
    return <CircleAlert className="h-4 w-4 text-warning" aria-hidden="true" />;
  }
  return <CircleDashed className="h-4 w-4 text-muted-text" aria-hidden="true" />;
}

export function AgentBackendStatusPanel({
  items,
  maskToken,
  selectedBackend,
  agentArch,
  disabled = false,
  onUseSingleAgent,
  onEnableAgentMode,
}: AgentBackendStatusPanelProps) {
  const { t, localize: l } = useUiLanguage();
  const [statusResponse, setStatusResponse] = useState<AgentStatusResponse | null>(null);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<ParsedApiError | null>(null);
  const refreshRequestIdRef = useRef(0);
  const requestItems = useMemo(
    () => items.map((item) => ({ key: item.key, value: item.value })),
    [items],
  );
  const hasDraft = requestItems.length > 0;
  const isCodex = selectedBackend === 'codex_app_server';
  const isExternalRuntime = selectedBackend === 'external_runtime';
  const requiresSingleAgent = isCodex || isExternalRuntime;
  const hasArchitectureConflict = requiresSingleAgent && agentArch !== 'single';

  const liveCheck = isCodex && !hasDraft;
  const refresh = useCallback(async (force = false) => {
    const requestId = refreshRequestIdRef.current + 1;
    refreshRequestIdRef.current = requestId;
    setError(null);
    setStatusResponse(null);
    if (hasArchitectureConflict) {
      setIsLoading(false);
      return;
    }
    setIsLoading(true);
    try {
      const next = hasDraft
        ? await systemConfigApi.previewAgentBackendStatus({ items: requestItems, maskToken })
        : liveCheck ? await agentApi.getStatus(force) : await systemConfigApi.getAgentBackendStatus();
      if (refreshRequestIdRef.current === requestId) {
        setStatusResponse(next);
      }
    } catch (nextError: unknown) {
      if (refreshRequestIdRef.current === requestId) {
        setStatusResponse(null);
        setError(getParsedApiError(nextError));
      }
    } finally {
      if (refreshRequestIdRef.current === requestId) {
        setIsLoading(false);
      }
    }
  }, [hasArchitectureConflict, hasDraft, liveCheck, maskToken, requestItems]);

  useEffect(() => {
    void refresh();
    return () => { refreshRequestIdRef.current++; };
  }, [refresh]);

  const status = statusResponse;
  const verified = status?.available && status.backend === 'codex_app_server'
    && status.route === 'chatgpt_subscription' && status.accountType === 'chatgpt' && status.isolationVerified;
  const previewOnly = isCodex && hasDraft && status?.available;
  const canTry = isCodex ? liveCheck && Boolean(verified) : Boolean(status?.available);
  const codexResult = !status || !isCodex ? null
    : hasDraft && status.available
      ? l('本机已安装兼容的 Codex。保存后检查登录、订阅通道和只读隔离。', 'Compatible installation found. Save to check sign-in, subscription routing and read-only isolation.')
      : verified
        ? l(`已确认 ChatGPT 订阅通道与只读隔离，可选模型 ${status.modelCount ?? 0} 个。`, `ChatGPT subscription and read-only isolation verified. ${status.modelCount ?? 0} models available.`)
        : status.errorCode === 'login_required'
          ? l('请在运行 AIStock 的电脑上使用 ChatGPT 账号登录 Codex，然后刷新状态。', 'Sign in to Codex with ChatGPT on this computer, then refresh.')
          : status.errorCode === 'subscription_required'
            ? l('无法确认订阅通道。请检查登录方式和模型提供商。', 'Subscription unverified. Check the login method and provider.')
            : liveCheck && (status.backend !== 'codex_app_server' || status.available)
              ? l('当前连接与已保存的配置不一致，请刷新后确认。', 'Connection differs from saved settings. Refresh to verify.')
              : null;

  return (
    <div data-testid="agent-backend-status-panel" className="space-y-3 rounded-xl border settings-border bg-card/70 p-4">
      <div className="flex flex-col gap-3 md:flex-row md:items-start md:justify-between">
        <div>
          <p className="text-sm font-semibold text-foreground">{t('settings.agentBackendStatus')}</p>
          <p className="mt-1 text-xs leading-5 text-muted-text">
            {t('settings.agentBackendStatusDescription')}
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="settings-secondary"
            size="sm"
            disabled={disabled || isLoading || hasArchitectureConflict}
            isLoading={isLoading}
            loadingText={t('settings.agentBackendRefreshing')}
            onClick={() => void refresh(true)}
          >
            <RefreshCw className="h-4 w-4" aria-hidden="true" />
            {t('settings.agentBackendRefresh')}
          </Button>
        </div>
      </div>

      {hasArchitectureConflict ? (
        <SettingsAlert
          title={t('settings.agentBackendSingleOnlyTitle')}
          message={t('settings.agentBackendSingleOnly')}
          variant="warning"
          actionLabel={t('settings.agentBackendUseSingle')}
          onAction={disabled ? undefined : onUseSingleAgent}
        />
      ) : null}
      {statusResponse?.errorCode === 'agent_mode_disabled' ? (
        <SettingsAlert
          title={t('settings.agentBackendModeDisabledTitle')}
          message={t('settings.agentBackendModeDisabled')}
          variant="warning"
          actionLabel={t('settings.agentBackendEnableMode')}
          onAction={disabled ? undefined : onEnableAgentMode}
        />
      ) : null}
      {isCodex ? (
        <SettingsAlert
          title={t('settings.agentBackendCodexNoticeTitle')}
          message={l('使用主机上的 Codex 和 ChatGPT 订阅。仅在确认订阅和工具隔离后才允许推理，失败时不自动换用 API。其他模型通道的配置保持不变。', 'Uses Codex on this host. Inference requires verified subscription routing and tool isolation. No automatic API fallback. Other model channel settings are unchanged.')}
          variant="warning"
        />
      ) : null}
      {isExternalRuntime ? (
        <SettingsAlert
          title={t('settings.agentBackendExternalRuntimeNoticeTitle')}
          message={t('settings.agentBackendExternalRuntimeNotice')}
          variant="warning"
        />
      ) : null}
      {error ? <ApiErrorAlert error={error} /> : null}
      {status ? (
        <div className="rounded-xl border settings-border bg-background/35 px-4 py-3">
          <div className="flex flex-wrap items-center gap-2">
            <StatusIcon status={{ ...status, available: canTry }} />
            <span className="text-sm font-semibold text-foreground">
              {backendLabel(status.backend, t)}
            </span>
            <Badge variant={previewOnly ? 'info' : canTry ? 'success' : 'warning'} size="sm">
              {previewOnly
                ? l('待保存验证', 'Save to verify')
                : canTry ? t('settings.agentBackendCanTry') : t('settings.agentBackendNeedsAction')}
            </Badge>
            {status.experimental ? (
              <Badge variant="warning" size="sm">{t('settings.agentBackendExperimental')}</Badge>
            ) : null}
          </div>
          <p className="mt-2 text-xs leading-5 text-muted-text">{codexResult ?? statusMessage(status, t)}</p>
          {(status.errorCode || status.version) ? (
            <details className="mt-3 text-xs text-muted-text">
              <summary className="cursor-pointer font-medium text-secondary-text">
                {t('settings.agentBackendTechnicalDetails')}
              </summary>
              <div className="mt-2 space-y-1 rounded-lg bg-background/50 px-3 py-2 font-mono text-[11px]">
                {status.version ? <p>{t('settings.agentBackendVersion')}: {status.version}</p> : null}
                {status.errorCode ? <p>{t('settings.agentBackendErrorCode')}: {status.errorCode}</p> : null}
              </div>
            </details>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
