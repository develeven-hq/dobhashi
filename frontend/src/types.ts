export type TabId =
  | "translator"
  | "notes"
  | "lexicon"
  | "scanner"
  | "golden"
  | "wiki"
  | "settings";

export type OutputMode = "clean" | "vocalized";
export type OutputFont = "naskh" | "nastaliq";

export type SourceLayer =
  | "whitespace"
  | "punctuation"
  | "protected"
  | "numeral"
  | "phrase"
  | "lexicon"
  | "stem+suffix"
  | "affix+root"
  | "g2p_fallback";

export const WORD_LAYERS: ReadonlySet<string> = new Set<SourceLayer>([
  "phrase",
  "lexicon",
  "stem+suffix",
  "affix+root",
  "g2p_fallback",
]);

export type ErrorType =
  | "wrong_etymology"
  | "wrong_vowel"
  | "bad_affix_split"
  | "g2p_bug"
  | "proper_noun"
  | "phrase"
  | "other";

export interface ErrorTypeOption {
  value: ErrorType;
  label: string;
}

export const ERROR_TYPES: readonly ErrorTypeOption[] = [
  { value: "wrong_etymology", label: "Wrong Etymology" },
  { value: "wrong_vowel", label: "Wrong Vowel" },
  { value: "bad_affix_split", label: "Bad Affix Split" },
  { value: "g2p_bug", label: "G2P Bug" },
  { value: "proper_noun", label: "Proper Noun" },
  { value: "phrase", label: "Phrase" },
  { value: "other", label: "Other" },
] as const;

export type NoteStatus =
  | "open"
  | "ai_ready"
  | "needs_discussion"
  | "resolved"
  | "dismissed";

export type AiTriggerMode = "auto" | "manual";

export interface HealthResponse {
  status: string;
  storage?: string;
  lexicon_count?: number;
  writes_enabled?: boolean;
  requires_admin_token?: boolean;
  auth_mode?: string;
}

export interface MeResponse {
  email: string;
  display_name: string;
  auth_mode: string;
  writes_enabled: boolean;
  requires_admin_token: boolean;
}

export interface TranslationToken {
  original: string;
  clean: string;
  vocalized: string;
  ipa: string;
  source_layer: SourceLayer | string;
  origin: string;
}

export interface TranslateResponse {
  clean: string;
  vocalized: string;
  tokens: TranslationToken[];
  segments: TranslationToken[];
  flagged_words: string[];
}

export interface ResultBundle {
  clean: string;
  vocalized: string;
  tokens: TranslationToken[];
  segments: TranslationToken[];
}

export interface PreviewCandidate {
  save_mode?: "root" | "word";
  bn_word?: string;
  pa_clean?: string;
  pa_vocalized?: string | null;
  ipa?: string;
  origin?: string;
  category?: string;
  allow_suffix_split?: boolean;
  root_bn?: string;
  root_pa_clean?: string;
  root_pa_vocalized?: string | null;
}

export interface PreviewRuleRequest {
  bn_word: string;
  context_sentence?: string;
  candidate: PreviewCandidate;
}

export interface PreviewRuleResponse {
  bn_word: string;
  context_sentence: string;
  candidate: Required<Pick<PreviewCandidate, "bn_word" | "pa_clean" | "pa_vocalized" | "ipa" | "origin" | "category" | "allow_suffix_split">> & { priority: number };
  before: {
    word: ResultBundle;
    context: ResultBundle | null;
  };
  after: {
    word: ResultBundle;
    context: ResultBundle | null;
  };
}

export interface CorrectionNote {
  id: number;
  bn_word: string;
  current_pa_clean: string;
  current_pa_vocalized: string;
  source_layer: string;
  ipa_guess: string;
  context_sentence: string;
  source_page: string;
  error_type: string;
  note: string;
  flagged_by: string;
  flag_count: number;
  status: NoteStatus | string;
  ai_pa_clean: string;
  ai_pa_vocalized: string;
  ai_ipa: string;
  ai_origin: string;
  ai_category: string;
  ai_save_mode: string;
  ai_root_bn: string;
  ai_root_pa_clean: string;
  ai_root_pa_vocalized: string;
  ai_confidence: number | null;
  ai_reasoning: string;
  ai_model: string;
  ai_error: string;
  resolved_bn_word: string;
  resolved_pa_clean: string;
  resolved_by: string;
  resolved_at: string;
  created_at: string;
  updated_at: string;
}

export interface NoteComment {
  id: number;
  note_id: number;
  author_email: string;
  body: string;
  created_at: string;
}

export interface NoteStatusCounts {
  open?: number;
  ai_ready?: number;
  needs_discussion?: number;
  resolved?: number;
  dismissed?: number;
  [key: string]: number | undefined;
}

export interface NotesListResponse {
  items: CorrectionNote[];
  counts: NoteStatusCounts;
  total: number;
}

export interface NoteDetailResponse {
  note: CorrectionNote;
  comments: NoteComment[];
}

export interface NoteCreateRequest {
  bn_word: string;
  context_sentence?: string;
  source_page?: string;
  error_type?: ErrorType | string;
  note?: string;
}

export interface NoteCreateResponse {
  note: CorrectionNote;
  created: boolean;
}

export interface NotePatchRequest {
  status?: NoteStatus | string;
  note?: string;
  error_type?: ErrorType | string;
}

export interface NoteApproveRequest {
  save_mode?: "root" | "word";
  bn_word?: string | null;
  pa_clean?: string | null;
  pa_vocalized?: string | null;
  ipa?: string | null;
  origin?: string | null;
  category?: string | null;
  allow_suffix_split?: boolean;
  priority?: number | null;
  root_bn?: string | null;
  root_pa_clean?: string | null;
  root_pa_vocalized?: string | null;
  add_golden?: boolean;
  golden_bn_input?: string | null;
  golden_expected_clean?: string | null;
  golden_expected_vocalized?: string | null;
  golden_category?: string;
  golden_notes?: string;
}

export interface NoteSuggestResponse {
  note: CorrectionNote;
  suggestion: Record<string, unknown>;
}

export interface LexiconEntry {
  id: number;
  bn_word: string;
  pa_clean: string;
  pa_vocalized: string;
  ipa: string;
  category: string;
  allow_suffix_split: boolean;
  priority: number;
  bn_canonical: string;
  origin: string;
  updated_by: string;
  updated_at: string;
}

export interface ExceptionUpsertRequest {
  bn_word: string;
  pa_clean: string;
  pa_vocalized?: string | null;
  ipa?: string;
  category?: string;
  origin?: string;
  allow_suffix_split?: boolean;
}

export interface ExceptionsListResponse {
  items: LexiconEntry[];
  total: number;
}

export interface ReviewItem {
  bn_word: string;
  auto_output: string;
  ipa_guess: string;
  seen_count: number;
  sample_sentence: string;
}

export interface ReviewQueueResponse {
  items: ReviewItem[];
  total: number;
}

export interface PrefixRule {
  id: number;
  bn_prefix: string;
  pa_prefix: string;
  pa_vocalized_prefix: string;
}

export interface SuffixRule {
  id: number;
  bn_suffix: string;
  pa_suffix: string;
  pa_vocalized_suffix: string;
}

export interface PrefixRuleRequest {
  bn_prefix: string;
  pa_prefix: string;
  pa_vocalized_prefix?: string | null;
}

export interface SuffixRuleRequest {
  bn_suffix: string;
  pa_suffix: string;
  pa_vocalized_suffix?: string | null;
}

export interface RulesReadmeResponse {
  content: string;
  exists: boolean;
}

export interface GoldenTest {
  id: number;
  bn_input: string;
  expected_clean: string;
  expected_vocalized: string;
  category: string;
  notes: string;
  created_by: string;
  created_at: string;
  updated_at: string;
}

export interface GoldenTestRequest {
  bn_input: string;
  expected_clean: string;
  expected_vocalized?: string;
  category?: string;
  notes?: string;
}

export interface GoldenRunResult {
  id: number;
  bn_input: string;
  category: string;
  notes: string;
  expected_clean: string;
  actual_clean: string;
  expected_vocalized: string;
  actual_vocalized: string;
  passed: boolean;
  clean_ok: boolean;
  vocalized_ok: boolean;
}

export interface GoldenRunResponse {
  total: number;
  passed: number;
  failed: number;
  results: GoldenRunResult[];
}

export interface ScannerRequest {
  text?: string;
  wiki_title?: string;
  limit?: number;
}

export interface ScannerItem {
  bn_word: string;
  count: number;
  current_clean: string;
  current_vocalized: string;
  ipa: string;
  context_sentence: string;
  flagged: boolean;
}

export interface ScannerResponse {
  source: string;
  total_tokens: number;
  layer_counts: Record<string, number>;
  coverage_pct: number;
  unique_g2p_count: number;
  items: ScannerItem[];
}

export interface WorkbenchSettings {
  ai_trigger_mode: AiTriggerMode | string;
  ai_base_url: string;
  ai_model: string;
  ai_few_shot_enabled: boolean;
  ai_few_shot_count: number;
  orthography_style_guide: string;
  api_key_configured: boolean;
  api_key_source: "db" | "env" | "none" | string;
  api_key_hint: string;
  api_key_decrypt_error?: boolean;
  updated_by: string;
  updated_at: string;
}

export interface SettingsUpdateRequest {
  ai_trigger_mode?: AiTriggerMode | string;
  ai_base_url?: string;
  ai_model?: string;
  ai_few_shot_enabled?: boolean;
  ai_few_shot_count?: number;
  orthography_style_guide?: string;
  ai_api_key?: string;
  clear_api_key?: boolean;
}

export interface AIModelInfo {
  id: string;
  owned_by: string;
}

export interface AIModelsRequest {
  base_url?: string;
  api_key?: string;
  include_non_chat?: boolean;
}

export interface AITestRequest {
  base_url?: string;
  api_key?: string;
  model?: string;
  verify_chat?: boolean;
}

export interface AITestResponse {
  ok: boolean;
  model: string;
  model_found: boolean;
  models_count: number;
  chat_ok?: boolean;
  chat_reply?: string;
  chat_error?: string;
}

export interface SeedDiffBucket<T> {
  added: T[];
  modified: T[];
  deleted: T[];
}

export interface SeedDiffResponse {
  lexicon: SeedDiffBucket<Record<string, unknown>>;
  prefixes: SeedDiffBucket<Record<string, unknown>>;
  suffixes: SeedDiffBucket<Record<string, unknown>>;
}

export type SyncExportTarget = "lexicon" | "custom" | "affixes" | "golden";

export interface SyncExportResponse {
  target: SyncExportTarget;
  items?: Record<string, unknown>[];
  deleted?: Record<string, unknown>[];
  prefixes?: Record<string, unknown>[];
  suffixes?: Record<string, unknown>[];
  total: number;
}

export type ToastKind = "success" | "info" | "error";

export interface ToastMessage {
  id: number;
  message: string;
  kind: ToastKind;
}
