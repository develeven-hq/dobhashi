import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import type {
  AIModelInfo,
  AiTriggerMode,
  HealthResponse,
  MeResponse,
  ToastKind,
  WorkbenchSettings,
} from "../types";

// Canonical default matching db.py DEFAULT_ORTHOGRAPHY_STYLE_GUIDE
const DEFAULT_STYLE_GUIDE = `Dobhashi (Bengali-to-Perso-Arabic / Urdu-Shahmukhi Unicode) Orthography Style Guide:
1. Aspirated stops: base consonant + Do-Chashmi He (ھ, U+06BE): খ→کھ, ঘ→گھ, ছ→چھ, ঝ→جھ, ঠ→ٹھ, ঢ→ڈھ, থ→تھ, ধ→دھ, ফ→پھ, ভ→بھ, ঢ়→ڑھ.
2. Retroflexes & flaps: ট→ٹ, ড→ڈ, ড়→ڑ.
3. Nasalization (chandrabindu ঁ): Noon Ghunna (ں, U+06BA).
4. Sibilants: /ʃ/→ش; assimilated /s/ before dental/alveolar consonants (ত, থ, ন, র, ল)→س.
5. Etymological Perso-Arabic loans: preserve authentic Arabic/Persian consonants (ق, خ, غ, ف, ز/ذ/ض/ظ, ع, ح, ص/ث, ط) in curated lexicon entries instead of naive phonetic fallbacks.
6. Word-initial vowels (Alif carrier ا): আ→آ, অ→ا (اَ vocalized), ই/ঈ→ای (اِی, or اِ before geminate/cluster), উ/ঊ→او (اُو, or اُ before geminate/cluster), এ→اے, অ্যা→اے (اَے), ও→او, ঐ→اوئی, ঔ→اوؤ.
7. Medial & final vowels: clean mode omits short medial /ɔ/ (natural abjad); vocalized mode uses explicit zabar (َ), zer (ِ), pesh (ُ), and tashdid (ّ). Word-final /ɔ/→ہ (َہ), word-final /e/ and vowel-final glide /j/→ے. Vowel hiatus uses hamza carriers (ئی, ؤ, ئے).
8. Conjuncts & gemination: medial য-ফলা, ব-ফলা, and ম-ফলা (except after গ, ঙ, ট, ণ, ন, ম, ল) geminate the consonant (ّ in vocalized mode). Initial ক্ষ→کھ, medial ক্ষ→کّھ. Initial জ্ঞ→/gæ̃/, medial জ্ঞ→/ggɔ̃/ (or /ggæ̃/ before া).
9. Normalization & affixes: apply NFC + precomposed nukta forms (য় U+09DF, ড় U+09DC, ঢ় U+09DD) and fold Bangla Academy vowel variants (ী→ি, ূ→ু, ঈ→ই, ঊ→উ) for lookup. Keep productive Perso-Arabic prefixes (বে-, বদ-, না-, গর-, লা-, খোশ-, হাম-) and attach Bengali suffixes cleanly (using ZWNJ U+200C where needed).`;

interface SettingsTabProps {
  me: MeResponse | null;
  settings: WorkbenchSettings | null;
  writesEnabled: boolean;
  onSettingsChanged: (next: WorkbenchSettings) => void;
  onToast: (message: string, kind?: ToastKind) => void;
}

interface TestResultState {
  ok: boolean;
  latencyMs: number;
  model: string;
  modelFound?: boolean;
  modelsCount?: number;
  chatOk?: boolean;
  chatReply?: string;
  chatError?: string;
  error?: string;
}

const DEFAULT_AI_BASE_URL = "https://integrate.api.nvidia.com/v1";
const DEFAULT_AI_MODEL = "nvidia/nemotron-3.5-lightning-30b-a3b";

function normalizeUrlForCompare(raw: string): string {
  return raw.trim().replace(/\/+$/, "").toLowerCase();
}

export function SettingsTab({
  me,
  settings: initialSettings,
  writesEnabled,
  onSettingsChanged,
  onToast,
}: SettingsTabProps) {
  const [loadedSettings, setLoadedSettings] = useState<WorkbenchSettings | null>(initialSettings);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [loading, setLoading] = useState(!initialSettings);

  const [triggerMode, setTriggerMode] = useState<AiTriggerMode>(
    initialSettings?.ai_trigger_mode === "manual" ? "manual" : "auto",
  );
  const [baseUrl, setBaseUrl] = useState(
    initialSettings?.ai_base_url || DEFAULT_AI_BASE_URL,
  );
  const [apiKeyInput, setApiKeyInput] = useState("");
  const [model, setModel] = useState(initialSettings?.ai_model || "");
  const [fewShotEnabled, setFewShotEnabled] = useState(
    initialSettings?.ai_few_shot_enabled ?? true,
  );
  const [fewShotCount, setFewShotCount] = useState(initialSettings?.ai_few_shot_count ?? 12);
  const [styleGuide, setStyleGuide] = useState(
    initialSettings?.orthography_style_guide || DEFAULT_STYLE_GUIDE,
  );

  const [models, setModels] = useState<AIModelInfo[]>([]);
  const [modelFilter, setModelFilter] = useState("");
  const [modelsLoading, setModelsLoading] = useState(false);
  const [modelsError, setModelsError] = useState("");

  const [saving, setSaving] = useState(false);
  const [clearingKey, setClearingKey] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<TestResultState | null>(null);
  const [saveError, setSaveError] = useState("");
  const userEditedRef = useRef(false);

  const hydrateFromSettings = useCallback((s: WorkbenchSettings) => {
    setLoadedSettings(s);
    setTriggerMode(s.ai_trigger_mode === "manual" ? "manual" : "auto");
    setBaseUrl(s.ai_base_url || DEFAULT_AI_BASE_URL);
    setModel(s.ai_model || "");
    setFewShotEnabled(Boolean(s.ai_few_shot_enabled));
    setFewShotCount(Math.min(24, Math.max(0, Number(s.ai_few_shot_count ?? 12))));
    setStyleGuide(s.orthography_style_guide || DEFAULT_STYLE_GUIDE);
    userEditedRef.current = false;
  }, []);

  useEffect(() => {
    let active = true;
    const loadAll = async () => {
      try {
        const [settingsRes, healthRes] = await Promise.all([
          api.getSettings(),
          api.health().catch(() => null),
        ]);
        if (!active) return;
        if (!userEditedRef.current) {
          hydrateFromSettings(settingsRes.settings);
        } else {
          setLoadedSettings(settingsRes.settings);
        }
        onSettingsChanged(settingsRes.settings);
        if (healthRes) setHealth(healthRes);
      } catch (err: unknown) {
        if (!active) return;
        const msg = err instanceof Error ? err.message : "Failed to load settings.";
        onToast(msg, "error");
      } finally {
        if (active) setLoading(false);
      }
    };
    void loadAll();
    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const isDirty = useMemo(() => {
    if (!loadedSettings) return false;
    const savedMode: AiTriggerMode =
      loadedSettings.ai_trigger_mode === "manual" ? "manual" : "auto";
    const savedFewShotCount = Math.min(
      24,
      Math.max(0, Number(loadedSettings.ai_few_shot_count ?? 12)),
    );
    return (
      triggerMode !== savedMode ||
      normalizeUrlForCompare(baseUrl) !==
        normalizeUrlForCompare(loadedSettings.ai_base_url || DEFAULT_AI_BASE_URL) ||
      model.trim() !== (loadedSettings.ai_model || "").trim() ||
      fewShotEnabled !== Boolean(loadedSettings.ai_few_shot_enabled) ||
      fewShotCount !== savedFewShotCount ||
      styleGuide !== (loadedSettings.orthography_style_guide || DEFAULT_STYLE_GUIDE) ||
      apiKeyInput.trim().length > 0
    );
  }, [
    loadedSettings,
    triggerMode,
    baseUrl,
    model,
    fewShotEnabled,
    fewShotCount,
    styleGuide,
    apiKeyInput,
  ]);

  const filteredModels = useMemo(() => {
    const q = modelFilter.trim().toLowerCase();
    if (!q) return models;
    return models.filter(
      (m) => m.id.toLowerCase().includes(q) || m.owned_by.toLowerCase().includes(q),
    );
  }, [models, modelFilter]);

  const urlChangeRequiresNewKey = useMemo(() => {
    const source = loadedSettings?.api_key_source;
    if (source !== "db" && source !== "env") return false;
    const oldUrl = normalizeUrlForCompare(loadedSettings?.ai_base_url || "");
    const nextUrl = normalizeUrlForCompare(baseUrl);
    if (!oldUrl || !nextUrl || oldUrl === nextUrl || apiKeyInput.trim()) return false;
    if (source === "env") {
      return nextUrl !== normalizeUrlForCompare(DEFAULT_AI_BASE_URL);
    }
    return true;
  }, [loadedSettings, baseUrl, apiKeyInput]);

  const handleSave = async (ev: FormEvent) => {
    ev.preventDefault();
    if (!writesEnabled) return;
    setSaveError("");

    if (urlChangeRequiresNewKey) {
      setSaveError(
        loadedSettings?.api_key_source === "env"
          ? "Changing Base URL away from the default NVIDIA NIM endpoint while using an env-backed API key requires entering a new API key."
          : "Changing Base URL while a DB-stored API key is saved requires entering a new API key or clearing the saved key first.",
      );
      return;
    }

    setSaving(true);
    try {
      const payload: {
        ai_trigger_mode: AiTriggerMode;
        ai_base_url: string;
        ai_model: string;
        ai_few_shot_enabled: boolean;
        ai_few_shot_count: number;
        orthography_style_guide: string;
        ai_api_key?: string;
      } = {
        ai_trigger_mode: triggerMode,
        ai_base_url: baseUrl.trim(),
        ai_model: model.trim(),
        ai_few_shot_enabled: fewShotEnabled,
        ai_few_shot_count: fewShotCount,
        orthography_style_guide: styleGuide,
      };
      if (apiKeyInput.trim()) {
        payload.ai_api_key = apiKeyInput.trim();
      }
      const res = await api.updateSettings(payload);
      hydrateFromSettings(res.settings);
      onSettingsChanged(res.settings);
      setApiKeyInput("");
      onToast("Settings saved", "success");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to save settings.";
      setSaveError(msg);
      onToast(msg, "error");
    } finally {
      setSaving(false);
    }
  };

  const handleClearKey = async () => {
    if (!writesEnabled) return;
    const confirmed = window.confirm(
      "Clear the database-saved AI API key? Environment fallback (if configured) will still be used.",
    );
    if (!confirmed) return;

    setClearingKey(true);
    setSaveError("");
    try {
      const res = await api.updateSettings({ clear_api_key: true });
      hydrateFromSettings(res.settings);
      onSettingsChanged(res.settings);
      setApiKeyInput("");
      onToast("Saved API key cleared", "info");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to clear saved API key.";
      onToast(msg, "error");
    } finally {
      setClearingKey(false);
    }
  };

  const handleFetchModels = async () => {
    setModelsLoading(true);
    setModelsError("");
    try {
      const res = writesEnabled
        ? await api.fetchAiModels({
            base_url: baseUrl.trim() || undefined,
            api_key: apiKeyInput.trim() || undefined,
          })
        : await api.listAiModels();
      setModels(res.models);
      onToast(`Loaded ${res.models.length} chat models`, "info");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to fetch models.";
      setModelsError(msg);
      onToast(msg, "error");
    } finally {
      setModelsLoading(false);
    }
  };

  const handleTestConnection = async () => {
    if (!writesEnabled) return;
    setTesting(true);
    setTestResult(null);
    const start = performance.now();
    try {
      const res = await api.testAi({
        base_url: baseUrl.trim() || undefined,
        api_key: apiKeyInput.trim() || undefined,
        model: model.trim() || undefined,
        verify_chat: true,
      });
      const latencyMs = Math.round(performance.now() - start);
      setTestResult({
        ok: res.ok,
        latencyMs,
        model: res.model,
        modelFound: res.model_found,
        modelsCount: res.models_count,
        chatOk: res.chat_ok,
        chatReply: res.chat_reply,
        chatError: res.chat_error,
        error: res.ok ? undefined : res.chat_error || "Chat completion probe failed.",
      });
      if (res.ok) {
        onToast(`AI connection & chat probe OK (${latencyMs} ms)`, "success");
      } else {
        onToast(res.chat_error || "Selected model failed chat completion test.", "error");
      }
    } catch (err: unknown) {
      const latencyMs = Math.round(performance.now() - start);
      const msg = err instanceof Error ? err.message : "AI connection test failed.";
      setTestResult({
        ok: false,
        latencyMs,
        model: model.trim(),
        error: msg,
      });
      onToast(msg, "error");
    } finally {
      setTesting(false);
    }
  };

  const handleResetStyleGuide = () => {
    userEditedRef.current = true;
    setStyleGuide(DEFAULT_STYLE_GUIDE);
    onToast("Style guide reset to default (click Save Settings to persist)", "info");
  };

  const keySource = loadedSettings?.api_key_source || "none";
  const keyHint = loadedSettings?.api_key_hint || "";

  if (loading && !loadedSettings) {
    return (
      <div className="card">
        <div className="card-body">
          <div className="empty-state">Loading workbench settings…</div>
        </div>
      </div>
    );
  }

  return (
    <form className="workbench-stack" onSubmit={(ev) => void handleSave(ev)}>
      {!writesEnabled && (
        <div className="popover-readonly-note">
          Read-only mode is active. Settings and AI connection testing are disabled.
        </div>
      )}

      {saveError && <div className="popover-error">{saveError}</div>}

      {writesEnabled && isDirty && (
        <div className="settings-unsaved-bar" role="status">
          <span>
            You have <strong>unsaved changes</strong> (active model:{" "}
            <code>{model.trim() || "(none)"}</code>). Save before switching tabs.
          </span>
          <div className="settings-unsaved-actions">
            <button
              type="button"
              className="btn btn-sm"
              disabled={saving}
              onClick={() => {
                if (loadedSettings) {
                  hydrateFromSettings(loadedSettings);
                  setApiKeyInput("");
                  setSaveError("");
                }
              }}
            >
              Discard
            </button>
            <button
              type="submit"
              className="btn btn-primary btn-sm"
              disabled={saving}
            >
              {saving ? "Saving…" : "Save Settings"}
            </button>
          </div>
        </div>
      )}

      <div className="split-grid">
        {/* AI Provider & Credentials */}
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">AI Provider &amp; Trigger Mode</h2>
            <span
              className={`badge ${
                keySource === "db"
                  ? "badge-lexicon"
                  : keySource === "env"
                    ? "badge-phrase"
                    : "badge-protected"
              }`}
            >
              Key: {keySource.toUpperCase()}
              {keyHint ? ` ${keyHint}` : ""}
            </span>
          </div>
          <div className="card-body">
            <div className="field">
              <label>AI Trigger Mode</label>
              <div className="segmented" role="group" aria-label="AI trigger mode">
                <button
                  type="button"
                  disabled={!writesEnabled}
                  className={triggerMode === "auto" ? "active" : ""}
                  onClick={() => {
                    userEditedRef.current = true;
                    setTriggerMode("auto");
                  }}
                >
                  Auto on flag
                </button>
                <button
                  type="button"
                  disabled={!writesEnabled}
                  className={triggerMode === "manual" ? "active" : ""}
                  onClick={() => {
                    userEditedRef.current = true;
                    setTriggerMode("manual");
                  }}
                >
                  On-demand
                </button>
              </div>
              <span className="status-note">
                {triggerMode === "auto"
                  ? "Flagging a word immediately requests an AI suggestion in the background."
                  : "Flagged words stay Open until you click Run AI inside Notes or Scanner."}
              </span>
            </div>

            <div className="field">
              <label htmlFor="settings-base-url">OpenAI-Compatible Base URL</label>
              <input
                id="settings-base-url"
                type="url"
                className="input-mono"
                disabled={!writesEnabled}
                placeholder="https://integrate.api.nvidia.com/v1"
                value={baseUrl}
                onChange={(ev) => {
                  userEditedRef.current = true;
                  setBaseUrl(ev.target.value);
                  setModels([]);
                  setModelsError("");
                  setTestResult(null);
                }}
              />
              {urlChangeRequiresNewKey && (
                <div className="popover-readonly-note">
                  {loadedSettings?.api_key_source === "env" ? (
                    <>
                      Changing Base URL away from the default NVIDIA NIM endpoint while using an
                      env-backed API key requires entering a new API key below.
                    </>
                  ) : (
                    <>
                      Changing Base URL while a DB-saved key exists requires re-entering a new API
                      key below or clicking <strong>Clear Saved Key</strong> first.
                    </>
                  )}
                </div>
              )}
            </div>

            <div className="field">
              <label htmlFor="settings-api-key">API Key (Write-Only)</label>
              <input
                id="settings-api-key"
                type="password"
                className="input-mono"
                autoComplete="new-password"
                disabled={!writesEnabled}
                placeholder={
                  loadedSettings?.api_key_configured
                    ? "Leave blank to keep existing key"
                    : "Enter provider API key"
                }
                value={apiKeyInput}
                onChange={(ev) => {
                  userEditedRef.current = true;
                  setApiKeyInput(ev.target.value);
                }}
              />
              {loadedSettings?.api_key_decrypt_error && (
                <div className="popover-error">
                  Saved key could not be decrypted with the current server secret. Please re-enter
                  or clear it.
                </div>
              )}
              <div className="settings-key-row">
                <span className="status-note">
                  Source: <strong>{keySource}</strong>
                  {keyHint ? ` (${keyHint})` : ""} — raw secrets are never returned by the API.
                </span>
                {keySource === "db" && (
                  <button
                    type="button"
                    className="btn btn-danger btn-sm"
                    disabled={!writesEnabled || clearingKey}
                    onClick={() => void handleClearKey()}
                  >
                    {clearingKey ? "Clearing…" : "Clear Saved Key"}
                  </button>
                )}
              </div>
            </div>

            <div className="form-actions">
              <button
                type="button"
                className="btn"
                disabled={!writesEnabled || testing}
                onClick={() => void handleTestConnection()}
              >
                {testing ? "Testing…" : "Test AI Connection"}
              </button>
              <button
                type="submit"
                className="btn btn-primary"
                disabled={!writesEnabled || saving || !isDirty}
              >
                {saving ? "Saving…" : "Save Settings"}
              </button>
            </div>

            {testResult && (
              <div
                className={`settings-test-result${testResult.ok ? " ok" : " error"}`}
                role="status"
              >
                <div className="settings-test-head">
                  <strong>{testResult.ok ? "Connection & Model OK" : "Connection / Model Failed"}</strong>
                  <span className="cell-ipa">{testResult.latencyMs} ms</span>
                </div>
                {testResult.modelsCount !== undefined && (
                  <div className="status-note">
                    Discovered <strong>{testResult.modelsCount}</strong> chat models · Selected
                    model{" "}
                    <code>{testResult.model || "(none)"}</code>:{" "}
                    <strong>{testResult.modelFound ? "found" : "not listed"}</strong>
                    {testResult.chatOk && (
                      <>
                        {" "}· Chat probe: <strong>OK</strong>
                      </>
                    )}
                  </div>
                )}
                {!testResult.ok && (
                  <div className="status-note error">
                    {testResult.chatError || testResult.error}
                  </div>
                )}
                {testResult.ok && isDirty && (
                  <div className="status-note">
                    Click <strong>Save Settings</strong> to apply this configuration to Notes &amp; Scanner.
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        {/* Model Selection */}
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">Model Selection</h2>
            <button
              type="button"
              className="btn btn-sm"
              disabled={modelsLoading}
              onClick={() => void handleFetchModels()}
            >
              {modelsLoading ? "Fetching…" : "Fetch Models"}
            </button>
          </div>
          <div className="card-body">
            <div className="field">
              <label htmlFor="settings-model-custom">Active Model ID (Custom Fallback)</label>
              <input
                id="settings-model-custom"
                type="text"
                className="input-mono"
                disabled={!writesEnabled}
                placeholder={DEFAULT_AI_MODEL}
                value={model}
                onChange={(ev) => {
                  userEditedRef.current = true;
                  setModel(ev.target.value);
                }}
              />
            </div>

            <div className="field">
              <label htmlFor="settings-model-filter">Search Discovered Models</label>
              <input
                id="settings-model-filter"
                type="text"
                placeholder="Filter by model ID or owner…"
                value={modelFilter}
                onChange={(ev) => setModelFilter(ev.target.value)}
                disabled={models.length === 0}
              />
            </div>

            {modelsError && <div className="popover-error">{modelsError}</div>}

            {models.length === 0 ? (
              <div className="settings-models-empty">
                Click <strong>Fetch Models</strong> to load chat-capable models from the provider
                above (Nemotron chat models are pinned at the top; embeddings &amp; guards are
                filtered out).
              </div>
            ) : (
              <div className="settings-models-list" role="listbox" aria-label="Available AI models">
                {filteredModels.length === 0 ? (
                  <div className="empty-state">No models match “{modelFilter}”.</div>
                ) : (
                  filteredModels.map((item) => {
                    const selected = model.trim() === item.id;
                    const isNemotron = item.id.toLowerCase().includes("nemotron");
                    return (
                      <button
                        key={item.id}
                        type="button"
                        role="option"
                        aria-selected={selected}
                        disabled={!writesEnabled}
                        className={`settings-model-option${selected ? " selected" : ""}`}
                        onClick={() => {
                          userEditedRef.current = true;
                          setModel(item.id);
                          setTestResult(null);
                        }}
                      >
                        <span className="settings-model-id">{item.id}</span>
                        <span className="settings-model-meta">
                          {isNemotron && <span className="badge badge-lexicon">pinned</span>}
                          <span className="cell-ipa">{item.owned_by || "provider"}</span>
                        </span>
                      </button>
                    );
                  })
                )}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Orthography Style Guide & Few-Shot */}
      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Orthography Style Guide &amp; Few-Shot Prompting</h2>
          <button
            type="button"
            className="btn btn-sm"
            disabled={!writesEnabled}
            onClick={handleResetStyleGuide}
          >
            Reset to Default
          </button>
        </div>
        <div className="card-body">
          <div className="settings-fewshot-row">
            <label className="checkbox-field">
              <input
                type="checkbox"
                disabled={!writesEnabled}
                checked={fewShotEnabled}
                onChange={(ev) => {
                  userEditedRef.current = true;
                  setFewShotEnabled(ev.target.checked);
                }}
              />
              <span>Include few-shot lexicon examples in AI prompts</span>
            </label>

            <label className="slider-wrap settings-count-slider">
              <span>Examples: <strong>{fewShotCount}</strong></span>
              <input
                type="range"
                min={0}
                max={24}
                step={1}
                disabled={!writesEnabled || !fewShotEnabled}
                value={fewShotCount}
                onChange={(ev) => {
                  userEditedRef.current = true;
                  setFewShotCount(Number(ev.target.value));
                }}
              />
            </label>
          </div>

          <div className="field">
            <label htmlFor="settings-style-guide">System Orthography Style Guide</label>
            <textarea
              id="settings-style-guide"
              className="settings-style-textarea"
              disabled={!writesEnabled}
              rows={10}
              value={styleGuide}
              onChange={(ev) => {
                userEditedRef.current = true;
                setStyleGuide(ev.target.value);
              }}
            />
          </div>

          <div className="input-footer">
            <span className="status-note">
              {loadedSettings?.updated_at
                ? `Last updated by ${loadedSettings.updated_by || "system"} · ${new Date(
                    loadedSettings.updated_at,
                  ).toLocaleString()}`
                : "Using default settings"}
            </span>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={!writesEnabled || saving}
            >
              {saving ? "Saving…" : "Save Settings"}
            </button>
          </div>
        </div>
      </div>

      {/* System Info */}
      <div className="card">
        <div className="card-header">
          <h2 className="card-title">System Info (Read-Only)</h2>
        </div>
        <div className="card-body">
          <div className="sysinfo-grid">
            <div className="sysinfo-item">
              <span className="preview-label">Status</span>
              <span className="cell-ipa">{health?.status || "—"}</span>
            </div>
            <div className="sysinfo-item">
              <span className="preview-label">Storage Backend</span>
              <span className="cell-ipa">{health?.storage || "—"}</span>
            </div>
            <div className="sysinfo-item">
              <span className="preview-label">Lexicon Entries</span>
              <span className="cell-ipa">
                {health?.lexicon_count !== undefined ? health.lexicon_count.toLocaleString() : "—"}
              </span>
            </div>
            <div className="sysinfo-item">
              <span className="preview-label">Writes Enabled</span>
              <span className="cell-ipa">{writesEnabled ? "yes" : "no (read-only)"}</span>
            </div>
            <div className="sysinfo-item">
              <span className="preview-label">Signed-in User</span>
              <span className="cell-ipa">{me?.email || "—"}</span>
            </div>
            <div className="sysinfo-item">
              <span className="preview-label">Auth Mode</span>
              <span className="cell-ipa">{me?.auth_mode || health?.auth_mode || "—"}</span>
            </div>
          </div>
        </div>
      </div>
    </form>
  );
}
