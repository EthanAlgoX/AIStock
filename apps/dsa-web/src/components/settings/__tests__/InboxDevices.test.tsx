import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import InboxDevices from '../InboxDevices';

const api = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), delete: vi.fn() }));
vi.mock('../../../api', () => ({ default: api }));
afterEach(() => vi.resetAllMocks());

it('discards an older device list after revocation and hides the code even if refresh fails', async () => {
  const row = { id: 'grant', name: 'Tablet', include_symbol: false, paired: false,
    expires_at: new Date(Date.now() + 60000).toISOString() };
  let release!: (response: { data: typeof row[] }) => void;
  const pending = new Promise(resolve => { release = resolve; });
  api.get.mockResolvedValueOnce({ data: [] }).mockResolvedValueOnce({ data: [row] })
    .mockReturnValueOnce(pending).mockRejectedValueOnce(new Error('offline'));
  api.post.mockResolvedValueOnce({ data: { ...row, code: 'FAKE-INVITE' } });
  api.delete.mockResolvedValueOnce({ data: { revoked: true } });
  render(<InboxDevices />);
  await waitFor(() => expect(api.get).toHaveBeenCalledOnce());
  fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Tablet' } });
  fireEvent.click(screen.getByRole('button', { name: /生成配对码|Create code/ }));
  expect(await screen.findByText('FAKE-INVITE')).toBeVisible();
  expect(await screen.findByText('Tablet')).toBeVisible();
  fireEvent.click(screen.getByRole('button', { name: /刷新设备|Refresh devices/ }));
  fireEvent.click(screen.getByRole('button', { name: /撤销|Revoke/ }));
  expect(await screen.findByRole('alert')).toBeVisible();
  await act(async () => { release({ data: [row] }); });
  expect(screen.queryByText('FAKE-INVITE')).not.toBeInTheDocument();
  expect(screen.queryByText('Tablet')).not.toBeInTheDocument();
  expect(api.delete).toHaveBeenCalledWith('/api/v1/devices/grant');
});
