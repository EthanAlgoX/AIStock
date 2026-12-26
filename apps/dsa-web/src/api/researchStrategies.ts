import { strategyWorkspaceApi, type StrategySummary } from './strategyWorkspace';

export type ResearchStrategyOption = StrategySummary & { market: string; fixedSkillIds: string[] };

export async function loadResearchStrategies(mode: 'research' | 'screening'): Promise<ResearchStrategyOption[]> {
  const items = await strategyWorkspaceApi.listStrategies();
  const available = items.filter(item => item.productRole !== 'kernel'
    && item.currentPublishedVersionId && item.kernelExecutionStatus === 'ready'
    && (item.currentStrategyPurpose === 'research_report'
      || (mode === 'screening' && item.currentStrategyPurpose === 'candidate_screening')));

  return Promise.all(available.map(async item => {
    if (item.currentScreeningMarket && Array.isArray(item.currentFixedSkillIds)) {
      return { ...item, market: item.currentScreeningMarket, fixedSkillIds: item.currentFixedSkillIds };
    }
    // Older servers only include these two fields in the full version response.
    const version = await strategyWorkspaceApi.getVersion(item.currentPublishedVersionId!);
    const parameters = version.decisionPolicy?.packageParameters;
    const skills = parameters && typeof parameters === 'object' && 'skills' in parameters ? parameters.skills : [];
    const fixedSkillIds = Array.isArray(skills) ? skills.filter((id): id is string => typeof id === 'string') : [];
    return { ...item, market: version.screeningPolicy?.market || '', fixedSkillIds };
  }));
}
