import type {
  AIModelInfo,
  AIModelsRequest,
  AITestRequest,
  AITestResponse,
  ExceptionUpsertRequest,
  ExceptionsListResponse,
  GoldenRunResponse,
  GoldenTest,
  GoldenTestRequest,
  HealthResponse,
  LexiconEntry,
  MeResponse,
  NoteApproveRequest,
  NoteComment,
  NoteCreateRequest,
  NoteCreateResponse,
  NoteDetailResponse,
  NotePatchRequest,
  NoteSuggestResponse,
  NotesListResponse,
  PrefixRule,
  PrefixRuleRequest,
  PreviewRuleRequest,
  PreviewRuleResponse,
  ReviewQueueResponse,
  RulesReadmeResponse,
  ScannerRequest,
  ScannerResponse,
  SeedDiffResponse,
  SettingsUpdateRequest,
  SuffixRule,
  SuffixRuleRequest,
  SyncExportResponse,
  SyncExportTarget,
  TranslateResponse,
  WorkbenchSettings,
} from "./types";

const ADMIN_TOKEN_KEY = "dobhashi_admin_token";

export function getStoredAdminToken(): string {
  try {
    return sessionStorage.getItem(ADMIN_TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

export function setStoredAdminToken(token: string): void {
  try {
    const trimmed = token.trim();
    if (trimmed) {
      sessionStorage.setItem(ADMIN_TOKEN_KEY, trimmed);
    } else {
      sessionStorage.removeItem(ADMIN_TOKEN_KEY);
    }
  } catch {
    // Ignore storage restrictions
  }
}

export class ApiError extends Error {
  status: number;
  detail: string;
  body: unknown;

  constructor(status: number, detail: string, body?: unknown) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.body = body;
  }
}

function buildQuery(params: Record<string, string | number | undefined | null>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && String(v) !== "") {
      sp.set(k, String(v));
    }
  }
  const qs = sp.toString();
  return qs ? `?${qs}` : "";
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (!headers.has("Accept")) {
    headers.set("Accept", "application/json");
  }
  if (init.body !== undefined && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const adminToken = getStoredAdminToken();
  if (adminToken && !headers.has("X-Admin-Token")) {
    headers.set("X-Admin-Token", adminToken);
  }

  const resp = await fetch(path, { ...init, headers });
  const text = await resp.text();
  let parsed: unknown = undefined;
  if (text) {
    try {
      parsed = JSON.parse(text);
    } catch {
      parsed = text;
    }
  }

  if (!resp.ok) {
    let detail = `Request failed (HTTP ${resp.status})`;
    if (parsed && typeof parsed === "object" && "detail" in parsed) {
      const raw = (parsed as { detail?: unknown }).detail;
      if (typeof raw === "string" && raw.trim()) {
        detail = raw;
      } else if (Array.isArray(raw)) {
        detail = raw
          .map((item) =>
            item && typeof item === "object" && "msg" in item
              ? String((item as { msg?: unknown }).msg)
              : String(item),
          )
          .join("; ");
      }
    } else if (typeof parsed === "string" && parsed.trim()) {
      detail = parsed.slice(0, 200);
    }
    throw new ApiError(resp.status, detail, parsed);
  }

  return parsed as T;
}

export const api = {
  // Health, Identity & Core Transliteration
  health: () => request<HealthResponse>("/api/health"),
  me: () => request<MeResponse>("/api/me"),
  translate: (text: string) =>
    request<TranslateResponse>("/api/translate", {
      method: "POST",
      body: JSON.stringify({ text }),
    }),
  previewRule: (payload: PreviewRuleRequest) =>
    request<PreviewRuleResponse>("/api/preview-rule", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // Correction Notes & AI Suggestion Workflow
  listNotes: (params: {
    status?: string;
    error_type?: string;
    flagged_by?: string;
    source_page?: string;
    q?: string;
    limit?: number;
  } = {}) => request<NotesListResponse>(`/api/notes${buildQuery(params)}`),
  getNote: (noteId: number) => request<NoteDetailResponse>(`/api/notes/${noteId}`),
  createNote: (payload: NoteCreateRequest) =>
    request<NoteCreateResponse>("/api/notes", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  patchNote: (noteId: number, payload: NotePatchRequest) =>
    request<{ note: NoteDetailResponse["note"] }>(`/api/notes/${noteId}`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  addNoteComment: (noteId: number, body: string) =>
    request<{ comment: NoteComment }>(`/api/notes/${noteId}/comments`, {
      method: "POST",
      body: JSON.stringify({ body }),
    }),
  suggestNote: (noteId: number) =>
    request<NoteSuggestResponse>(`/api/notes/${noteId}/suggest`, {
      method: "POST",
    }),
  approveNote: (noteId: number, payload: NoteApproveRequest) =>
    request<{
      note: NoteDetailResponse["note"];
      entry: LexiconEntry;
      golden_test: GoldenTest | null;
    }>(`/api/notes/${noteId}/approve`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // Lexicon Exceptions & Review Queue
  listExceptions: (params: { q?: string; origin?: string } = {}) =>
    request<ExceptionsListResponse>(`/api/exceptions${buildQuery(params)}`),
  upsertException: (payload: ExceptionUpsertRequest) =>
    request<{ entry: LexiconEntry }>("/api/exceptions", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  updateExceptionById: (entryId: number, payload: ExceptionUpsertRequest) =>
    request<{ entry: LexiconEntry }>(`/api/exceptions/${entryId}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  importExceptions: (entries: ExceptionUpsertRequest[]) =>
    request<{ imported: number; total: number }>("/api/exceptions/import", {
      method: "POST",
      body: JSON.stringify({ entries }),
    }),
  deleteException: (bnWord: string) =>
    request<{ deleted: boolean; bn_word: string }>(
      `/api/exceptions/${encodeURIComponent(bnWord)}`,
      { method: "DELETE" },
    ),
  getReviewQueue: (limit = 100) =>
    request<ReviewQueueResponse>(`/api/review-queue${buildQuery({ limit })}`),
  clearReviewQueue: () =>
    request<{ cleared: number }>("/api/review-queue", { method: "DELETE" }),
  deleteReviewWord: (bnWord: string) =>
    request<{ deleted: boolean; bn_word: string }>(
      `/api/review-queue/${encodeURIComponent(bnWord)}`,
      { method: "DELETE" },
    ),

  // Affix Rules & Documentation
  listPrefixes: () => request<{ items: PrefixRule[]; total: number }>("/api/rules/prefixes"),
  upsertPrefix: (payload: PrefixRuleRequest) =>
    request<{ rule: PrefixRule }>("/api/rules/prefixes", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  deletePrefix: (bnPrefix: string) =>
    request<{ deleted: boolean; bn_prefix: string }>(
      `/api/rules/prefixes/${encodeURIComponent(bnPrefix)}`,
      { method: "DELETE" },
    ),
  listSuffixes: () => request<{ items: SuffixRule[]; total: number }>("/api/rules/suffixes"),
  upsertSuffix: (payload: SuffixRuleRequest) =>
    request<{ rule: SuffixRule }>("/api/rules/suffixes", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  deleteSuffix: (bnSuffix: string) =>
    request<{ deleted: boolean; bn_suffix: string }>(
      `/api/rules/suffixes/${encodeURIComponent(bnSuffix)}`,
      { method: "DELETE" },
    ),
  rulesReadme: () => request<RulesReadmeResponse>("/api/rules/readme"),

  // Golden Tests Regression Suite
  listGolden: (category?: string) =>
    request<{ items: GoldenTest[]; total: number }>(`/api/golden${buildQuery({ category })}`),
  exportGolden: () =>
    request<{ target: string; items: GoldenTest[]; total: number }>("/api/golden/export"),
  upsertGolden: (payload: GoldenTestRequest) =>
    request<{ test: GoldenTest }>("/api/golden", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  importGolden: (items: GoldenTestRequest[]) =>
    request<{ imported: number; total: number }>("/api/golden/import", {
      method: "POST",
      body: JSON.stringify({ items }),
    }),
  runGolden: () =>
    request<GoldenRunResponse>("/api/golden/run", { method: "POST" }),
  deleteGolden: (testId: number) =>
    request<{ deleted: boolean; id: number }>(`/api/golden/${testId}`, {
      method: "DELETE",
    }),

  // Corpus & Wikipedia Scanner
  scan: (payload: ScannerRequest) =>
    request<ScannerResponse>("/api/scanner/scan", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // Settings & AI Provider Helpers
  getSettings: () => request<{ settings: WorkbenchSettings }>("/api/settings"),
  updateSettings: (payload: SettingsUpdateRequest) =>
    request<{ settings: WorkbenchSettings }>("/api/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    }),
  listAiModels: () => request<{ models: AIModelInfo[] }>("/api/ai/models"),
  fetchAiModels: (payload: AIModelsRequest = {}) =>
    request<{ models: AIModelInfo[] }>("/api/ai/models", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  testAi: (payload: AITestRequest = {}) =>
    request<AITestResponse>("/api/ai/test", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  // Sync Diff & Export
  syncDiff: () => request<SeedDiffResponse>("/api/sync/diff"),
  syncExport: (target: SyncExportTarget) =>
    request<SyncExportResponse>(`/api/sync/export${buildQuery({ target })}`),
};
