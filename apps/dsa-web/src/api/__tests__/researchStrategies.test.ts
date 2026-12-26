import { beforeEach, describe, expect, it, vi } from 'vitest';
import { loadResearchStrategies } from '../researchStrategies';

const api = vi.hoisted(() => ({ listStrategies: vi.fn(), getVersion: vi.fn() }));
vi.mock('../strategyWorkspace', () => ({ strategyWorkspaceApi: api }));

const item = {
  id: 1, currentPublishedVersionId: 2, kernelExecutionStatus: 'ready', productRole: 'configured',
  currentStrategyPurpose: 'research_report', currentScreeningMarket: 'cn', currentFixedSkillIds: ['growth_quality'],
};

describe('research strategy picker', () => {
  beforeEach(() => vi.resetAllMocks());

  it('uses a single list request regardless of the number of published strategies', async () => {
    api.listStrategies.mockResolvedValue([
      ...Array.from({ length: 17 }, (_, i) => ({ ...item, id: i + 1, currentPublishedVersionId: i + 101 })),
      { ...item, productRole: 'kernel' }, { ...item, kernelExecutionStatus: 'awaiting_isolated_executor' },
      { ...item, currentPublishedVersionId: null }, { ...item, currentStrategyPurpose: 'candidate_screening' },
    ]);
    const choices = await loadResearchStrategies('research');
    expect(choices).toHaveLength(17);
    expect(choices[0]).toMatchObject({ market: 'cn', fixedSkillIds: ['growth_quality'] });
    expect(api.listStrategies).toHaveBeenCalledOnce();
    expect(api.getVersion).not.toHaveBeenCalled();
  });

  it('fetches missing details only when a server returns the old summary format', async () => {
    api.listStrategies.mockResolvedValue([
      { ...item, currentFixedSkillIds: [] },
      { ...item, id: 3, currentStrategyPurpose: 'candidate_screening', currentPublishedVersionId: 4, currentScreeningMarket: undefined },
    ]);
    api.getVersion.mockResolvedValue({ screeningPolicy: { market: 'us' }, decisionPolicy: { packageParameters: { skills: ['event_driven'] } } });
    const choices = await loadResearchStrategies('screening');
    expect(choices[0]).toMatchObject({ market: 'cn', fixedSkillIds: [] });
    expect(choices[1]).toMatchObject({ market: 'us', fixedSkillIds: ['event_driven'] });
    expect(api.getVersion.mock.calls).toEqual([[4]]);
  });
});
