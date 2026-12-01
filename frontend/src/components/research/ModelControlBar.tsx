import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Check,
  ChevronDown,
  CircleAlert,
  CircleCheck,
  Cpu,
  KeyRound,
  Loader2,
  Plug,
  PlugZap,
  RefreshCw,
  Trash2,
  X,
} from 'lucide-react';
import {
  byokService,
  LocalModelStatus,
  ModelsStatusResponse,
  ProviderStatusItem,
} from '../../services/clientAi.service';
import { apiErrorMessage } from '../../services/api';
import { useSessionDataCache } from '../../app/SessionDataCacheContext';
import { ResearchDepth } from '../../types/research';
import { modelIdProblem, SUGGESTED_MODELS_BY_PROVIDER } from '../../lib/modelCatalog';
import {
  creditToneClasses,
  formatCompactTokens,
  formatLiveQuotaSummary,
  formatResetCountdown,
  getProviderCredit,
  resolveTopBarCreditBadge,
} from '../../lib/modelCredits';

const MODELS_STATUS_CACHE_TTL_MS = 15_000;
const MODEL_NOTICE_MS = 4_000;

type ModelNotice = { kind: 'success' | 'info' | 'error'; text: string };

/** The model a provider actually runs with: the saved choice, else its default. */
const providerCurrentModel = (item: ProviderStatusItem | null | undefined): string | null => {
  if (!item) return null;
  if (item.selectedModel) return item.selectedModel;
  if (item.defaultModel && item.defaultModel !== 'local') return item.defaultModel;
  return null;
};

/** Copy of the status with one provider's saved model changed (for instant UI updates). */
const withProviderModel = (
  data: ModelsStatusResponse,
  providerId: string,
  model: string | null
): ModelsStatusResponse => {
  const providers = data.providers.map((item) => {
    if (item.id !== providerId) return item;
    const fallback = item.serverDefaultModel ?? item.defaultModel;
    return {
      ...item,
      selectedModel: model,
      defaultModel: model ?? fallback,
      selectedModelAvailable: model ? true : null,
    };
  });
  const usage = data.usage
    ? {
        ...data.usage,
        providerCredits: (data.usage.providerCredits ?? []).map((credit) =>
          credit.provider === providerId
            ? {
                ...credit,
                modelName:
                  model ??
                  providers.find((item) => item.id === providerId)?.defaultModel ??
                  credit.modelName,
              }
            : credit
        ),
      }
    : data.usage;
  return { ...data, providers, usage };
};

export interface ModelControlBarProps {
  depth: ResearchDepth;
  onDepthChange: (depth: ResearchDepth) => void;
  preferredProvider: string | null;
  onPreferredProviderChange: (provider: string | null) => void;
  modelOverride?: string | null;
  onModelOverrideChange?: (model: string | null) => void;
  localFallbackEnabled: boolean | undefined;
  onLocalFallbackChange: (enabled: boolean) => void;
  disabled?: boolean;
  menuPlacement?: 'up' | 'down';
  /** Open the model list right away, e.g. from a "Switch model" button. */
  openModelsOnMount?: boolean;
}

const DEPTH_OPTIONS: ReadonlyArray<{
  value: ResearchDepth;
  label: string;
}> = [
  { value: 'quick', label: 'Low' },
  { value: 'standard', label: 'Medium' },
  { value: 'deep', label: 'High' },
];

const FALLBACK_PROVIDER_CATALOG: ProviderStatusItem[] = [
  {
    id: 'gemini',
    label: 'Gemini',
    configuredServer: false,
    configuredByok: false,
    configured: false,
    defaultModel: 'gemini-3.8-flash',
    isLocal: false,
    available: true,
  },
  {
    id: 'groq',
    label: 'Groq',
    configuredServer: false,
    configuredByok: false,
    configured: false,
    defaultModel: 'openai/gpt-oss-120b',
    isLocal: false,
    available: true,
  },
  {
    id: 'openai',
    label: 'OpenAI',
    configuredServer: false,
    configuredByok: false,
    configured: false,
    defaultModel: 'gpt-6-luna',
    isLocal: false,
    available: true,
  },
  {
    id: 'claude',
    label: 'Claude',
    configuredServer: false,
    configuredByok: false,
    configured: false,
    defaultModel: 'claude-haiku-5-5',
    isLocal: false,
    available: true,
  },
  {
    id: 'grok',
    label: 'Grok',
    configuredServer: false,
    configuredByok: false,
    configured: false,
    defaultModel: 'grok-4.3',
    isLocal: false,
    available: true,
  },
  {
    id: 'openrouter',
    label: 'OpenRouter',
    configuredServer: false,
    configuredByok: false,
    configured: false,
    defaultModel: 'openrouter/free',
    isLocal: false,
    available: true,
  },
  {
    id: 'cerebras',
    label: 'Cerebras',
    configuredServer: false,
    configuredByok: false,
    configured: false,
    defaultModel: 'gpt-oss-120b',
    isLocal: false,
    available: true,
  },
  {
    id: 'mistral',
    label: 'Mistral',
    configuredServer: false,
    configuredByok: false,
    configured: false,
    defaultModel: 'mistral-small-4',
    isLocal: false,
    available: true,
  },
  {
    id: 'vultr',
    label: 'Vultr',
    configuredServer: false,
    configuredByok: false,
    configured: false,
    defaultModel: 'deepseek-v4.1-flash-1017',
    isLocal: false,
    available: true,
  },
  {
    id: 'ollama',
    label: 'Local Ollama',
    configuredServer: false,
    configuredByok: false,
    configured: false,
    defaultModel: 'local',
    isLocal: true,
    available: false,
  },
];

const API_KEY_PROVIDER_CHOICES = [
  { id: 'auto', label: 'Auto-detect' },
  { id: 'gemini', label: 'Gemini' },
  { id: 'groq', label: 'Groq' },
  { id: 'openai', label: 'OpenAI' },
  { id: 'claude', label: 'Claude' },
  { id: 'grok', label: 'Grok' },
  { id: 'openrouter', label: 'OpenRouter' },
  { id: 'cerebras', label: 'Cerebras' },
  { id: 'mistral', label: 'Mistral' },
  { id: 'vultr', label: 'Vultr' },
] as const;


const detectProviderPrefix = (rawKey: string): string | null => {
  const cleaned = rawKey.trim();
  if (cleaned.startsWith('AIza') || cleaned.startsWith('AQ.')) return 'gemini';
  if (cleaned.startsWith('gsk_')) return 'groq';
  if (cleaned.startsWith('sk-ant-')) return 'claude';
  if (cleaned.startsWith('sk-or-')) return 'openrouter';
  if (cleaned.startsWith('xai-')) return 'grok';
  if (cleaned.startsWith('csk-')) return 'cerebras';
  if (cleaned.startsWith('sk-')) return 'openai';
  return null;
};

const depthDisplayLabel = (depth: ResearchDepth): string => {
  const match = DEPTH_OPTIONS.find((item) => item.value === depth);
  return match ? match.label : 'Medium';
};

interface PopoverLayout {
  openUp: boolean;
  maxHeight: number;
  alignRight: boolean;
}

const computePopoverLayout = (
  triggerEl: HTMLElement | null,
  preferredPlacement: 'up' | 'down',
  desiredHeight: number,
  desiredWidth: number
): PopoverLayout => {
  if (typeof window === 'undefined' || !triggerEl) {
    return { openUp: preferredPlacement === 'up', maxHeight: desiredHeight, alignRight: false };
  }
  const rect = triggerEl.getBoundingClientRect();
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  if (vh === 0 || (rect.width === 0 && rect.height === 0 && rect.top === 0)) {
    return { openUp: preferredPlacement === 'up', maxHeight: desiredHeight, alignRight: false };
  }

  const margin = 12;
  const gap = 6;
  const spaceAbove = Math.max(0, rect.top - margin - gap);
  const spaceBelow = Math.max(0, vh - rect.bottom - margin - gap);

  let openUp = preferredPlacement === 'up';
  if (openUp && spaceAbove < desiredHeight && spaceBelow > spaceAbove) {
    openUp = false;
  } else if (!openUp && spaceBelow < desiredHeight && spaceAbove > spaceBelow) {
    openUp = true;
  }

  const available = openUp ? spaceAbove : spaceBelow;
  const maxHeight = Math.max(220, Math.min(desiredHeight, Math.floor(available)));
  const alignRight =
    rect.left + desiredWidth > vw - margin && rect.right - desiredWidth >= margin;
  return { openUp, maxHeight, alignRight };
};

export const ModelControlBar: React.FC<ModelControlBarProps> = ({
  depth,
  onDepthChange,
  preferredProvider,
  onPreferredProviderChange,
  modelOverride = null,
  onModelOverrideChange,
  localFallbackEnabled,
  onLocalFallbackChange,
  disabled = false,
  menuPlacement = 'up',
  openModelsOnMount = false,
}) => {
  const cache = useSessionDataCache();
  const [modelsOpen, setModelsOpen] = useState(false);
  const [keyOpen, setKeyOpen] = useState(false);
  const [modelsLayout, setModelsLayout] = useState<PopoverLayout>({
    openUp: menuPlacement === 'up',
    maxHeight: 540,
    alignRight: false,
  });
  const [keyLayout, setKeyLayout] = useState<PopoverLayout>({
    openUp: menuPlacement === 'up',
    maxHeight: 360,
    alignRight: false,
  });
  const [status, setStatus] = useState<ModelsStatusResponse | null>(
    () => cache?.getModelsStatus()?.data ?? null
  );
  const [statusError, setStatusError] = useState<string | null>(null);
  const [togglingLocal, setTogglingLocal] = useState(false);
  const [refreshingCredits, setRefreshingCredits] = useState(false);

  const [keyProvider, setKeyProvider] = useState<string>('auto');
  const [apiKeyInput, setApiKeyInput] = useState('');
  const [specificModelInput, setSpecificModelInput] = useState('');
  // Model being saved right now (chip spinner / "Saving…" button).
  const [savingModelName, setSavingModelName] = useState<string | null>(null);
  const savingModel = savingModelName !== null;
  const savingRef = useRef(false);
  // Bumped whenever a model is saved: status answers to requests sent
  // before that are out of date and must not undo the new choice.
  const saveEpochRef = useRef(0);
  const [modelNotice, setModelNotice] = useState<ModelNotice | null>(null);
  const noticeTimerRef = useRef<number | null>(null);
  const [savingKey, setSavingKey] = useState(false);
  const [keyMessage, setKeyMessage] = useState<{ kind: 'success' | 'error'; text: string } | null>(
    null
  );

  const containerRef = useRef<HTMLDivElement>(null);
  const modelsButtonRef = useRef<HTMLButtonElement>(null);
  const keyButtonRef = useRef<HTMLButtonElement>(null);
  const localFallbackRef = useRef(localFallbackEnabled);
  localFallbackRef.current = localFallbackEnabled;
  const onLocalFallbackChangeRef = useRef(onLocalFallbackChange);
  onLocalFallbackChangeRef.current = onLocalFallbackChange;
  const preferredProviderRef = useRef(preferredProvider);
  preferredProviderRef.current = preferredProvider;
  const modelOverrideRef = useRef(modelOverride);
  modelOverrideRef.current = modelOverride;
  const onModelOverrideChangeRef = useRef(onModelOverrideChange);
  onModelOverrideChangeRef.current = onModelOverrideChange;

  const showModelNotice = useCallback((notice: ModelNotice | null) => {
    if (noticeTimerRef.current !== null) {
      window.clearTimeout(noticeTimerRef.current);
      noticeTimerRef.current = null;
    }
    setModelNotice(notice);
    if (notice && notice.kind !== 'error') {
      noticeTimerRef.current = window.setTimeout(() => {
        setModelNotice(null);
        noticeTimerRef.current = null;
      }, MODEL_NOTICE_MS);
    }
  }, []);

  useEffect(
    () => () => {
      if (noticeTimerRef.current !== null) window.clearTimeout(noticeTimerRef.current);
    },
    []
  );

  const applyModelsStatus = useCallback(
    (data: ModelsStatusResponse) => {
      setStatus(data);
      setStatusError(null);
      cache?.setModelsStatus(data);
      if (localFallbackRef.current === undefined) {
        onLocalFallbackChangeRef.current(Boolean(data.local.available && data.local.connected));
      }
      // The server keeps the chosen model per provider; follow it so this
      // picker never shows a different model than the one that will run
      // (for example after choosing a model in Settings or another tab).
      const activeProvider = preferredProviderRef.current;
      if (activeProvider && !savingRef.current) {
        const item = data.providers?.find((entry) => entry.id === activeProvider);
        if (item && (item.selectedModel ?? null) !== (modelOverrideRef.current ?? null)) {
          onModelOverrideChangeRef.current?.(item.selectedModel ?? null);
        }
      }
    },
    [cache]
  );

  const refreshModelsStatus = useCallback(
    async (options?: { live?: boolean }) => {
      if (options?.live) {
        setRefreshingCredits(true);
      }
      const epoch = saveEpochRef.current;
      try {
        const data = await byokService.getModelsStatus(options);
        if (epoch === saveEpochRef.current) {
          applyModelsStatus(data);
        }
      } catch {
        // Keep graceful static catalog when status endpoint is unavailable (e.g. offline/tests)
      } finally {
        if (options?.live) {
          setRefreshingCredits(false);
        }
      }
    },
    [applyModelsStatus]
  );

  useEffect(() => {
    const cached = cache?.getModelsStatus();
    if (cached) {
      applyModelsStatus(cached.data);
      const isFresh =
        !cached.stale && Date.now() - cached.fetchedAt < MODELS_STATUS_CACHE_TTL_MS;
      if (isFresh) {
        return;
      }
    }

    let cancelled = false;
    const epoch = saveEpochRef.current;
    byokService
      .getModelsStatus()
      .then((data) => {
        if (!cancelled && epoch === saveEpochRef.current) {
          applyModelsStatus(data);
        }
      })
      .catch(() => {
        // Fallback catalog remains usable
      });
    return () => {
      cancelled = true;
    };
  }, [applyModelsStatus, cache]);

  useEffect(() => {
    const onUsageRefresh = () => {
      void refreshModelsStatus();
    };
    window.addEventListener('models-usage:refresh', onUsageRefresh);
    return () => window.removeEventListener('models-usage:refresh', onUsageRefresh);
  }, [refreshModelsStatus]);

  useEffect(() => {
    const handleOutsideClick = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setModelsOpen(false);
        setKeyOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setModelsOpen(false);
        setKeyOpen(false);
      }
    };
    const handleResize = () => {
      if (modelsOpen) {
        setModelsLayout(
          computePopoverLayout(modelsButtonRef.current, menuPlacement, 540, 660)
        );
      }
      if (keyOpen) {
        setKeyLayout(
          computePopoverLayout(keyButtonRef.current, menuPlacement, 360, 320)
        );
      }
    };
    document.addEventListener('mousedown', handleOutsideClick);
    document.addEventListener('keydown', handleKeyDown);
    window.addEventListener('resize', handleResize);
    return () => {
      document.removeEventListener('mousedown', handleOutsideClick);
      document.removeEventListener('keydown', handleKeyDown);
      window.removeEventListener('resize', handleResize);
    };
  }, [modelsOpen, keyOpen, menuPlacement]);

  const openModels = useCallback(() => {
    setModelsLayout(computePopoverLayout(modelsButtonRef.current, menuPlacement, 540, 660));
    setKeyOpen(false);
    void refreshModelsStatus({ live: true });
    setModelsOpen(true);
  }, [menuPlacement, refreshModelsStatus]);

  const openedOnMount = useRef(false);
  useEffect(() => {
    if (!openModelsOnMount || openedOnMount.current) return;
    openedOnMount.current = true;
    openModels();
  }, [openModelsOnMount, openModels]);

  const providers = status?.providers?.length ? status.providers : FALLBACK_PROVIDER_CATALOG;
  const localStatus: LocalModelStatus = status?.local ?? {
    provider: 'ollama',
    available: false,
    connected: false,
    baseUrl: 'http://localhost:11434',
    configuredModel: 'local',
    activeModel: null,
    installedModels: [],
  };
  const isLocalConnected = Boolean(
    localStatus.available && (localFallbackEnabled ?? localStatus.connected)
  );

  const activeProviderLabel =
    preferredProvider === null
      ? 'Auto'
      : providers.find((item) => item.id === preferredProvider)?.label ?? preferredProvider;

  const byokCount = providers.filter((item) => item.configuredByok).length;

  const handleToggleLocalFallback = async () => {
    if (!localStatus.available || togglingLocal) return;
    const nextConnected = !isLocalConnected;
    setTogglingLocal(true);
    setStatusError(null);
    try {
      const updated = await byokService.setLocalFallback(nextConnected);
      onLocalFallbackChange(updated.connected);
      setStatus((prev) => {
        if (!prev) return prev;
        const next = {
          ...prev,
          local: updated,
        };
        cache?.setModelsStatus(next);
        return next;
      });
    } catch (error) {
      setStatusError(apiErrorMessage(error, 'Could not update local fallback state.'));
    } finally {
      setTogglingLocal(false);
    }
  };

  // Chips keep a fixed order, so the one you click stays where it is and
  // simply turns "selected". A custom model that isn't listed goes first.
  const getSuggestionsForProvider = (providerId: string, activeModel: string | null): string[] => {
    const providerItem = providers.find((item) => item.id === providerId);
    const raw =
      providerItem?.availableModels && providerItem.availableModels.length > 0
        ? providerItem.availableModels
        : providerItem?.suggestedModels && providerItem.suggestedModels.length > 0
          ? providerItem.suggestedModels
          : SUGGESTED_MODELS_BY_PROVIDER[providerId] ?? [];
    const seen = new Set<string>();
    const deduped: string[] = [];
    const listed = raw.map((item) => item.trim());
    for (const candidate of [
      ...(activeModel && !listed.includes(activeModel) ? [activeModel] : []),
      ...raw,
    ]) {
      const cleaned = candidate.trim();
      if (cleaned && !seen.has(cleaned)) {
        seen.add(cleaned);
        deduped.push(cleaned);
      }
    }
    return deduped;
  };

  const selectProvider = (providerId: string | null, closeMenu = true) => {
    onPreferredProviderChange(providerId);
    const nextSavedModel =
      providerId === null
        ? null
        : providers.find((item) => item.id === providerId)?.selectedModel ?? null;
    onModelOverrideChange?.(nextSavedModel);
    setSpecificModelInput('');
    showModelNotice(null);
    if (closeMenu) {
      setModelsOpen(false);
    }
  };

  const handleApplySpecificModel = async (
    providerId: string,
    rawModel: string | null,
    source: 'chip' | 'input' | 'reset' = 'chip'
  ) => {
    if (savingRef.current) return;
    const cleaned = rawModel?.trim() || null;
    const providerItem = providers.find((item) => item.id === providerId);
    const providerLabel = providerItem?.label ?? providerId;

    if (cleaned) {
      const problem = modelIdProblem(providerId, cleaned);
      if (problem) {
        showModelNotice({ kind: 'error', text: problem });
        return;
      }
    }

    const currentModel =
      preferredProvider === providerId
        ? modelOverride ?? providerCurrentModel(providerItem)
        : null;
    if (cleaned && cleaned === currentModel && providerItem?.selectedModel === cleaned) {
      if (source === 'input') setSpecificModelInput('');
      showModelNotice({ kind: 'info', text: `${cleaned} is already selected for ${providerLabel}.` });
      return;
    }

    // Remember everything so a failed save can be undone.
    const previous = {
      provider: preferredProvider,
      model: modelOverride,
      status,
    };

    // Show the new choice everywhere straight away.
    saveEpochRef.current += 1;
    savingRef.current = true;
    setSavingModelName(cleaned ?? '');
    showModelNotice(null);
    onPreferredProviderChange(providerId);
    onModelOverrideChange?.(cleaned);
    if (status) {
      const optimistic = withProviderModel(status, providerId, cleaned);
      setStatus(optimistic);
      cache?.setModelsStatus(optimistic);
    }

    try {
      const saved = await byokService.setProviderModel(providerId, cleaned);
      const savedModel = saved?.selectedModel ?? cleaned;
      if (savedModel !== cleaned) {
        onModelOverrideChange?.(savedModel);
      }
      if (source === 'input') setSpecificModelInput('');
      const shownModel =
        savedModel ?? providerItem?.serverDefaultModel ?? providerCurrentModel(providerItem);
      showModelNotice({
        kind: 'success',
        text: savedModel
          ? `Model selected: ${providerLabel} · ${savedModel}`
          : `Back to the default ${providerLabel} model${shownModel ? ` (${shownModel})` : ''}`,
      });
      savingRef.current = false;
      // Every open picker, the Settings page and the credits refresh from here.
      window.dispatchEvent(new Event('models-usage:refresh'));
    } catch (error) {
      savingRef.current = false;
      onPreferredProviderChange(previous.provider);
      onModelOverrideChange?.(previous.model);
      if (previous.status) {
        setStatus(previous.status);
        cache?.setModelsStatus(previous.status);
      }
      showModelNotice({
        kind: 'error',
        text: apiErrorMessage(
          error,
          cleaned
            ? `Couldn’t switch to ${cleaned}. Your previous model is still selected.`
            : 'Couldn’t reset the model. Your previous model is still selected.'
        ),
      });
    } finally {
      savingRef.current = false;
      setSavingModelName(null);
    }
  };

  const handleSaveApiKey = async () => {
    const trimmed = apiKeyInput.trim();
    if (trimmed.length < 8) {
      setKeyMessage({ kind: 'error', text: 'Paste a valid API key (at least 8 characters).' });
      return;
    }
    setSavingKey(true);
    setKeyMessage(null);
    try {
      const saved = await byokService.saveKey(keyProvider, trimmed);
      setApiKeyInput('');
      setKeyProvider(saved.provider);
      onPreferredProviderChange(saved.provider);
      onModelOverrideChange?.(null);
      setSpecificModelInput('');
      setKeyMessage({
        kind: 'success',
        text: `${saved.provider.toUpperCase()} key connected (${saved.keyHint}). Select a model in Models anytime.`,
      });
      await refreshModelsStatus();
    } catch (error) {
      setKeyMessage({
        kind: 'error',
        text: apiErrorMessage(error, 'Could not save API key. Check key format and provider.'),
      });
    } finally {
      setSavingKey(false);
    }
  };

  const handleRevokeKey = async (providerId: string) => {
    try {
      await byokService.revokeKey(providerId);
      if (preferredProvider === providerId) {
        onPreferredProviderChange(null);
        onModelOverrideChange?.(null);
        setSpecificModelInput('');
      }
      setKeyMessage({ kind: 'success', text: `Removed ${providerId} API key.` });
      await refreshModelsStatus();
    } catch (error) {
      setKeyMessage({
        kind: 'error',
        text: apiErrorMessage(error, `Could not remove ${providerId} API key.`),
      });
    }
  };

  const detectedProvider = keyProvider === 'auto' ? detectProviderPrefix(apiKeyInput) : null;
  const usage = status?.usage ?? null;
  const topCreditBadge = usage
    ? resolveTopBarCreditBadge(usage, preferredProvider, providers)
    : null;
  const selectedProviderItem =
    preferredProvider !== null
      ? providers.find((item) => item.id === preferredProvider) ?? null
      : null;
  // One value drives the header, the trigger button, the provider row and the chips.
  const effectiveSelectedModel =
    preferredProvider !== null
      ? modelOverride ?? providerCurrentModel(selectedProviderItem)
      : null;
  const hasSavedChoice = Boolean(modelOverride ?? selectedProviderItem?.selectedModel);
  const typedModel = specificModelInput.trim();
  const typedIsActive = Boolean(typedModel) && typedModel === effectiveSelectedModel && hasSavedChoice;

  const openKeyPopover = (providerChoice?: string) => {
    if (providerChoice) {
      setKeyProvider(providerChoice);
    }
    setKeyLayout(computePopoverLayout(keyButtonRef.current, menuPlacement, 360, 320));
    setModelsOpen(false);
    setKeyMessage(null);
    setKeyOpen(true);
  };

  const modelsPositionClass = `${modelsLayout.openUp ? 'bottom-full mb-1.5' : 'top-full mt-1.5'} ${
    modelsLayout.alignRight ? 'right-0' : 'left-0'
  }`;
  const keyPositionClass = `${keyLayout.openUp ? 'bottom-full mb-1.5' : 'top-full mt-1.5'} ${
    keyLayout.alignRight ? 'right-0' : 'left-0'
  }`;

  return (
    <div ref={containerRef} className="relative flex flex-wrap items-center gap-2">
      {/* Models dropdown button */}
      <div className="relative">
        <button
          ref={modelsButtonRef}
          type="button"
          disabled={disabled}
          onClick={() => {
            if (modelsOpen) setModelsOpen(false);
            else openModels();
          }}
          aria-expanded={modelsOpen}
          aria-haspopup="menu"
          aria-label="Models"
          className="flex h-8 cursor-pointer items-center gap-1.5 rounded-md border border-line bg-panel px-2.5 text-xs font-medium text-ink-soft transition-colors duration-150 hover:border-line-strong hover:text-ink disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Cpu className="h-3.5 w-3.5 text-ink-muted" />
          <span className="text-ink-muted">Models</span>
          <span className="text-ink">{activeProviderLabel}</span>
          {effectiveSelectedModel ? (
            <span className="hidden max-w-[120px] truncate text-[10.5px] text-ink-muted sm:inline">
              ({effectiveSelectedModel})
            </span>
          ) : null}
          <span className="rounded bg-subtle px-1.5 py-0.5 text-[10.5px] font-medium text-ink-soft">
            {depthDisplayLabel(depth)}
          </span>
          {topCreditBadge ? (
            <span
              className={`hidden rounded px-1.5 py-0.5 text-[10px] font-medium tabular-nums sm:inline ${topCreditBadge.tone.badgeClass}`}
              title={topCreditBadge.title}
            >
              {topCreditBadge.label}
            </span>
          ) : null}
          {localStatus.available ? (
            <span
              className={`h-1.5 w-1.5 rounded-full ${
                isLocalConnected ? 'bg-emerald-500' : 'bg-ink-muted/50'
              }`}
              title={isLocalConnected ? 'Local fallback connected' : 'Local fallback disconnected'}
            />
          ) : null}
          <ChevronDown
            className={`h-3.5 w-3.5 text-ink-muted transition-transform duration-150 ${
              modelsOpen ? 'rotate-180' : ''
            }`}
          />
        </button>

        {modelsOpen ? (
          <div
            role="menu"
            aria-label="Models and effort levels"
            style={{ maxHeight: `${modelsLayout.maxHeight}px` }}
            className={`absolute z-40 flex w-[min(660px,calc(100vw-2rem))] flex-col overflow-hidden rounded-lg border border-line bg-panel text-xs shadow-xl ${modelsPositionClass}`}
          >
            {/* Compact header */}
            <div className="flex shrink-0 items-center justify-between gap-2 border-b border-line bg-subtle/40 px-3 py-2">
              <div className="flex min-w-0 items-center gap-2">
                <span className="font-medium text-ink">Select model & effort</span>
                <span className="hidden truncate rounded bg-panel px-1.5 py-0.5 text-[10.5px] text-ink-muted sm:inline">
                  {activeProviderLabel}
                  {effectiveSelectedModel ? ` · ${effectiveSelectedModel}` : ''}
                  {` · ${depthDisplayLabel(depth)}`}
                </span>
              </div>
              <button
                type="button"
                aria-label="Done"
                onClick={() => setModelsOpen(false)}
                className="inline-flex h-6 shrink-0 cursor-pointer items-center gap-1 rounded px-1.5 text-[11px] font-medium text-ink-soft transition-colors hover:bg-subtle hover:text-ink"
              >
                <span>Done</span>
                <X className="h-3 w-3" />
              </button>
            </div>

            {/* Responsive 2-column body (scrolls safely on short screens) */}
            <div className="grid min-h-0 flex-1 grid-cols-1 overflow-y-auto overscroll-contain md:grid-cols-[1.2fr_1fr] md:overflow-hidden">
              {/* Left pane: Auto + providers + effort */}
              <div className="flex min-h-0 flex-col p-1.5 md:border-r md:border-line">
                {/* Auto smart router row */}
                <div
                  className={`flex shrink-0 items-center justify-between gap-2 rounded-md px-2 py-1.5 transition-colors ${
                    preferredProvider === null
                      ? 'bg-subtle ring-1 ring-inset ring-line-strong'
                      : 'hover:bg-subtle/60'
                  }`}
                >
                  <button
                    type="button"
                    onClick={() => selectProvider(null, true)}
                    className="flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 text-left"
                  >
                    <span className="w-3.5 shrink-0">
                      {preferredProvider === null ? <Check className="h-3.5 w-3.5 text-accent" /> : null}
                    </span>
                    <div className="min-w-0">
                      <span className="block truncate font-medium text-ink">Auto (Smart Router)</span>
                      <span className="block truncate text-[10px] text-ink-muted">
                        Fastest healthy provider + failover
                      </span>
                    </div>
                  </button>
                  <div role="group" aria-label="Auto effort level" className="flex shrink-0 items-center gap-1">
                    {DEPTH_OPTIONS.map((opt) => {
                      const active = preferredProvider === null && depth === opt.value;
                      return (
                        <button
                          key={opt.value}
                          type="button"
                          aria-label={`Auto ${opt.label}`}
                          onClick={() => {
                            selectProvider(null, true);
                            onDepthChange(opt.value);
                          }}
                          className={`cursor-pointer rounded px-1.5 py-0.5 text-[10.5px] font-medium transition-colors ${
                            active
                              ? 'bg-solid text-on-solid'
                              : 'bg-subtle text-ink-soft hover:text-ink'
                          }`}
                        >
                          {opt.label}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div className="my-1 shrink-0 border-t border-line" />

                {/* Provider list */}
                <div className="min-h-0 flex-1 space-y-0.5 pr-0.5 md:overflow-y-auto md:overscroll-contain">
                  {providers.map((item) => {
                    const isSelected = preferredProvider === item.id;
                    const providerCredit = getProviderCredit(usage, item.id);
                    const isReady = item.configured || (item.isLocal && item.available);
                    const isUnlimited = item.isLocal || item.configuredByok || providerCredit?.unlimited;
                    const creditPct = providerCredit?.remainingPct ?? 100;
                    const creditTone = creditToneClasses(creditPct, Boolean(isUnlimited));
                    const badgeText = item.isLocal
                      ? item.available
                        ? item.defaultModel
                        : 'Not available'
                      : item.configuredByok
                        ? 'Own key'
                        : item.configuredServer
                          ? 'Ready'
                          : 'Needs key';

                    return (
                      <div
                        key={item.id}
                        className={`flex items-center justify-between gap-2 rounded-md px-2 py-1 transition-colors ${
                          isSelected
                            ? 'bg-subtle ring-1 ring-inset ring-line-strong'
                            : 'hover:bg-subtle/60'
                        }`}
                      >
                        <button
                          type="button"
                          aria-label={`Select provider ${item.label}`}
                          onClick={() => selectProvider(item.id, false)}
                          className="flex min-w-0 flex-1 cursor-pointer items-center gap-1.5 text-left"
                        >
                          <span className="w-3.5 shrink-0">
                            {isSelected ? <Check className="h-3.5 w-3.5 text-accent" /> : null}
                          </span>
                          <div className="min-w-0 flex-1">
                            <div className="flex items-center gap-1.5">
                              <span className="truncate font-medium text-ink">{item.label}</span>
                              <span
                                className={`shrink-0 rounded px-1 py-0 text-[10px] ${
                                  isReady
                                    ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                                    : 'bg-subtle text-ink-muted'
                                }`}
                              >
                                {badgeText}
                              </span>
                            </div>
                            <div className="flex items-center justify-between gap-2">
                              {!item.isLocal ? (
                                <span className="min-w-0 truncate text-[10px] text-ink-muted">
                                  {isSelected && effectiveSelectedModel
                                    ? effectiveSelectedModel
                                    : item.defaultModel}
                                </span>
                              ) : (
                                <span className="text-[10px] text-ink-muted">
                                  {item.available ? 'Local runtime' : 'Offline'}
                                </span>
                              )}
                              {isReady && usage ? (
                                isUnlimited ? (
                                  <span className="shrink-0 text-[10px] font-medium text-emerald-700 dark:text-emerald-300">
                                    Unlimited
                                  </span>
                                ) : providerCredit ? (
                                  <span
                                    className="flex shrink-0 items-center gap-1.5"
                                    title={`${item.label}: ${creditPct}% credits remaining (3h: ${providerCredit.shortWindowPct}%, 2d: ${providerCredit.longWindowPct}%)`}
                                  >
                                    <span className="h-1 w-10 overflow-hidden rounded-full bg-subtle">
                                      <span
                                        className={`block h-full rounded-full ${creditTone.barClass}`}
                                        style={{ width: `${creditPct}%` }}
                                      />
                                    </span>
                                    <span className={`text-[10px] font-medium tabular-nums ${creditTone.textClass}`}>
                                      {creditPct}%
                                    </span>
                                  </span>
                                ) : null
                              ) : null}
                            </div>
                          </div>
                        </button>

                        <div
                          role="group"
                          aria-label={`${item.label} effort level`}
                          className="flex shrink-0 items-center gap-1"
                        >
                          {DEPTH_OPTIONS.map((opt) => {
                            const active = isSelected && depth === opt.value;
                            return (
                              <button
                                key={opt.value}
                                type="button"
                                aria-label={`${item.label} ${opt.label}`}
                                onClick={() => {
                                  selectProvider(item.id, true);
                                  onDepthChange(opt.value);
                                }}
                                className={`cursor-pointer rounded px-1.5 py-0.5 text-[10.5px] font-medium transition-colors ${
                                  active
                                    ? 'bg-solid text-on-solid'
                                    : 'bg-subtle text-ink-soft hover:text-ink'
                                }`}
                              >
                                {opt.label}
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>

              {/* Right pane: Specific model picker + Local fallback */}
              <div className="flex min-h-0 flex-col justify-between gap-2.5 border-t border-line bg-subtle/25 p-2.5 md:overflow-y-auto md:overscroll-contain md:border-t-0">
                <div className="rounded-md border border-line bg-panel p-2.5">
                  {preferredProvider !== null ? (
                    <div className="space-y-2">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-[11px] font-medium text-ink">
                          Model for {selectedProviderItem?.label ?? preferredProvider}
                        </span>
                        {hasSavedChoice ? (
                          <button
                            type="button"
                            disabled={savingModel}
                            onClick={() => void handleApplySpecificModel(preferredProvider, null, 'reset')}
                            className="cursor-pointer text-[10.5px] text-ink-muted transition-colors hover:text-ink disabled:cursor-not-allowed disabled:opacity-50"
                          >
                            Reset default
                          </button>
                        ) : null}
                      </div>
                      {effectiveSelectedModel ? (
                        <div
                          className="flex items-center gap-1.5 rounded border border-emerald-500/30 bg-emerald-500/10 px-2 py-1 text-[10.5px]"
                          aria-label="Model in use"
                        >
                          {savingModel ? (
                            <Loader2 className="h-3 w-3 shrink-0 animate-spin text-ink-muted" aria-hidden="true" />
                          ) : (
                            <CircleCheck className="h-3 w-3 shrink-0 text-emerald-600 dark:text-emerald-400" aria-hidden="true" />
                          )}
                          <span className="text-ink-muted">{savingModel ? 'Switching to' : 'In use'}</span>
                          <span className="min-w-0 truncate font-medium text-ink" data-testid="model-in-use">
                            {effectiveSelectedModel}
                          </span>
                          {!hasSavedChoice ? (
                            <span className="shrink-0 text-ink-muted">(default)</span>
                          ) : null}
                        </div>
                      ) : null}
                      {selectedProviderItem?.selectedModel &&
                      selectedProviderItem.selectedModelAvailable === false &&
                      !savingModel ? (
                        <p className="flex items-start gap-1 text-[10.5px] text-amber-700 dark:text-amber-300">
                          <CircleAlert className="mt-px h-3 w-3 shrink-0" aria-hidden="true" />
                          <span>
                            {selectedProviderItem.selectedModel} is no longer offered by{' '}
                            {selectedProviderItem.label}. Pick another model below.
                          </span>
                        </p>
                      ) : null}
                      <div className="flex flex-wrap gap-1" role="group" aria-label={`${selectedProviderItem?.label ?? preferredProvider} models`}>
                        {getSuggestionsForProvider(preferredProvider, effectiveSelectedModel).map((modelName) => {
                          const active = effectiveSelectedModel === modelName;
                          const saving = savingModelName === modelName;
                          return (
                            <button
                              key={modelName}
                              type="button"
                              disabled={savingModel}
                              aria-pressed={active}
                              aria-label={`Select model ${modelName}`}
                              title={active ? `${modelName} is selected` : `Use ${modelName}`}
                              onClick={() =>
                                active && hasSavedChoice
                                  ? showModelNotice({
                                      kind: 'info',
                                      text: `${modelName} is already selected for ${selectedProviderItem?.label ?? preferredProvider}.`,
                                    })
                                  : void handleApplySpecificModel(preferredProvider, modelName)
                              }
                              className={`inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-[10.5px] transition-colors disabled:cursor-wait ${
                                active
                                  ? 'bg-solid font-medium text-on-solid ring-2 ring-emerald-500/40'
                                  : 'border border-line bg-subtle text-ink-soft hover:border-line-strong hover:text-ink disabled:opacity-60'
                              }`}
                            >
                              {saving ? (
                                <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                              ) : active ? (
                                <Check className="h-3 w-3" aria-hidden="true" />
                              ) : null}
                              {modelName}
                            </button>
                          );
                        })}
                      </div>
                      {selectedProviderItem?.modelsSource === 'live' ? (
                        <p className="text-[10px] text-ink-muted">
                          Current models from {selectedProviderItem.label}&apos;s live model list.
                        </p>
                      ) : null}
                      <div className="flex items-center gap-1.5">
                        <input
                          type="text"
                          aria-label="Specific model name"
                          aria-invalid={modelNotice?.kind === 'error' ? true : undefined}
                          value={specificModelInput}
                          disabled={savingModel}
                          onChange={(e) => {
                            setSpecificModelInput(e.target.value);
                            if (modelNotice?.kind === 'error') showModelNotice(null);
                          }}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter') {
                              e.preventDefault();
                              if (!typedModel || typedIsActive) return;
                              void handleApplySpecificModel(preferredProvider, specificModelInput, 'input');
                            }
                          }}
                          placeholder="Or type custom model ID"
                          className={`h-7 min-w-0 flex-1 rounded border bg-subtle px-2 text-[11px] text-ink placeholder:text-ink-muted outline-none disabled:opacity-60 ${
                            modelNotice?.kind === 'error' ? 'border-danger focus:border-danger' : 'border-line focus:border-accent'
                          }`}
                        />
                        <button
                          type="button"
                          disabled={savingModel || !typedModel || typedIsActive}
                          onClick={() =>
                            void handleApplySpecificModel(preferredProvider, specificModelInput, 'input')
                          }
                          className={`inline-flex h-7 shrink-0 cursor-pointer items-center gap-1 rounded px-2 text-[11px] font-medium transition-colors disabled:cursor-not-allowed ${
                            typedIsActive
                              ? 'border border-emerald-500/40 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                              : 'bg-solid text-on-solid hover:bg-solid-hover disabled:opacity-50'
                          }`}
                        >
                          {savingModel && savingModelName === typedModel ? (
                            <>
                              <Loader2 className="h-3 w-3 animate-spin" aria-hidden="true" />
                              Saving…
                            </>
                          ) : typedIsActive ? (
                            <>
                              <Check className="h-3 w-3" aria-hidden="true" />
                              Selected
                            </>
                          ) : (
                            'Use model'
                          )}
                        </button>
                      </div>
                      <div aria-live="polite" role="status" className="min-h-0">
                        {modelNotice ? (
                          <p
                            className={`flex items-start gap-1 rounded px-2 py-1 text-[10.5px] font-medium ${
                              modelNotice.kind === 'error'
                                ? 'bg-danger-soft text-danger'
                                : modelNotice.kind === 'success'
                                  ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                                  : 'bg-subtle text-ink-soft'
                            }`}
                            data-testid="model-notice"
                          >
                            {modelNotice.kind === 'error' ? (
                              <CircleAlert className="mt-px h-3 w-3 shrink-0" aria-hidden="true" />
                            ) : (
                              <CircleCheck className="mt-px h-3 w-3 shrink-0" aria-hidden="true" />
                            )}
                            <span>{modelNotice.text}</span>
                          </p>
                        ) : null}
                      </div>
                      {selectedProviderItem && !selectedProviderItem.configured && !selectedProviderItem.isLocal ? (
                        <div className="flex items-center justify-between gap-2 border-t border-line pt-1.5 text-[10.5px]">
                          <span className="text-ink-muted">
                            Requires your {selectedProviderItem.label} API key.
                          </span>
                          <button
                            type="button"
                            onClick={() => openKeyPopover(selectedProviderItem.id)}
                            className="shrink-0 cursor-pointer font-medium text-accent hover:underline"
                          >
                            Add {selectedProviderItem.label} key
                          </button>
                        </div>
                      ) : null}
                    </div>
                  ) : (
                    <div className="space-y-1">
                      <span className="block text-[11px] font-medium text-ink">
                        Smart model selection
                      </span>
                      <p className="text-[11px] leading-relaxed text-ink-muted">
                        Auto picks the fastest healthy provider with automatic failover. Click any
                        provider on the left to pick a suggested latest model or enter a custom model
                        ID.
                      </p>
                    </div>
                  )}
                </div>

                {/* Local fallback section */}
                <div className="rounded-md border border-line bg-panel p-2.5">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-medium text-ink">
                        <span className="whitespace-nowrap">Local model fallback</span>
                        <span
                          className={`whitespace-nowrap rounded px-1.5 py-0 text-[10px] font-medium ${
                            localStatus.available
                              ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                              : 'bg-subtle text-ink-muted'
                          }`}
                        >
                          {localStatus.available ? 'Available' : 'Not available'}
                        </span>
                      </div>
                      <p className="mt-0.5 text-[10.5px] leading-snug text-ink-muted">
                        {localStatus.available
                          ? `Fallback -> ${localStatus.activeModel ?? localStatus.configuredModel}`
                          : 'Start Ollama locally to use it as last fallback'}
                      </p>
                    </div>

                    <button
                      type="button"
                      disabled={!localStatus.available || togglingLocal}
                      onClick={() => void handleToggleLocalFallback()}
                      className={`inline-flex shrink-0 cursor-pointer items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50 ${
                        isLocalConnected
                          ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                          : 'border-line bg-subtle text-ink-soft hover:border-line-strong hover:text-ink'
                      }`}
                    >
                      {isLocalConnected ? (
                        <PlugZap className="h-3 w-3" />
                      ) : (
                        <Plug className="h-3 w-3" />
                      )}
                      <span>{isLocalConnected ? 'Connected' : 'Disconnected'}</span>
                    </button>
                  </div>
                  {statusError ? <p className="mt-1 text-[10.5px] text-danger">{statusError}</p> : null}
                </div>

                {/* Model-wise AI credits (fixed per account, dual renewal windows) */}
                {usage ? (
                  <div className="rounded-md border border-line bg-panel p-2.5" aria-label="AI credits by model">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[11px] font-medium text-ink">AI credits</span>
                      <div className="flex items-center gap-1.5">
                        <span className="text-[10px] text-ink-muted">Fixed per account</span>
                        <button
                          type="button"
                          onClick={() => void refreshModelsStatus({ live: true })}
                          disabled={refreshingCredits}
                          aria-label="Refresh AI credits"
                          title="Sync live API key balance and response-header limits"
                          className="inline-flex h-5 w-5 items-center justify-center rounded border border-line bg-subtle/60 text-ink-muted transition hover:text-ink disabled:opacity-50"
                        >
                          <RefreshCw
                            className={`h-3 w-3 ${refreshingCredits ? 'animate-spin' : ''}`}
                          />
                        </button>
                      </div>
                    </div>
                    <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px] text-ink-muted">
                      <span>
                        {usage.shortWindowHours ?? 3}h reset in{' '}
                        <strong className="font-medium text-ink-soft">
                          {formatResetCountdown(usage.shortResetsAt ?? usage.resetsAt)}
                        </strong>
                      </span>
                      <span>·</span>
                      <span>
                        {usage.longWindowDays ?? 2}-day reset in{' '}
                        <strong className="font-medium text-ink-soft">
                          {formatResetCountdown(usage.longResetsAt ?? usage.resetsAt)}
                        </strong>
                      </span>
                    </div>

                    {(() => {
                      const credits = usage.providerCredits ?? [];
                      const sharedCredits = credits.filter((item) => item.mode === 'shared');
                      const unlimitedCredits = credits.filter((item) => item.unlimited);
                      return (
                        <>
                          {sharedCredits.length > 0 ? (
                            <div className="mt-2 space-y-2">
                              {sharedCredits.map((credit) => {
                                const tone = creditToneClasses(credit.remainingPct, false);
                                const live = formatLiveQuotaSummary(credit);
                                const reqsToday = credit.requestsToday ?? 0;
                                const toksToday = credit.tokensToday ?? 0;
                                const hasToday = reqsToday > 0 || toksToday > 0;
                                return (
                                  <div key={credit.provider} className="space-y-1">
                                    <div className="flex items-baseline justify-between gap-2 text-[10.5px]">
                                      <span className="flex min-w-0 items-center gap-1.5 font-medium text-ink">
                                        <span className="truncate">
                                          {credit.modelName ? `${credit.label} · ${credit.modelName}` : credit.label}
                                        </span>
                                        <span className="shrink-0 rounded bg-subtle px-1 py-0.5 text-[9px] font-medium text-ink-muted">
                                          {live.badge}
                                        </span>
                                      </span>
                                      <span className={`shrink-0 font-semibold tabular-nums ${tone.textClass}`}>
                                        {credit.remainingPct}%
                                      </span>
                                    </div>
                                    <div className="h-1.5 w-full overflow-hidden rounded-full bg-subtle">
                                      <div
                                        className={`h-full rounded-full transition-all ${tone.barClass}`}
                                        style={{ width: `${credit.remainingPct}%` }}
                                      />
                                    </div>
                                    <div className="flex items-center justify-between text-[9.5px] text-ink-muted">
                                      <span>{usage.shortWindowHours ?? 3}h cycle: {credit.shortWindowPct}%</span>
                                      <span>{usage.longWindowDays ?? 2}-day cycle: {credit.longWindowPct}%</span>
                                    </div>
                                    {live.detail || hasToday ? (
                                      <div className="flex flex-wrap items-center justify-between gap-1 text-[9.5px] text-ink-soft">
                                        {live.detail ? <span>{live.detail}</span> : <span />}
                                        {hasToday ? (
                                          <span className="tabular-nums text-ink-muted">
                                            {reqsToday} {reqsToday === 1 ? 'run' : 'runs'}
                                            {toksToday > 0 ? ` · ${formatCompactTokens(toksToday)} tok` : ''} today
                                          </span>
                                        ) : null}
                                      </div>
                                    ) : null}
                                  </div>
                                );
                              })}
                            </div>
                          ) : (
                            <p className="mt-2 text-[10.5px] text-ink-muted">
                              All active models run with your own API key or Local Ollama.
                            </p>
                          )}

                          {unlimitedCredits.length > 0 ? (
                            <div className="mt-2 space-y-1.5 border-t border-line pt-1.5 text-[10px]">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <span className="text-ink-muted">Own keys &amp; local:</span>
                                {unlimitedCredits.map((credit) => {
                                  const live = formatLiveQuotaSummary(credit);
                                  const reqsToday = credit.requestsToday ?? 0;
                                  const toksToday = credit.tokensToday ?? 0;
                                  const showDetailRow =
                                    credit.mode === 'byok' || live.detail !== null || reqsToday > 0 || toksToday > 0;
                                  if (!showDetailRow) {
                                    return (
                                      <span
                                        key={credit.provider}
                                        className="rounded bg-emerald-500/15 px-1.5 py-0.5 font-medium text-emerald-700 dark:text-emerald-300"
                                      >
                                        {credit.label} ({credit.mode === 'local' ? 'Local' : 'Own key'})
                                      </span>
                                    );
                                  }
                                  return (
                                    <div
                                      key={credit.provider}
                                      className="flex w-full flex-wrap items-center justify-between gap-1 rounded border border-line bg-subtle/40 px-1.5 py-1"
                                    >
                                      <span className="flex items-center gap-1 font-medium text-emerald-700 dark:text-emerald-300">
                                        <span>
                                          {credit.label} ({credit.mode === 'local' ? 'Local' : 'Own key'})
                                        </span>
                                        <span className="rounded bg-emerald-500/15 px-1 py-0.5 text-[9px]">
                                          {live.badge}
                                        </span>
                                      </span>
                                      <span className="tabular-nums text-[9.5px] text-ink-soft">
                                        {[
                                          live.detail,
                                          reqsToday > 0 || toksToday > 0
                                            ? `${reqsToday} ${reqsToday === 1 ? 'run' : 'runs'}${
                                                toksToday > 0 ? ` · ${formatCompactTokens(toksToday)} tok` : ''
                                              } today`
                                            : null,
                                        ]
                                          .filter(Boolean)
                                          .join(' · ') || 'Ready'}
                                      </span>
                                    </div>
                                  );
                                })}
                              </div>
                            </div>
                          ) : null}
                        </>
                      );
                    })()}

                    <p className="mt-2 border-t border-line pt-1.5 text-[10px] leading-snug text-ink-muted">
                      Shared credits are tracked per account. Live API balance and provider header limits sync on open and Refresh.
                    </p>
                  </div>
                ) : null}
              </div>
            </div>
          </div>
        ) : null}
      </div>

      {/* Apply my API key button & popover */}
      <div className="relative">
        <button
          ref={keyButtonRef}
          type="button"
          disabled={disabled}
          onClick={() => {
            if (keyOpen) {
              setKeyOpen(false);
            } else {
              openKeyPopover();
            }
          }}
          aria-expanded={keyOpen}
          className="flex h-8 cursor-pointer items-center gap-1.5 rounded-md border border-line bg-panel px-2.5 text-xs font-medium text-ink-soft transition-colors duration-150 hover:border-line-strong hover:text-ink disabled:cursor-not-allowed disabled:opacity-50"
        >
          <KeyRound className="h-3.5 w-3.5 text-ink-muted" />
          <span>Apply my API key</span>
          {byokCount > 0 ? (
            <span className="rounded bg-emerald-500/15 px-1.5 py-0.5 text-[10.5px] font-medium text-emerald-700 dark:text-emerald-300">
              {byokCount}
            </span>
          ) : null}
        </button>

        {keyOpen ? (
          <div
            role="dialog"
            aria-label="Apply my API key"
            style={{ maxHeight: `${keyLayout.maxHeight}px` }}
            className={`absolute z-40 w-80 max-w-[calc(100vw-2rem)] overflow-y-auto overscroll-contain rounded-lg border border-line bg-panel p-3 text-xs shadow-xl ${keyPositionClass}`}
          >
            <div className="flex items-start justify-between gap-2">
              <div className="min-w-0">
                <p className="font-medium text-ink">Use your own API key</p>
                <p className="mt-0.5 text-[11px] text-ink-muted">Stored encrypted, only for your account.</p>
              </div>
              <div className="flex shrink-0 items-center">
                <button
                  type="button"
                  aria-label="Close API key dialog"
                  onClick={() => setKeyOpen(false)}
                  className="inline-flex h-5 w-5 cursor-pointer items-center justify-center rounded text-ink-muted transition-colors hover:bg-subtle hover:text-ink"
                >
                  <X className="h-3 w-3" />
                </button>
              </div>
            </div>

            <div className="mt-2.5 space-y-2">
              <label className="block">
                <span className="mb-1 block text-[11px] text-ink-muted">Provider</span>
                <select
                  aria-label="API key provider"
                  value={keyProvider}
                  onChange={(e) => setKeyProvider(e.target.value)}
                  className="h-8 w-full rounded-md border border-line bg-subtle px-2 text-xs text-ink outline-none focus:border-accent"
                >
                  {API_KEY_PROVIDER_CHOICES.map((choice) => (
                    <option key={choice.id} value={choice.id}>
                      {choice.label}
                    </option>
                  ))}
                </select>
              </label>

              <label className="block">
                <span className="mb-1 flex items-center justify-between text-[11px] text-ink-muted">
                  <span>API key</span>
                  {detectedProvider ? (
                    <span className="text-emerald-700 dark:text-emerald-300">
                      Detected: {detectedProvider}
                    </span>
                  ) : null}
                </span>
                <input
                  type="password"
                  aria-label="Paste API key"
                  value={apiKeyInput}
                  onChange={(e) => {
                    setApiKeyInput(e.target.value);
                    if (keyMessage) setKeyMessage(null);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      void handleSaveApiKey();
                    }
                  }}
                  placeholder="Paste Gemini, Groq, OpenAI, Claude, or Grok key"
                  className="h-8 w-full rounded-md border border-line bg-subtle px-2.5 text-xs text-ink placeholder:text-ink-muted outline-none focus:border-accent"
                />
              </label>

              <button
                type="button"
                disabled={savingKey || !apiKeyInput.trim()}
                onClick={() => void handleSaveApiKey()}
                className="flex h-8 w-full cursor-pointer items-center justify-center rounded-md bg-solid px-3 text-xs font-medium text-on-solid transition-colors hover:bg-solid-hover disabled:cursor-not-allowed disabled:opacity-50"
              >
                {savingKey ? 'Saving key…' : 'Save & integrate key'}
              </button>

              {keyMessage ? (
                <p
                  className={`text-[11px] ${
                    keyMessage.kind === 'success'
                      ? 'text-emerald-700 dark:text-emerald-300'
                      : 'text-danger'
                  }`}
                >
                  {keyMessage.text}
                </p>
              ) : null}

              {byokCount > 0 ? (
                <div className="border-t border-line pt-2">
                  <span className="block text-[10.5px] font-medium text-ink-muted">
                    Connected keys
                  </span>
                  <div className="mt-1.5 space-y-1">
                    {providers
                      .filter((item) => item.configuredByok)
                      .map((item) => (
                        <div
                          key={item.id}
                          className="flex items-center justify-between rounded bg-subtle px-2 py-1 text-[11px]"
                        >
                          <span className="text-ink">
                            {item.label}{' '}
                            {item.keyHint ? (
                              <span className="text-ink-muted">({item.keyHint})</span>
                            ) : null}
                          </span>
                          <button
                            type="button"
                            onClick={() => void handleRevokeKey(item.id)}
                            aria-label={`Remove ${item.label} key`}
                            className="cursor-pointer text-ink-muted hover:text-danger"
                          >
                            <Trash2 className="h-3 w-3" />
                          </button>
                        </div>
                      ))}
                  </div>
                </div>
              ) : null}
            </div>
          </div>
        ) : null}
      </div>
    </div>
  );
};
