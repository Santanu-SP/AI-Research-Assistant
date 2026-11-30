import { useCallback, useEffect, useState } from 'react';
import type { ResearchDepth } from '../types/research';

/**
 * The model research runs with. It is the one shared choice behind every
 * model picker (new research, project research, follow-ups) and the
 * Settings page, kept on this device so it survives a reload.
 */
export interface DefaultModelChoice {
  /** null means Auto: the app picks the best model that is available. */
  provider: string | null;
  model: string | null;
}

export const DEFAULT_MODEL_STORAGE_KEY = 'research-assistant-default-model';
export const DEFAULT_MODEL_CHANGE_EVENT = 'default-model:change';
export const EFFORT_STORAGE_KEY = 'research-assistant-effort';

const AUTO: DefaultModelChoice = { provider: null, model: null };

// Used when localStorage is blocked (private mode), so the choice still
// stays in sync for this visit.
let memoryChoice: DefaultModelChoice = AUTO;
let memoryEffort: ResearchDepth | null = null;

const parseChoice = (raw: string | null): DefaultModelChoice => {
  if (!raw) return AUTO;
  try {
    const parsed = JSON.parse(raw) as Partial<DefaultModelChoice>;
    const provider = typeof parsed.provider === 'string' && parsed.provider ? parsed.provider : null;
    const model = provider && typeof parsed.model === 'string' && parsed.model ? parsed.model : null;
    return { provider, model };
  } catch {
    return AUTO;
  }
};

export const getDefaultModel = (): DefaultModelChoice => {
  try {
    return parseChoice(window.localStorage.getItem(DEFAULT_MODEL_STORAGE_KEY));
  } catch {
    return memoryChoice;
  }
};

export const setDefaultModel = (choice: DefaultModelChoice): void => {
  const provider = choice.provider || null;
  memoryChoice = { provider, model: provider ? choice.model || null : null };
  try {
    if (!provider) {
      window.localStorage.removeItem(DEFAULT_MODEL_STORAGE_KEY);
    } else {
      window.localStorage.setItem(DEFAULT_MODEL_STORAGE_KEY, JSON.stringify(memoryChoice));
    }
  } catch {
    // Private mode or full storage: the choice lives in memory for this visit.
  }
  window.dispatchEvent(new Event(DEFAULT_MODEL_CHANGE_EVENT));
};

const EFFORTS: ResearchDepth[] = ['quick', 'standard', 'deep'];

export const getSavedEffort = (): ResearchDepth | null => {
  try {
    const raw = window.localStorage.getItem(EFFORT_STORAGE_KEY);
    return EFFORTS.includes(raw as ResearchDepth) ? (raw as ResearchDepth) : null;
  } catch {
    return memoryEffort;
  }
};

export const setSavedEffort = (depth: ResearchDepth): void => {
  memoryEffort = depth;
  try {
    window.localStorage.setItem(EFFORT_STORAGE_KEY, depth);
  } catch {
    // Kept in memory only.
  }
  window.dispatchEvent(new Event(DEFAULT_MODEL_CHANGE_EVENT));
};

const sameChoice = (a: DefaultModelChoice, b: DefaultModelChoice) =>
  a.provider === b.provider && a.model === b.model;

/**
 * The shared model choice as React state. Every picker that uses this hook
 * shows the same provider, model and effort, and a change made in one place
 * (or another tab) shows up everywhere straight away.
 */
export const useModelChoice = (fallbackEffort: ResearchDepth = 'standard') => {
  const [choice, setChoice] = useState<DefaultModelChoice>(getDefaultModel);
  const [effort, setEffortState] = useState<ResearchDepth>(() => getSavedEffort() ?? fallbackEffort);

  useEffect(() => {
    const sync = () => {
      const next = getDefaultModel();
      setChoice((prev) => (sameChoice(prev, next) ? prev : next));
      const savedEffort = getSavedEffort();
      if (savedEffort) setEffortState(savedEffort);
    };
    const onStorage = (event: StorageEvent) => {
      if (event.key === null || event.key === DEFAULT_MODEL_STORAGE_KEY || event.key === EFFORT_STORAGE_KEY) {
        sync();
      }
    };
    window.addEventListener(DEFAULT_MODEL_CHANGE_EVENT, sync);
    window.addEventListener('storage', onStorage);
    return () => {
      window.removeEventListener(DEFAULT_MODEL_CHANGE_EVENT, sync);
      window.removeEventListener('storage', onStorage);
    };
  }, []);

  const setProvider = useCallback((provider: string | null) => {
    const current = getDefaultModel();
    setDefaultModel({
      provider,
      model: provider && provider === current.provider ? current.model : null,
    });
  }, []);

  const setModel = useCallback((model: string | null) => {
    const current = getDefaultModel();
    if (!current.provider) return;
    setDefaultModel({ provider: current.provider, model });
  }, []);

  const setEffort = useCallback((depth: ResearchDepth) => {
    setEffortState(depth);
    setSavedEffort(depth);
  }, []);

  return {
    provider: choice.provider,
    model: choice.model,
    effort,
    setProvider,
    setModel,
    setEffort,
  };
};
