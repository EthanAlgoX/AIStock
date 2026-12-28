import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import PriceAlertPanel from './PriceAlertPanel';
import AlertCoverage from './AlertCoverage';

vi.mock('../../api/alerts', () => {
  const list = async () => ({ items: [], total: 0 });
  const gap = { start: '2026-05-18T01:45:00+00:00', end: '2026-05-18T02:00:00+00:00' };
  return { alertsApi: {
    listRules: list, listTriggers: list, listNotifications: list,
    status: async () => ({
      enabled: true, owner: 'web', worker: { running: true }, channels: ['email'], intervalMinutes: 5,
      coverageGaps: [
        { ...gap, ruleId: 6, target: '600519', cause: 'missed_check', verifiedHours: true },
        { ...gap, ruleId: 8, target: 'NVDA', cause: 'no_sample', verifiedHours: false },
      ],
    }),
  } };
});

it('shows recovered windows in the live price panel without implying a trigger', async () => {
  localStorage.setItem('dsa.uiLanguage', 'en');
  const view = render(<UiLanguageProvider><MemoryRouter><PriceAlertPanel /></MemoryRouter></UiLanguageProvider>);
  fireEvent.click(await screen.findByText('Recent gaps in price monitoring (2)'));
  expect(screen.getByText('600519 · #6 · Missed check')).toBeVisible();
  expect(screen.getByText(/NVDA · #8 · No usable quote/)).toBeVisible();
  expect(screen.getByText('Market hours unverified')).toBeVisible();
  expect(screen.getByText(/Historical alerts will not be sent/)).toBeVisible();
  expect(view.container.querySelector('time')).toHaveAttribute('datetime', '2026-05-18T01:45:00+00:00');
});

it('shows only the selected symbol in a holding and stays hidden before any gaps', async () => {
  localStorage.setItem('dsa.uiLanguage', 'zh');
  const view = render(<AlertCoverage />);
  expect(view.container).toBeEmptyDOMElement();
  view.rerender(<UiLanguageProvider><MemoryRouter><PriceAlertPanel symbol="600519" /></MemoryRouter></UiLanguageProvider>);
  fireEvent.click(await screen.findByText('近期价格监控漏检时段 (1)'));
  expect(screen.getByText('600519 · #6 · 未按时检查')).toBeVisible();
  expect(view.container.textContent).not.toContain('NVDA');
});
