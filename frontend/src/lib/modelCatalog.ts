/**
 * Models offered for each provider when the server doesn't send its own list.
 * Keep in step with SUGGESTED_PROVIDER_MODELS in backend/app/services/auth/api_keys.py.
 */
export const SUGGESTED_MODELS_BY_PROVIDER: Record<string, string[]> = {
  gemini: [
    'gemini-3.8-flash',
    'gemini-3.5-flash',
    'gemini-3.5-flash-lite',
    'gemini-flash-latest',
    'gemini-flash-lite-latest',
    'gemini-2.5-pro',
  ],
  groq: ['openai/gpt-oss-120b', 'qwen/qwen3.8-27b', 'openai/gpt-oss-20b'],
  openai: ['gpt-6-luna', 'gpt-6.2-sol', 'gpt-6.1-terra', 'gpt-6.2-astra'],
  claude: ['claude-haiku-5-5', 'claude-sonnet-5-5', 'claude-opus-5-5'],
  grok: ['grok-4.3', 'grok-4.7', 'grok-4.20-0309-non-reasoning'],
  openrouter: [
    'openrouter/free',
    'google/gemma-4-31b-it:free',
    'nvidia/nemotron-3.5-super-vl:free',
    'nvidia/nemotron-3-ultra-550b-a55b:free',
  ],
  cerebras: ['gpt-oss-120b', 'qwen-3.8-27b'],
  mistral: ['mistral-small-latest', 'mistral-medium-latest', 'mistral-large-latest'],
  vultr: [
    'deepseek-v4.1-flash-1017',
    'glm-5.3-flash',
    'qwen3.8-flash-next',
    'minimax-m3.1-flash',
    'mimo-v2.6-flash',
  ],
  ollama: ['qwen3.5:9b', 'llama3.2:3b', 'qwen2.5:3b'],
};

/** Same rule as the server (backend/app/providers/base.py validate_model_name). */
const GENERAL_MODEL_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._:/-]*$/;
const GEMINI_MODEL_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;

/** Returns a message when a typed model ID can't be right, or null when it looks fine. */
export const modelIdProblem = (providerId: string, modelId: string): string | null => {
  const cleaned = modelId.trim();
  if (!cleaned) return 'Type a model ID first.';
  if (cleaned.length > 128) return 'That model ID is too long (128 characters max).';
  if (/\s/.test(cleaned)) return 'Model IDs can’t contain spaces.';
  if (cleaned.includes('..') || cleaned.includes('//') || /[/.:]$/.test(cleaned)) {
    return 'That doesn’t look like a model ID. Check for a stray "/", "." or ":".';
  }
  const pattern = providerId === 'gemini' ? GEMINI_MODEL_ID_RE : GENERAL_MODEL_ID_RE;
  if (!pattern.test(cleaned)) {
    return providerId === 'gemini'
      ? 'Gemini model IDs start with a letter or number and use only letters, numbers, ".", "_" and "-".'
      : 'Model IDs start with a letter or number and use only letters, numbers, ".", "_", "-", ":" and "/".';
  }
  return null;
};
