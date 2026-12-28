import type { WorkspaceRun } from '../../api/workspace';
import { useUiLanguage } from '../../contexts/UiLanguageContext';

/** Keep the report-generation model separate from subsequent interpretation. */
export default function ResearchExecutionReceipt({ run }: { run: WorkspaceRun }) {
  const { localize: l } = useUiLanguage();
  const summary = run.resultSummary;
  const report = summary?.reportReceipt as Record<string, unknown> | undefined;
  const intent = (run.taskSnapshot as { runContext?: { requestedModel?: string } })?.runContext;
  const requested = summary?.requestedModel || report?.requestedModel || intent?.requestedModel;
  if (run.kind !== 'research' || (!requested && !report && summary?.agentBackend !== 'codex_app_server')) return null;
  function modelLine(label: string, data?: Record<string, unknown>) {
    if (!data || (!data.model && !data.isolationVerified)) return null;
    return <span className="break-all">{label} {typeof data.model === 'string' && data.model ? data.model : l('未确认', 'Unconfirmed')}
      {data.modelSource === 'thread' ? l('（会话模型）', ' (session model)') : null}
      {data.route === 'chatgpt_subscription' && data.isolationVerified === true
        ? l(' · 订阅通道 · 只读', ' · Subscription · Read only') : null}</span>;
  }
  return <section className="my-3 flex flex-wrap gap-x-4 gap-y-1 rounded-lg border border-border px-3 py-2 text-xs text-secondary-text">
    <strong>Codex{typeof requested === 'string' ? l(' · 指定 ', ' · Requested ') + requested : ''}</strong>
    {modelLine(l('报告模型', 'Report model'), report)}
    {modelLine(l('解读模型', 'Interpretation model'), summary ?? undefined)}
    {summary?.interpretationFailed === true && <span className="text-warning">{l('正式结果已保留，解读未完成。', 'Primary result retained. Interpretation unavailable.')}</span>}
  </section>;
}
