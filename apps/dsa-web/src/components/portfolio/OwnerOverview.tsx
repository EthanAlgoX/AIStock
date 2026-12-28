import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { CalendarClock, History, Inbox, ListChecks, ScanLine } from 'lucide-react';
import apiClient from '../../api';
import { alertsApi } from '../../api/alerts';
import { portfolioApi } from '../../api/portfolio';
import { portfolioDailyApi } from '../../api/portfolioDaily';
import { workspaceApi } from '../../api/workspace';
import { useAuth } from '../../contexts/AuthContext';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import { pollWhileVisible } from '../../utils/visiblePolling';

const copy = {
  zh: {
    label: '投资助手概览', inbox: '收件箱', unread: '近 10 条未读', holdings: '持仓对账', accounts: '账户',
    brief: '账户日报', select: '选择账户', create: '先建账户', paused: '未启用', gaps: '漏检时段', recent: '近期',
    runs: '运行历史', total: '全部', unknown: '暂不可用',
  },
  'zh-TW': {
    label: '投資助手概覽', inbox: '收件匣', unread: '近 10 則未讀', holdings: '持倉對帳', accounts: '帳戶',
    brief: '帳戶日報', select: '選擇帳戶', create: '先建帳戶', paused: '未啟用', gaps: '漏檢時段', recent: '近期',
    runs: '執行紀錄', total: '全部', unknown: '暫時無法使用',
  },
  en: {
    label: 'Investment assistant overview', inbox: 'Inbox', unread: 'Unread in last 10', holdings: 'Reconcile', accounts: 'Accounts',
    brief: 'Daily brief', select: 'Choose account', create: 'Add account', paused: 'Off', gaps: 'Monitoring gaps', recent: 'Recent',
    runs: 'Run history', total: 'Total', unknown: 'Unavailable',
  },
  ja: {
    label: '投資アシスタントの概要', inbox: '受信箱', unread: '直近10件の未読', holdings: '保有照合', accounts: '口座',
    brief: '口座日報', select: '口座を選択', create: '口座を作成', paused: 'オフ', gaps: '監視の中断', recent: '直近',
    runs: '実行履歴', total: '合計', unknown: '利用不可',
  },
  ko: {
    label: '투자 도우미 개요', inbox: '받은 편지함', unread: '최근 10건 중 안 읽음', holdings: '보유 내역 대조', accounts: '계좌',
    brief: '계좌 일보', select: '계좌 선택', create: '계좌 추가', paused: '꺼짐', gaps: '모니터링 공백', recent: '최근',
    runs: '실행 기록', total: '전체', unknown: '사용 불가',
  },
};

type Summary = {
  unread?: number;
  gaps?: number;
  accounts?: number;
  daily?: string | false;
  runs?: number;
};

// Keep owner requests inside the gated subtree. Unmounting discards all counts.
export default function OwnerOverview() {
  const { deploymentMode, role, loggedIn, isLoading, loadError } = useAuth();
  if (isLoading || loadError || role === 'member') return null;
  if (deploymentMode !== 'local' && !(deploymentMode === 'server' && loggedIn && role === 'admin')) return null;
  return <OwnerSummary key={deploymentMode} />;
}

function OwnerSummary() {
  const { language } = useUiLanguage();
  const t = copy[language];
  const [snapshot, setSnapshot] = useState<Summary>();

  useEffect(() => {
    let live = true;
    const stop = pollWhileVisible(async () => {
      const next: Summary = {};
      await Promise.allSettled([
        apiClient.get<{ items: { read: boolean }[] }>('/api/v1/alerts/inbox', { params: { limit: 10 } })
          .then(({ data }) => { next.unread = data.items.filter(item => !item.read).length; }),
        alertsApi.status().then(status => { next.gaps = status.coverageGaps?.length; }),
        workspaceApi.runHistory({ limit: 1 }).then(history => { next.runs = history.total; }),
        portfolioApi.getAccounts().then(async ({ accounts }) => {
          next.accounts = accounts.length;
          if (!live || accounts.length !== 1) return;
          const { plan } = await portfolioDailyApi.read(accounts[0].id);
          next.daily = plan.enabled && plan.run_at;
        }),
      ]);
      if (live) setSnapshot(next);
    }, 180000);
    return () => { live = false; stop(); };
  }, []);

  const pending = snapshot ? t.unknown : '…';
  const count = (label: string, value?: number) => value == null ? pending : [label, value].join(' · ');
  const noAccounts = snapshot?.accounts === 0;
  const daily = noAccounts ? t.create : (snapshot?.accounts ?? 0) > 1 ? t.select
    : snapshot?.daily === false ? t.paused : snapshot?.daily ?? pending;
  const links = [
    { icon: Inbox, name: t.inbox, to: '/alerts', detail: count(t.unread, snapshot?.unread) },
    { icon: ListChecks, name: t.holdings, to: '/portfolio#reconcile', detail: noAccounts ? t.create : count(t.accounts, snapshot?.accounts) },
    { icon: CalendarClock, name: t.brief, to: '/portfolio#daily-brief', detail: daily },
    { icon: ScanLine, name: t.gaps, to: '/alerts#coverage', detail: count(t.recent, snapshot?.gaps) },
    { icon: History, name: t.runs, to: '/runs', detail: count(t.total, snapshot?.runs) },
  ];
  return (
    <nav aria-label={t.label} className="my-2 grid w-full grid-cols-2 gap-1 border-y border-border py-2 text-left sm:grid-cols-5">
      {links.map(({ icon: Icon, name, detail, to }) => (
        <Link key={to} to={noAccounts && to.startsWith('/portfolio') ? '/portfolio/ledger' : to}
          className="flex min-h-11 min-w-0 flex-col justify-center gap-1 rounded-lg p-2 text-xs hover:bg-hover focus-visible:ring-2 focus-visible:ring-primary">
          <span className="flex items-center gap-1.5 font-medium text-foreground">
            <Icon className="shrink-0 text-primary" size={14} aria-hidden />{name}
          </span>
          <span className="break-words tabular-nums text-secondary-text">{detail}</span>
        </Link>
      ))}
    </nav>
  );
}
