// @vitest-environment jsdom
import React from 'react';
import '@testing-library/jest-dom/vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ResearchComposer } from '../components/research/ResearchComposer';
import { byokService, type ModelsStatusResponse } from '../services/clientAi.service';
import { ApiError } from '../services/api';
import { DEFAULT_MODEL_STORAGE_KEY, getDefaultModel } from '../lib/defaultModel';

// Fake server: remembers the saved model per provider, like the real one.
let saved: Record<string, string | null> = {};

const makeStatus = (): ModelsStatusResponse => ({
  local: {
    provider: 'ollama',
    available: false,
    connected: false,
    baseUrl: 'http://127.0.0.1:11434',
    configuredModel: 'qwen3.5:9b',
    installedModels: [],
  },
  providers: [
    {
      id: 'gemini',
      label: 'Gemini',
      configuredServer: true,
      configuredByok: false,
      configured: true,
      defaultModel: saved.gemini ?? 'gemini-3.8-flash',
      serverDefaultModel: 'gemini-3.8-flash',
      selectedModel: saved.gemini ?? null,
      availableModels: ['gemini-3.8-flash', 'gemini-3.5-flash-lite', 'gemini-2.5-pro'],
      suggestedModels: ['gemini-3.8-flash', 'gemini-3.5-flash-lite', 'gemini-2.5-pro'],
      modelsSource: 'live',
      isLocal: false,
      available: true,
    },
  ],
  routerOrder: ['gemini'],
  usage: {
    overallRemainingPct: 85,
    providerCredits: [
      {
        provider: 'gemini',
        label: 'Gemini',
        modelName: saved.gemini ?? 'gemini-3.8-flash',
        mode: 'shared',
        unlimited: false,
        remainingPct: 85,
        shortWindowPct: 85,
        longWindowPct: 90,
        shortResetsAt: '2026-12-01T03:00:00Z',
        longResetsAt: '2026-12-02T00:00:00Z',
        shortRemaining: 17,
        shortCap: 20,
        longRemaining: 90,
        longCap: 100,
      },
    ],
    enrolledUsers: 1,
    sharedRequestsUsedToday: 0,
    userDailyRequestCap: 20,
    userRequestsRemainingToday: 20,
    systemPoolTotal: 100,
    systemPoolUsedToday: 0,
    systemPoolRemaining: 100,
    byokRequestsToday: 0,
    localRequestsToday: 0,
    totalRequestsToday: 0,
    totalTokensToday: 0,
    totalRequestsAllTime: 0,
    totalTokensAllTime: 0,
    resetsAt: '2026-12-01T03:00:00Z',
    models: [],
  },
});

const renderComposer = () => {
  const onStart = vi.fn();
  render(<ResearchComposer onStartResearch={onStart} />);
  return onStart;
};

const openPicker = async () => {
  fireEvent.click(screen.getByRole('button', { name: 'Models' }));
  return screen.findByRole('menu', { name: 'Models and effort levels' });
};

describe('model picker stays in sync', () => {
  beforeEach(() => {
    saved = {};
    window.localStorage.clear();
    window.localStorage.setItem(
      DEFAULT_MODEL_STORAGE_KEY,
      JSON.stringify({ provider: 'gemini', model: null })
    );
    vi.spyOn(byokService, 'getModelsStatus').mockImplementation(async () => makeStatus());
    vi.spyOn(byokService, 'setProviderModel').mockImplementation(async (provider, model) => {
      saved[provider] = model;
      return { provider, selectedModel: model };
    });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it('marks the default model as in use before anything is chosen', async () => {
    renderComposer();
    const menu = await openPicker();
    await waitFor(() =>
      expect(within(menu).getByTestId('model-in-use')).toHaveTextContent('gemini-3.8-flash')
    );
    expect(within(menu).getByText('(default)')).toBeInTheDocument();
    expect(within(menu).getByRole('button', { name: 'Select model gemini-3.8-flash' })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
  });

  it('clicking a chip selects it, confirms it, and updates every place', async () => {
    const onStart = renderComposer();
    const menu = await openPicker();
    const chip = await within(menu).findByRole('button', { name: 'Select model gemini-3.5-flash-lite' });
    fireEvent.click(chip);

    await waitFor(() =>
      expect(within(menu).getByTestId('model-notice')).toHaveTextContent(
        'Model selected: Gemini · gemini-3.5-flash-lite'
      )
    );
    expect(byokService.setProviderModel).toHaveBeenCalledWith('gemini', 'gemini-3.5-flash-lite');
    expect(chip).toHaveAttribute('aria-pressed', 'true');
    expect(
      within(menu).getByRole('button', { name: 'Select model gemini-3.8-flash' })
    ).toHaveAttribute('aria-pressed', 'false');
    // Chips keep their order.
    const chipNames = within(menu)
      .getAllByRole('button', { name: /^Select model / })
      .map((el) => el.getAttribute('aria-label'));
    expect(chipNames).toEqual([
      'Select model gemini-3.8-flash',
      'Select model gemini-3.5-flash-lite',
      'Select model gemini-2.5-pro',
    ]);
    expect(within(menu).getByTestId('model-in-use')).toHaveTextContent('gemini-3.5-flash-lite');
    expect(within(menu).getByLabelText('AI credits by model')).toHaveTextContent(
      'Gemini · gemini-3.5-flash-lite'
    );
    expect(screen.getByRole('button', { name: 'Models' })).toHaveTextContent('gemini-3.5-flash-lite');
    expect(getDefaultModel()).toEqual({ provider: 'gemini', model: 'gemini-3.5-flash-lite' });

    fireEvent.click(within(menu).getByRole('button', { name: 'Done' }));
    fireEvent.change(screen.getByLabelText('Research question'), { target: { value: 'What is RAG?' } });
    fireEvent.click(screen.getByRole('button', { name: /Research|Start/ }));
    expect(onStart).toHaveBeenCalledWith(
      expect.objectContaining({ preferredProvider: 'gemini', modelOverride: 'gemini-3.5-flash-lite' })
    );
  });

  it('"Use model" shows Selected for the active model and keeps the choice after a reload', async () => {
    renderComposer();
    let menu = await openPicker();
    const input = within(menu).getByLabelText('Specific model name');
    fireEvent.change(input, { target: { value: 'gemini-2.5-pro' } });
    fireEvent.click(within(menu).getByRole('button', { name: 'Use model' }));
    await waitFor(() => expect(within(menu).getByTestId('model-in-use')).toHaveTextContent('gemini-2.5-pro'));
    expect(within(menu).getByRole('button', { name: 'Select model gemini-2.5-pro' })).toHaveAttribute(
      'aria-pressed',
      'true'
    );

    // Typing the model that is already active: the button says Selected and is disabled.
    fireEvent.change(within(menu).getByLabelText('Specific model name'), {
      target: { value: 'gemini-2.5-pro' },
    });
    const selectedButton = within(menu).getByRole('button', { name: 'Selected' });
    expect(selectedButton).toBeDisabled();

    // "Reload": unmount and mount again.
    cleanup();
    renderComposer();
    menu = await openPicker();
    await waitFor(() => expect(within(menu).getByTestId('model-in-use')).toHaveTextContent('gemini-2.5-pro'));
    expect(within(menu).getByRole('button', { name: 'Select model gemini-2.5-pro' })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
  });

  it('a badly formed model ID shows an error and is not sent', async () => {
    renderComposer();
    const menu = await openPicker();
    fireEvent.change(within(menu).getByLabelText('Specific model name'), {
      target: { value: 'gemini 9 pro?' },
    });
    fireEvent.click(within(menu).getByRole('button', { name: 'Use model' }));
    expect(within(menu).getByTestId('model-notice')).toHaveTextContent('can’t contain spaces');
    expect(byokService.setProviderModel).not.toHaveBeenCalled();
    expect(within(menu).getByTestId('model-in-use')).toHaveTextContent('gemini-3.8-flash');
  });

  it('when the server refuses a model, the old choice comes back and the reason is shown', async () => {
    vi.mocked(byokService.setProviderModel).mockRejectedValueOnce(
      new ApiError('bad', 422, {
        error: {
          code: 'model_not_available',
          message: "'gemini-9-imaginary' is not an available gemini model right now.",
        },
      })
    );
    renderComposer();
    const menu = await openPicker();
    await waitFor(() => expect(within(menu).getByTestId('model-in-use')).toHaveTextContent('gemini-3.8-flash'));
    fireEvent.change(within(menu).getByLabelText('Specific model name'), {
      target: { value: 'gemini-9-imaginary' },
    });
    await act(async () => {
      fireEvent.click(within(menu).getByRole('button', { name: 'Use model' }));
    });
    await waitFor(() =>
      expect(within(menu).getByTestId('model-notice')).toHaveTextContent('not an available gemini model')
    );
    expect(within(menu).getByTestId('model-in-use')).toHaveTextContent('gemini-3.8-flash');
    expect(screen.getByRole('button', { name: 'Models' })).not.toHaveTextContent('gemini-9-imaginary');
    expect(getDefaultModel()).toEqual({ provider: 'gemini', model: null });
  });
});
