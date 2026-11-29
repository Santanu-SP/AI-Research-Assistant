/**
 * Remembers whether "find sources online" is switched on.
 *
 * - In a project it is off at the start of every visit and is only
 *   remembered while this browser tab stays open, so it is never left on
 *   by accident from an earlier session.
 * - On New Research the choice (and the source scope) is remembered in
 *   this browser, so it does not reset each time the page opens.
 */
import type { DiscoveryScope } from '../types/discovery';

const projectKey = (projectId: string) => `ara.projectFindOnline.${projectId}`;
const NEW_RESEARCH_KEY = 'ara.newResearchFindOnline';
const NEW_RESEARCH_SCOPE_KEY = 'ara.newResearchDiscoveryScope';
const SCOPES: readonly DiscoveryScope[] = ['all', 'scholarly', 'web'];

const read = (store: () => Storage, key: string): string | null => {
  if (typeof window === 'undefined') return null;
  try {
    return store().getItem(key);
  } catch {
    return null;
  }
};

const write = (store: () => Storage, key: string, value: string | null): void => {
  if (typeof window === 'undefined') return;
  try {
    if (value === null) store().removeItem(key);
    else store().setItem(key, value);
  } catch {
    // Private mode or full storage: the switch still works for this visit.
  }
};

const session = () => window.sessionStorage;
const local = () => window.localStorage;

export const loadFindOnline = (projectId: string): boolean => {
  // Clear the old long-lived value so it cannot switch itself back on.
  write(local, projectKey(projectId), null);
  return read(session, projectKey(projectId)) === '1';
};

export const saveFindOnline = (projectId: string, enabled: boolean): void => {
  write(session, projectKey(projectId), enabled ? '1' : null);
};

export const loadNewResearchFindOnline = (): boolean => read(local, NEW_RESEARCH_KEY) === '1';

export const saveNewResearchFindOnline = (enabled: boolean): void => {
  write(local, NEW_RESEARCH_KEY, enabled ? '1' : null);
};

export const loadNewResearchScope = (): DiscoveryScope => {
  const stored = read(local, NEW_RESEARCH_SCOPE_KEY);
  return SCOPES.includes(stored as DiscoveryScope) ? (stored as DiscoveryScope) : 'all';
};

export const saveNewResearchScope = (scope: DiscoveryScope): void => {
  write(local, NEW_RESEARCH_SCOPE_KEY, scope === 'all' ? null : scope);
};
