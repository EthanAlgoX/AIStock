import { useEffect, useRef } from 'react';
import type { AlertCoverageGap } from '../../api/alerts';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { uiLocale } from '../../utils/uiLanguage';

const labels = {
  zh: {
    title: '近期价格监控漏检时段', missed: '未按时检查', sample: '没有可用行情', unverified: '交易时段未核实',
    note: '按本机时间显示。无法确认这些时段内是否触发过条件，系统不会补发历史信号。',
  },
  'zh-TW': {
    title: '近期價格監控遺漏時段', missed: '未按時檢查', sample: '沒有可用行情', unverified: '交易時段未核實',
    note: '以本機時間顯示。無法確認這些時段內是否曾觸發條件，系統不會補發歷史訊號。',
  },
  en: {
    title: 'Recent gaps in price monitoring', missed: 'Missed check', sample: 'No usable quote', unverified: 'Market hours unverified',
    note: 'Shown in local time. We cannot confirm whether conditions were met during these periods. Historical alerts will not be sent.',
  },
  ja: {
    title: '最近の価格監視の中断', missed: '定期確認の欠落', sample: '有効な価格なし', unverified: '取引時間は未確認',
    note: '端末の時刻で表示します。中断中の条件成立は確認できないため、過去の通知は送信しません。',
  },
  ko: {
    title: '최근 가격 모니터링 공백', missed: '정기 확인 누락', sample: '유효한 시세 없음', unverified: '거래 시간 미확인',
    note: '기기 시간으로 표시합니다. 이 기간에 조건이 충족되었는지 확인할 수 없으므로 과거 알림은 보내지 않습니다.',
  },
};

export default function AlertCoverage({ gaps = [], symbol, reveal }: {
  gaps?: AlertCoverageGap[]; symbol?: string; reveal?: boolean;
}) {
  const panel = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    if (reveal) panel.current?.scrollIntoView?.({ block: 'center' });
  }, [reveal]);
  const { language } = useUiLanguage();
  const entries = symbol ? gaps.filter(gap => gap.target === symbol) : gaps;
  if (!entries.length && !reveal) return null;
  const text = labels[language];
  const format = new Intl.DateTimeFormat(uiLocale(language), { dateStyle: 'medium', timeStyle: 'short' });
  return (
    <details ref={panel} id={symbol ? undefined : 'coverage'} open={reveal} className="mb-5 rounded-lg border border-border px-4 text-sm">
      <summary className="cursor-pointer py-3 font-medium text-warning">{text.title} ({entries.length})</summary>
      {entries.length > 0 && <p className="mb-3 text-xs text-secondary-text">{text.note}</p>}
      <ul className="max-h-72 divide-y divide-border overflow-auto">
        {entries.map(gap => (
          <li key={[gap.ruleId, gap.target, gap.start].join('|')} className="flex flex-wrap justify-between gap-2 py-3">
            <span className="break-words">
              {gap.target} · #{gap.ruleId} · {gap.cause === 'missed_check' ? text.missed : text.sample}
              {!gap.verifiedHours && <span className="ml-2 text-warning">{text.unverified}</span>}
            </span>
            <span className="text-secondary-text">
              <time dateTime={gap.start}>{format.format(new Date(gap.start))}</time>
              {' – '}
              <time dateTime={gap.end}>{format.format(new Date(gap.end))}</time>
            </span>
          </li>
        ))}
      </ul>
    </details>
  );
}
