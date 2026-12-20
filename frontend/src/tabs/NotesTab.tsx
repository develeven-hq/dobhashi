import {
  type FormEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { ApiError, api } from "../api";
import {
  ERROR_TYPES,
  type CorrectionNote,
  type NoteApproveRequest,
  type NoteComment,
  type NoteStatus,
  type NoteStatusCounts,
  type PreviewRuleResponse,
  type ToastKind,
} from "../types";

interface NotesTabProps {
  initialSourcePage?: string;
  writesEnabled: boolean;
  onNotesChanged: () => void;
  onCountsUpdated?: (counts: NoteStatusCounts) => void;
  onClearSourceFilter?: () => void;
  onToast: (message: string, kind?: ToastKind) => void;
}

type StatusFilter = "active" | "all" | NoteStatus;

interface StatusFilterDef {
  id: StatusFilter;
  label: string;
}

const STATUS_FILTERS: readonly StatusFilterDef[] = [
  { id: "active", label: "Active" },
  { id: "open", label: "Open" },
  { id: "ai_ready", label: "AI Ready" },
  { id: "needs_discussion", label: "Needs Discussion" },
  { id: "resolved", label: "Resolved" },
  { id: "dismissed", label: "Dismissed" },
  { id: "all", label: "All" },
] as const;

const STATUS_LABELS: Record<string, string> = {
  open: "Open",
  ai_ready: "AI Ready",
  needs_discussion: "Needs Discussion",
  resolved: "Resolved",
  dismissed: "Dismissed",
};

const ERROR_TYPE_LABELS: Record<string, string> = Object.fromEntries(
  ERROR_TYPES.map((e) => [e.value, e.label]),
);

const ORIGIN_OPTIONS = [
  "arabic",
  "persian",
  "turkic",
  "bengali",
  "proper_noun",
  "english",
  "custom",
];

const CATEGORY_OPTIONS = ["custom", "loanword", "proper_noun", "phrase", "native"];

interface ReviewFormState {
  saveMode: "root" | "word";
  bnWord: string;
  paClean: string;
  paVocalized: string;
  rootBn: string;
  rootPaClean: string;
  rootPaVocalized: string;
  ipa: string;
  origin: string;
  category: string;
  allowSuffixSplit: boolean;
  addGolden: boolean;
}

interface BatchProgress {
  action: "ai" | "needs_discussion" | "dismissed";
  done: number;
  total: number;
  currentWord: string;
  succeeded: number;
  failed: number;
}

function formatTimestamp(raw: string): string {
  if (!raw) return "";
  const parsed = new Date(raw);
  if (Number.isNaN(parsed.getTime())) return raw;
  return parsed.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function formatConfidence(value: number | null): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  const pct = value <= 1 ? value * 100 : value;
  return `${Math.round(pct)}%`;
}

function confidenceTone(value: number | null): "high" | "mid" | "low" {
  if (value === null || value === undefined || Number.isNaN(value)) return "mid";
  const norm = value <= 1 ? value : value / 100;
  if (norm >= 0.8) return "high";
  if (norm >= 0.5) return "mid";
  return "low";
}

function badgeClassForLayer(layer: string): string {
  const safe = (layer || "g2p_fallback").replace("+", "-");
  return `badge badge-${safe}`;
}

function hasAiSuggestion(note: CorrectionNote): boolean {
  return Boolean(note.ai_pa_clean.trim() || note.ai_root_pa_clean.trim());
}

function buildOptionsWithValue(base: readonly string[], current: string): string[] {
  const trimmed = current.trim().toLowerCase();
  if (!trimmed || base.includes(trimmed)) return [...base];
  return [...base, trimmed];
}

function extractNoteFromError(err: unknown): CorrectionNote | null {
  if (err instanceof ApiError && err.body && typeof err.body === "object" && "note" in err.body) {
    const candidate = (err.body as { note?: unknown }).note;
    if (candidate && typeof candidate === "object" && "id" in candidate && "bn_word" in candidate) {
      return candidate as CorrectionNote;
    }
  }
  return null;
}

function deriveFormFromNote(note: CorrectionNote): ReviewFormState {
  const aiSaveMode = note.ai_save_mode.trim().toLowerCase();
  const saveMode: "root" | "word" =
    aiSaveMode === "root" || (!aiSaveMode && Boolean(note.ai_root_bn.trim()))
      ? "root"
      : "word";

  const wordClean = note.ai_pa_clean.trim() || note.current_pa_clean.trim();
  const wordVoc =
    note.ai_pa_vocalized.trim() || note.current_pa_vocalized.trim() || wordClean;

  const rootBn = note.ai_root_bn.trim() || note.bn_word.trim();
  const rootPaClean = note.ai_root_pa_clean.trim() || wordClean;
  const rootPaVocalized =
    note.ai_root_pa_vocalized.trim() || wordVoc || rootPaClean;

  const defaultOrigin = (note.ai_origin || "custom").trim().toLowerCase() || "custom";
  const defaultCategory =
    (note.ai_category || (note.bn_word.includes(" ") ? "phrase" : "custom"))
      .trim()
      .toLowerCase() || "custom";

  return {
    saveMode,
    bnWord: note.bn_word,
    paClean: wordClean,
    paVocalized: wordVoc,
    rootBn,
    rootPaClean,
    rootPaVocalized,
    ipa: note.ai_ipa.trim() || note.ipa_guess.trim(),
    origin: defaultOrigin,
    category: defaultCategory,
    allowSuffixSplit: !note.bn_word.includes(" "),
    addGolden: false,
  };
}

function HighlightedText({
  text,
  highlight,
}: {
  text: string;
  highlight: string;
}) {
  const needle = highlight.trim();
  if (!text) return null;
  if (!needle) return <>{text}</>;

  const parts: string[] = [];
  let cursor = 0;
  let matchIdx = text.indexOf(needle, cursor);

  if (matchIdx === -1) {
    return <>{text}</>;
  }

  while (matchIdx !== -1) {
    if (matchIdx > cursor) {
      parts.push(text.slice(cursor, matchIdx));
    }
    parts.push(text.slice(matchIdx, matchIdx + needle.length));
    cursor = matchIdx + needle.length;
    matchIdx = text.indexOf(needle, cursor);
  }
  if (cursor < text.length) {
    parts.push(text.slice(cursor));
  }

  return (
    <>
      {parts.map((part, idx) =>
        part === needle ? (
          <mark key={idx} className="note-highlight">
            {part}
          </mark>
        ) : (
          <span key={idx}>{part}</span>
        ),
      )}
    </>
  );
}

interface NoteReviewDrawerProps {
  note: CorrectionNote;
  writesEnabled: boolean;
  onNoteUpdated: (updated: CorrectionNote, refreshBadge?: boolean) => void;
  onApproved: (noteId: number, entryWord: string, goldenLocked: boolean) => void;
  onFilterBySource: (sourcePage: string) => void;
  onToast: (message: string, kind?: ToastKind) => void;
}

function NoteReviewDrawer({
  note,
  writesEnabled,
  onNoteUpdated,
  onApproved,
  onFilterBySource,
  onToast,
}: NoteReviewDrawerProps) {
  const [form, setForm] = useState<ReviewFormState>(() => deriveFormFromNote(note));
  const [isDirty, setIsDirty] = useState(false);

  const [comments, setComments] = useState<NoteComment[]>([]);
  const [commentsLoading, setCommentsLoading] = useState(true);
  const [commentsError, setCommentsError] = useState("");
  const [commentBody, setCommentBody] = useState("");
  const [commentSubmitting, setCommentSubmitting] = useState(false);

  const [aiBusy, setAiBusy] = useState(false);
  const [statusBusy, setStatusBusy] = useState<string>("");
  const [approveBusy, setApproveBusy] = useState(false);
  const [actionError, setActionError] = useState("");

  const [preview, setPreview] = useState<PreviewRuleResponse | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const previewSeqRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  // Load full note details + team comments when drawer expands
  useEffect(() => {
    let cancelled = false;
    setCommentsLoading(true);
    setCommentsError("");
    api
      .getNote(note.id)
      .then((res) => {
        if (cancelled) return;
        setComments(res.comments);
        onNoteUpdated(res.note, false);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setCommentsError(
          err instanceof Error ? err.message : "Failed to load comments.",
        );
      })
      .finally(() => {
        if (!cancelled) setCommentsLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // Only refetch when switching note id
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [note.id]);

  // Pre-fill editable fields when fresh AI data arrives and user hasn't manually edited
  const aiSnapshotKey = `${note.ai_pa_clean}|${note.ai_pa_vocalized}|${note.ai_root_bn}|${note.ai_root_pa_clean}|${note.ai_root_pa_vocalized}|${note.ai_ipa}|${note.ai_origin}|${note.ai_category}|${note.ai_save_mode}`;
  const lastAiKeyRef = useRef(aiSnapshotKey);
  useEffect(() => {
    if (aiSnapshotKey !== lastAiKeyRef.current) {
      lastAiKeyRef.current = aiSnapshotKey;
      if (!isDirty && hasAiSuggestion(note)) {
        setForm(deriveFormFromNote(note));
      }
    }
  }, [aiSnapshotKey, isDirty, note]);

  const updateField = <K extends keyof ReviewFormState>(
    key: K,
    value: ReviewFormState[K],
  ) => {
    setIsDirty(true);
    setActionError("");
    setForm((prev) => ({ ...prev, [key]: value }));
  };

  const applyAiSuggestion = () => {
    setForm((prev) => ({
      ...deriveFormFromNote(note),
      addGolden: prev.addGolden,
    }));
    setIsDirty(false);
    setActionError("");
    onToast("Applied AI suggestion to editable fields", "info");
  };

  // Determine active candidate fields for live preview & approve
  const targetBn = form.saveMode === "root" ? form.rootBn.trim() : form.bnWord.trim();
  const targetPaClean =
    form.saveMode === "root" ? form.rootPaClean.trim() : form.paClean.trim();
  const targetPaVoc =
    form.saveMode === "root"
      ? form.rootPaVocalized.trim() || targetPaClean
      : form.paVocalized.trim() || targetPaClean;

  // Debounced live Before -> After preview against /api/preview-rule
  useEffect(() => {
    const seq = ++previewSeqRef.current;
    if (!targetBn || !targetPaClean) {
      setPreview(null);
      setPreviewError("");
      setPreviewLoading(false);
      return;
    }

    setPreviewLoading(true);
    setPreviewError("");
    const timer = window.setTimeout(() => {
      api
        .previewRule({
          bn_word: note.bn_word,
          context_sentence: note.context_sentence,
          candidate: {
            save_mode: form.saveMode,
            bn_word: form.bnWord.trim(),
            pa_clean: form.paClean.trim(),
            pa_vocalized:
              form.saveMode === "word"
                ? targetPaVoc
                : form.paVocalized.trim() || form.paClean.trim() || null,
            root_bn: form.rootBn.trim(),
            root_pa_clean: form.rootPaClean.trim(),
            root_pa_vocalized:
              form.saveMode === "root"
                ? targetPaVoc
                : form.rootPaVocalized.trim() || form.rootPaClean.trim() || null,
            ipa: form.ipa.trim(),
            origin: form.origin,
            category: form.category,
            allow_suffix_split: form.allowSuffixSplit,
          },
        })
        .then((res) => {
          if (seq !== previewSeqRef.current) return;
          setPreview(res);
          setPreviewError("");
        })
        .catch((err: unknown) => {
          if (seq !== previewSeqRef.current) return;
          setPreview(null);
          setPreviewError(
            err instanceof Error ? err.message : "Preview request failed.",
          );
        })
        .finally(() => {
          if (seq === previewSeqRef.current) {
            setPreviewLoading(false);
          }
        });
    }, 350);

    return () => {
      window.clearTimeout(timer);
    };
  }, [
    note.bn_word,
    note.context_sentence,
    targetBn,
    targetPaClean,
    targetPaVoc,
    form.saveMode,
    form.bnWord,
    form.paClean,
    form.paVocalized,
    form.rootBn,
    form.rootPaClean,
    form.rootPaVocalized,
    form.ipa,
    form.origin,
    form.category,
    form.allowSuffixSplit,
  ]);

  const handleRunAi = async () => {
    if (!writesEnabled || aiBusy) return;
    setAiBusy(true);
    setActionError("");
    try {
      const res = await api.suggestNote(note.id);
      if (!mountedRef.current) return;
      onNoteUpdated(res.note);
      setForm((prev) => ({
        ...deriveFormFromNote(res.note),
        addGolden: prev.addGolden,
      }));
      setIsDirty(false);
      onToast(`AI suggestion ready for ${res.note.bn_word}`, "success");
    } catch (err: unknown) {
      if (!mountedRef.current) return;
      const updatedFromErr = extractNoteFromError(err);
      if (updatedFromErr) {
        onNoteUpdated(updatedFromErr);
      }
      const msg = err instanceof Error ? err.message : "AI suggestion failed.";
      setActionError(msg);
      onToast(msg, "error");
    } finally {
      if (mountedRef.current) setAiBusy(false);
    }
  };

  const handleQuickStatus = async (status: NoteStatus) => {
    if (!writesEnabled || statusBusy) return;
    setStatusBusy(status);
    setActionError("");
    try {
      const res = await api.patchNote(note.id, { status });
      if (!mountedRef.current) return;
      onNoteUpdated(res.note);
      onToast(
        `Marked "${note.bn_word}" as ${STATUS_LABELS[status] || status}`,
        "info",
      );
    } catch (err: unknown) {
      if (!mountedRef.current) return;
      const msg = err instanceof Error ? err.message : "Status update failed.";
      setActionError(msg);
      onToast(msg, "error");
    } finally {
      if (mountedRef.current) setStatusBusy("");
    }
  };

  const handleApprove = async (ev: FormEvent) => {
    ev.preventDefault();
    if (!writesEnabled || approveBusy) return;
    if (!targetBn || !targetPaClean) {
      setActionError("Target Bengali word and Clean PA are required.");
      return;
    }

    setApproveBusy(true);
    setActionError("");
    const payload: NoteApproveRequest = {
      save_mode: form.saveMode,
      bn_word: form.bnWord.trim() || note.bn_word,
      pa_clean: form.paClean.trim() || null,
      pa_vocalized:
        form.saveMode === "word"
          ? targetPaVoc
          : form.paVocalized.trim() || form.paClean.trim() || null,
      root_bn: form.rootBn.trim() || null,
      root_pa_clean: form.rootPaClean.trim() || null,
      root_pa_vocalized:
        form.saveMode === "root"
          ? targetPaVoc
          : form.rootPaVocalized.trim() || form.rootPaClean.trim() || null,
      ipa: form.ipa.trim(),
      origin: form.origin,
      category: form.category,
      allow_suffix_split: form.allowSuffixSplit,
      add_golden: form.addGolden,
      golden_bn_input: form.addGolden ? note.bn_word : null,
      golden_notes: form.addGolden
        ? `Locked from Note #${note.id} (${form.saveMode})`
        : "",
    };

    try {
      const res = await api.approveNote(note.id, payload);
      if (!mountedRef.current) return;
      onApproved(note.id, res.entry.bn_word, Boolean(res.golden_test));
    } catch (err: unknown) {
      if (!mountedRef.current) return;
      const msg = err instanceof Error ? err.message : "Approval failed.";
      setActionError(msg);
      onToast(msg, "error");
    } finally {
      if (mountedRef.current) setApproveBusy(false);
    }
  };

  const handleAddComment = async (ev?: FormEvent) => {
    if (ev) ev.preventDefault();
    const body = commentBody.trim();
    if (!writesEnabled || !body || commentSubmitting) return;
    setCommentSubmitting(true);
    try {
      const res = await api.addNoteComment(note.id, body);
      if (!mountedRef.current) return;
      setComments((prev) => [...prev, res.comment]);
      setCommentBody("");
      onToast("Comment posted", "success");
    } catch (err: unknown) {
      if (!mountedRef.current) return;
      onToast(
        err instanceof Error ? err.message : "Failed to post comment.",
        "error",
      );
    } finally {
      if (mountedRef.current) setCommentSubmitting(false);
    }
  };

  const originOptions = buildOptionsWithValue(ORIGIN_OPTIONS, form.origin);
  const categoryOptions = buildOptionsWithValue(CATEGORY_OPTIONS, form.category);
  const wordChanged =
    preview && preview.before.word.clean !== preview.after.word.clean;
  const wordVocChanged =
    preview && preview.before.word.vocalized !== preview.after.word.vocalized;
  const ctxChanged =
    preview &&
    preview.before.context &&
    preview.after.context &&
    preview.before.context.clean !== preview.after.context.clean;

  return (
    <div className="note-drawer">
      {!writesEnabled && (
        <div className="popover-readonly-note">
          Read-only mode active. Unlock admin or sign in with write access to run AI, comment, or approve notes.
        </div>
      )}

      {/* STRICT resolution banner guard: only when note.status === "resolved" */}
      {note.status === "resolved" && (
        <div className="note-resolved-banner">
          <strong>Resolved</strong> as{" "}
          <span className="cell-bn">{note.resolved_bn_word || note.bn_word}</span>{" "}
          →{" "}
          <span className="cell-pa" dir="rtl">
            {note.resolved_pa_clean}
          </span>
          {note.resolved_by && (
            <span className="note-meta-muted"> · by {note.resolved_by}</span>
          )}
          {note.resolved_at && (
            <span className="note-meta-muted"> · {formatTimestamp(note.resolved_at)}</span>
          )}
        </div>
      )}

      {/* Top context & metadata strip */}
      <div className="note-drawer-section note-context-box">
        <div className="note-context-grid">
          <div>
            <div className="preview-label">Context Sentence</div>
            {note.context_sentence ? (
              <p className="note-context-sentence" lang="bn">
                <HighlightedText
                  text={note.context_sentence}
                  highlight={note.bn_word}
                />
              </p>
            ) : (
              <p className="note-context-empty">No context sentence recorded.</p>
            )}
            {note.note && (
              <div className="note-flag-comment">
                <span className="preview-label">Flag Note: </span>
                <span>{note.note}</span>
              </div>
            )}
          </div>

          <div className="note-current-box">
            <div className="preview-label">Current Output</div>
            <div className="note-current-pa" dir="rtl">
              {note.current_pa_clean || "—"}
            </div>
            {note.current_pa_vocalized &&
              note.current_pa_vocalized !== note.current_pa_clean && (
                <div className="note-current-voc" dir="rtl">
                  {note.current_pa_vocalized}
                </div>
              )}
            <div className="note-meta-row">
              <span className={badgeClassForLayer(note.source_layer)}>
                {note.source_layer || "unknown"}
              </span>
              {note.ipa_guess && (
                <span className="cell-ipa">/{note.ipa_guess}/</span>
              )}
            </div>
          </div>
        </div>

        <div className="note-facts-row">
          <span>
            <strong>Flags:</strong> {note.flag_count}
          </span>
          <span>
            <strong>Error:</strong>{" "}
            {ERROR_TYPE_LABELS[note.error_type] || note.error_type}
          </span>
          <span>
            <strong>By:</strong> {note.flagged_by || "—"}
          </span>
          <span>
            <strong>Source:</strong>{" "}
            {note.source_page ? (
              <button
                type="button"
                className="link-chip"
                onClick={() => onFilterBySource(note.source_page)}
              >
                {note.source_page}
              </button>
            ) : (
              "—"
            )}
          </span>
          <span>
            <strong>Created:</strong> {formatTimestamp(note.created_at)}
          </span>

          <div className="note-quick-status">
            {note.status !== "open" && (
              <button
                type="button"
                className="btn btn-sm"
                disabled={!writesEnabled || Boolean(statusBusy)}
                onClick={() => void handleQuickStatus("open")}
              >
                {statusBusy === "open" ? "Saving…" : "Mark Open"}
              </button>
            )}
            {note.status !== "needs_discussion" && (
              <button
                type="button"
                className="btn btn-sm btn-amber"
                disabled={!writesEnabled || Boolean(statusBusy)}
                onClick={() => void handleQuickStatus("needs_discussion")}
              >
                {statusBusy === "needs_discussion"
                  ? "Saving…"
                  : "Needs Discussion"}
              </button>
            )}
            {note.status !== "dismissed" && (
              <button
                type="button"
                className="btn btn-sm btn-danger"
                disabled={!writesEnabled || Boolean(statusBusy)}
                onClick={() => void handleQuickStatus("dismissed")}
              >
                {statusBusy === "dismissed" ? "Saving…" : "Dismiss"}
              </button>
            )}
          </div>
        </div>
      </div>

      {/* Main 2-column workbench area: AI + Review Form */}
      <div className="note-drawer-grid">
        {/* Left: Nemotron Suggestion Card */}
        <div className="note-ai-card">
          <div className="note-ai-header">
            <div className="note-ai-title-wrap">
              <span className="card-title">AI Suggestion</span>
              {note.ai_model && (
                <span className="note-model-tag">{note.ai_model}</span>
              )}
              {note.ai_confidence !== null && note.ai_confidence !== undefined && (
                <span
                  className={`conf-badge conf-${confidenceTone(note.ai_confidence)}`}
                >
                  {formatConfidence(note.ai_confidence)} conf
                </span>
              )}
            </div>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={!writesEnabled || aiBusy}
              onClick={() => void handleRunAi()}
            >
              {aiBusy
                ? "Thinking…"
                : hasAiSuggestion(note)
                  ? "Re-run AI"
                  : "Ask AI"}
            </button>
          </div>

          <div className="note-ai-body">
            {note.ai_error && (
              <div className="popover-error">
                <strong>AI Error:</strong> {note.ai_error}
              </div>
            )}

            {hasAiSuggestion(note) ? (
              <>
                <div className="note-ai-outputs">
                  <div>
                    <div className="preview-label">Clean PA</div>
                    <div className="preview-pa" dir="rtl">
                      {note.ai_pa_clean || "—"}
                    </div>
                  </div>
                  <div>
                    <div className="preview-label">Vocalized PA</div>
                    <div className="preview-pa" dir="rtl">
                      {note.ai_pa_vocalized || "—"}
                    </div>
                  </div>
                </div>

                <div className="note-ai-meta">
                  <span>
                    <strong>Mode:</strong>{" "}
                    <span className="badge badge-protected">
                      {note.ai_save_mode || "word"}
                    </span>
                  </span>
                  <span>
                    <strong>Origin:</strong> {note.ai_origin || "—"}
                  </span>
                  <span>
                    <strong>Category:</strong> {note.ai_category || "—"}
                  </span>
                  {note.ai_ipa && (
                    <span className="cell-ipa">/{note.ai_ipa}/</span>
                  )}
                </div>

                {(note.ai_root_bn || note.ai_root_pa_clean) && (
                  <div className="note-ai-root-box">
                    <div className="preview-label">Suggested Root Stem</div>
                    <div className="note-ai-root-row">
                      <span className="cell-bn">{note.ai_root_bn || "—"}</span>
                      <span>→</span>
                      <span className="cell-pa" dir="rtl">
                        {note.ai_root_pa_clean || "—"}
                      </span>
                      {note.ai_root_pa_vocalized &&
                        note.ai_root_pa_vocalized !== note.ai_root_pa_clean && (
                          <span className="cell-pa note-meta-muted" dir="rtl">
                            ({note.ai_root_pa_vocalized})
                          </span>
                        )}
                    </div>
                  </div>
                )}

                {note.ai_reasoning && (
                  <p className="note-ai-reasoning">{note.ai_reasoning}</p>
                )}

                <div className="form-actions">
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={applyAiSuggestion}
                  >
                    Apply AI Suggestion
                  </button>
                </div>
              </>
            ) : (
              !note.ai_error && (
                <div className="note-ai-empty">
                  No AI suggestion yet. Click <strong>Ask AI</strong> to query the configured provider.
                </div>
              )
            )}
          </div>
        </div>

        {/* Right: Save Mode + Editable Fields + Live Preview + Approve */}
        <form className="note-review-form" onSubmit={handleApprove}>
          <div className="note-form-header">
            <span className="card-title">Review &amp; Approve</span>
            <div className="segmented" role="group" aria-label="Save mode">
              <button
                type="button"
                className={form.saveMode === "root" ? "active" : ""}
                onClick={() => updateField("saveMode", "root")}
              >
                Save as Root Stem
              </button>
              <button
                type="button"
                className={form.saveMode === "word" ? "active" : ""}
                onClick={() => updateField("saveMode", "word")}
              >
                Save as Exact Word
              </button>
            </div>
          </div>

          {form.saveMode === "root" ? (
            <div className="note-form-grid">
              <div className="field">
                <label htmlFor={`root-bn-${note.id}`}>Root Bengali Stem</label>
                <input
                  id={`root-bn-${note.id}`}
                  type="text"
                  className="input-bn"
                  value={form.rootBn}
                  onChange={(e) => updateField("rootBn", e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor={`root-pa-${note.id}`}>Root Clean PA</label>
                <input
                  id={`root-pa-${note.id}`}
                  type="text"
                  className="input-pa"
                  dir="rtl"
                  value={form.rootPaClean}
                  onChange={(e) => updateField("rootPaClean", e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor={`root-pavoc-${note.id}`}>
                  Root Vocalized PA
                </label>
                <input
                  id={`root-pavoc-${note.id}`}
                  type="text"
                  className="input-pa"
                  dir="rtl"
                  value={form.rootPaVocalized}
                  onChange={(e) =>
                    updateField("rootPaVocalized", e.target.value)
                  }
                />
              </div>
            </div>
          ) : (
            <div className="note-form-grid">
              <div className="field">
                <label htmlFor={`word-bn-${note.id}`}>Bengali Word</label>
                <input
                  id={`word-bn-${note.id}`}
                  type="text"
                  className="input-bn"
                  value={form.bnWord}
                  onChange={(e) => updateField("bnWord", e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor={`word-pa-${note.id}`}>Clean PA</label>
                <input
                  id={`word-pa-${note.id}`}
                  type="text"
                  className="input-pa"
                  dir="rtl"
                  value={form.paClean}
                  onChange={(e) => updateField("paClean", e.target.value)}
                  required
                />
              </div>
              <div className="field">
                <label htmlFor={`word-pavoc-${note.id}`}>Vocalized PA</label>
                <input
                  id={`word-pavoc-${note.id}`}
                  type="text"
                  className="input-pa"
                  dir="rtl"
                  value={form.paVocalized}
                  onChange={(e) => updateField("paVocalized", e.target.value)}
                />
              </div>
            </div>
          )}

          <div className="note-form-grid note-form-grid-4">
            <div className="field">
              <label htmlFor={`ipa-${note.id}`}>IPA</label>
              <input
                id={`ipa-${note.id}`}
                type="text"
                className="input-mono"
                value={form.ipa}
                onChange={(e) => updateField("ipa", e.target.value)}
                placeholder="e.g. dʒɔruri"
              />
            </div>
            <div className="field">
              <label htmlFor={`origin-${note.id}`}>Origin</label>
              <select
                id={`origin-${note.id}`}
                value={form.origin}
                onChange={(e) => updateField("origin", e.target.value)}
              >
                {originOptions.map((opt) => (
                  <option key={opt} value={opt}>
                    {opt}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor={`cat-${note.id}`}>Category</label>
              <select
                id={`cat-${note.id}`}
                value={form.category}
                onChange={(e) => updateField("category", e.target.value)}
              >
                {categoryOptions.map((opt) => (
                  <option key={opt} value={opt}>
                    {opt}
                  </option>
                ))}
              </select>
            </div>
            <div className="field note-checkbox-align">
              <label className="checkbox-field">
                <input
                  type="checkbox"
                  checked={form.allowSuffixSplit}
                  onChange={(e) =>
                    updateField("allowSuffixSplit", e.target.checked)
                  }
                />
                <span>Allow suffix split</span>
              </label>
            </div>
          </div>

          {/* Live Debounced Before -> After Preview */}
          <div className="note-preview-box">
            <div className="note-preview-header">
              <span className="preview-label">
                Live Rule Preview ({form.saveMode === "root" ? "Root Stem" : "Exact Word"})
              </span>
              {previewLoading && (
                <span className="status-note">Updating preview…</span>
              )}
            </div>

            {previewError ? (
              <div className="popover-error">{previewError}</div>
            ) : !targetBn || !targetPaClean ? (
              <div className="note-preview-empty">
                Enter target Bengali and Clean PA to simulate before/after output.
              </div>
            ) : preview ? (
              <div className="note-preview-content">
                <div className="note-diff-row">
                  <div className="note-diff-side">
                    <div className="preview-label">
                      Word Before ({preview.before.word.tokens[0]?.source_layer || "—"})
                    </div>
                    <div className="note-diff-pa" dir="rtl">
                      {preview.before.word.clean || "—"}
                    </div>
                    {preview.before.word.vocalized !==
                      preview.before.word.clean && (
                      <div className="note-diff-voc" dir="rtl">
                        {preview.before.word.vocalized}
                      </div>
                    )}
                  </div>
                  <div className="note-diff-arrow" aria-hidden="true">
                    →
                  </div>
                  <div
                    className={`note-diff-side${wordChanged || wordVocChanged ? " changed" : ""}`}
                  >
                    <div className="preview-label">
                      Word After ({preview.after.word.tokens[0]?.source_layer || "—"})
                    </div>
                    <div className="note-diff-pa" dir="rtl">
                      {preview.after.word.clean || "—"}
                    </div>
                    {preview.after.word.vocalized !==
                      preview.after.word.clean && (
                      <div className="note-diff-voc" dir="rtl">
                        {preview.after.word.vocalized}
                      </div>
                    )}
                  </div>
                </div>

                {preview.before.context && preview.after.context && (
                  <div className="note-diff-row note-diff-context">
                    <div className="note-diff-side">
                      <div className="preview-label">Context Before</div>
                      <div className="note-diff-pa-sm" dir="rtl">
                        {preview.before.context.clean}
                      </div>
                    </div>
                    <div className="note-diff-arrow" aria-hidden="true">
                      →
                    </div>
                    <div
                      className={`note-diff-side${ctxChanged ? " changed" : ""}`}
                    >
                      <div className="preview-label">Context After</div>
                      <div className="note-diff-pa-sm" dir="rtl">
                        {preview.after.context.clean}
                      </div>
                    </div>
                  </div>
                )}
              </div>
            ) : (
              <div className="note-preview-empty">Loading preview…</div>
            )}
          </div>

          {actionError && <div className="popover-error">{actionError}</div>}

          <div className="note-approve-bar">
            <label className="checkbox-field">
              <input
                type="checkbox"
                checked={form.addGolden}
                onChange={(e) => updateField("addGolden", e.target.checked)}
              />
              <span>Also Lock as Golden Test</span>
            </label>

            <button
              type="submit"
              className="btn btn-primary"
              disabled={
                !writesEnabled || approveBusy || !targetBn || !targetPaClean
              }
            >
              {approveBusy ? "Saving…" : "Approve & Save to Lexicon"}
            </button>
          </div>
        </form>
      </div>

      {/* Team Comments Thread */}
      <div className="note-drawer-section note-comments-section">
        <div className="note-comments-header">
          <span className="card-title">
            Team Comments ({comments.length})
          </span>
        </div>

        {commentsLoading ? (
          <div className="note-meta-muted">Loading comments…</div>
        ) : commentsError ? (
          <div className="popover-error">{commentsError}</div>
        ) : comments.length === 0 ? (
          <div className="note-meta-muted">
            No comments yet. Start a discussion about orthography or etymology.
          </div>
        ) : (
          <ul className="note-comments-list">
            {comments.map((c) => (
              <li key={c.id} className="note-comment-item">
                <div className="note-comment-meta">
                  <strong>{c.author_email}</strong>
                  <span>{formatTimestamp(c.created_at)}</span>
                </div>
                <div className="note-comment-body">{c.body}</div>
              </li>
            ))}
          </ul>
        )}

        <form className="note-comment-composer" onSubmit={handleAddComment}>
          <textarea
            value={commentBody}
            onChange={(e) => setCommentBody(e.target.value)}
            placeholder={
              writesEnabled
                ? "Add a team comment… (Ctrl/Cmd+Enter to post)"
                : "Read-only mode — comments disabled"
            }
            disabled={!writesEnabled || commentSubmitting}
            rows={2}
            onKeyDown={(e) => {
              if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
                e.preventDefault();
                void handleAddComment();
              }
            }}
          />
          <button
            type="submit"
            className="btn btn-sm"
            disabled={!writesEnabled || commentSubmitting || !commentBody.trim()}
          >
            {commentSubmitting ? "Posting…" : "Post Comment"}
          </button>
        </form>
      </div>
    </div>
  );
}

export function NotesTab({
  initialSourcePage = "",
  writesEnabled,
  onNotesChanged,
  onCountsUpdated,
  onClearSourceFilter,
  onToast,
}: NotesTabProps) {
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("active");
  const [errorTypeFilter, setErrorTypeFilter] = useState<string>("all");
  const [flaggedByFilter, setFlaggedByFilter] = useState<string>("all");
  const [sourceFilter, setSourceFilter] = useState<string>(initialSourcePage);
  const [searchInput, setSearchInput] = useState<string>("");
  const [searchQuery, setSearchQuery] = useState<string>("");

  const [notes, setNotes] = useState<CorrectionNote[]>([]);
  const [counts, setCounts] = useState<NoteStatusCounts>({});
  const [knownAuthors, setKnownAuthors] = useState<string[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [loadError, setLoadError] = useState<string>("");

  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [selectedIds, setSelectedIds] = useState<Set<number>>(() => new Set());
  const [batchProgress, setBatchProgress] = useState<BatchProgress | null>(null);

  const listReqSeqRef = useRef(0);
  const batchCancelRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      batchCancelRef.current = true;
    };
  }, []);

  // Sync deep-linked source page from URL hash (#notes?source=wiki:...)
  useEffect(() => {
    setSourceFilter(initialSourcePage);
  }, [initialSourcePage]);

  // Debounce search box
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setSearchQuery(searchInput.trim());
    }, 250);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  const fetchNotes = useCallback(async () => {
    const seq = ++listReqSeqRef.current;
    setLoading(true);
    setLoadError("");
    try {
      const res = await api.listNotes({
        status: statusFilter,
        error_type: errorTypeFilter !== "all" ? errorTypeFilter : undefined,
        flagged_by: flaggedByFilter !== "all" ? flaggedByFilter : undefined,
        source_page: sourceFilter.trim() || undefined,
        q: searchQuery || undefined,
        limit: 200,
      });
      if (seq !== listReqSeqRef.current) return;
      setNotes(res.items);
      const nextCounts = res.counts || {};
      setCounts(nextCounts);
      if (onCountsUpdated && !sourceFilter.trim()) {
        onCountsUpdated(nextCounts);
      }
      setKnownAuthors((prev) => {
        const merged = new Set(prev);
        for (const n of res.items) {
          if (n.flagged_by.trim()) merged.add(n.flagged_by.trim());
        }
        return Array.from(merged).sort();
      });
      setSelectedIds((prev) => {
        if (prev.size === 0) return prev;
        const visible = new Set(res.items.map((n) => n.id));
        const next = new Set<number>();
        for (const id of prev) {
          if (visible.has(id)) next.add(id);
        }
        return next;
      });
    } catch (err: unknown) {
      if (seq !== listReqSeqRef.current) return;
      setLoadError(
        err instanceof Error ? err.message : "Failed to load correction notes.",
      );
    } finally {
      if (seq === listReqSeqRef.current) {
        setLoading(false);
      }
    }
  }, [statusFilter, errorTypeFilter, flaggedByFilter, sourceFilter, searchQuery, onCountsUpdated]);

  const fetchNotesRef = useRef(fetchNotes);
  useEffect(() => {
    fetchNotesRef.current = fetchNotes;
  }, [fetchNotes]);

  useEffect(() => {
    void fetchNotes();
  }, [fetchNotes]);

  const handleClearSource = () => {
    setSourceFilter("");
    if (onClearSourceFilter) {
      onClearSourceFilter();
    }
  };

  const handleNoteUpdated = useCallback(
    (updated: CorrectionNote, refreshBadge = true) => {
      setNotes((prev) => prev.map((n) => (n.id === updated.id ? updated : n)));
      if (refreshBadge) {
        onNotesChanged();
      }
    },
    [onNotesChanged],
  );

  const handleApproved = useCallback(
    (noteId: number, entryWord: string, goldenLocked: boolean) => {
      setExpandedId((prev) => (prev === noteId ? null : prev));
      setSelectedIds((prev) => {
        if (!prev.has(noteId)) return prev;
        const next = new Set(prev);
        next.delete(noteId);
        return next;
      });
      onToast(
        goldenLocked
          ? `Saved "${entryWord}" to lexicon & locked golden test`
          : `Saved "${entryWord}" to lexicon`,
        "success",
      );
      void fetchNotes();
      if (sourceFilter.trim()) {
        onNotesChanged();
      }
    },
    [fetchNotes, onNotesChanged, onToast, sourceFilter],
  );

  const activeCount =
    (counts.open ?? 0) + (counts.ai_ready ?? 0) + (counts.needs_discussion ?? 0);
  const allCount =
    activeCount + (counts.resolved ?? 0) + (counts.dismissed ?? 0);

  const countForFilter = (id: StatusFilter): number => {
    if (id === "active") return activeCount;
    if (id === "all") return allCount;
    return counts[id] ?? 0;
  };

  const allVisibleSelected = useMemo(
    () => notes.length > 0 && notes.every((n) => selectedIds.has(n.id)),
    [notes, selectedIds],
  );

  const toggleSelectAll = () => {
    if (allVisibleSelected) {
      setSelectedIds(new Set());
    } else {
      setSelectedIds(new Set(notes.map((n) => n.id)));
    }
  };

  const toggleSelectOne = (id: number) => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  // Client-chunked sequential batch AI (1-by-1 with cancel ref to stay under Vercel 60s limit)
  const runBatchAi = async () => {
    if (!writesEnabled || batchProgress) return;
    const targets = notes.filter((n) => selectedIds.has(n.id));
    if (targets.length === 0) return;

    batchCancelRef.current = false;
    let succeeded = 0;
    let failed = 0;
    let done = 0;

    setBatchProgress({
      action: "ai",
      done: 0,
      total: targets.length,
      currentWord: targets[0].bn_word,
      succeeded: 0,
      failed: 0,
    });

    for (const target of targets) {
      if (batchCancelRef.current || !mountedRef.current) break;

      setBatchProgress({
        action: "ai",
        done,
        total: targets.length,
        currentWord: target.bn_word,
        succeeded,
        failed,
      });

      try {
        const res = await api.suggestNote(target.id);
        if (!mountedRef.current) break;
        succeeded += 1;
        setNotes((prev) =>
          prev.map((n) => (n.id === res.note.id ? res.note : n)),
        );
      } catch (err: unknown) {
        if (!mountedRef.current) break;
        failed += 1;
        const updatedFromErr = extractNoteFromError(err);
        if (updatedFromErr) {
          setNotes((prev) =>
            prev.map((n) => (n.id === updatedFromErr.id ? updatedFromErr : n)),
          );
        }
      }

      done += 1;
      if (mountedRef.current) {
        setBatchProgress({
          action: "ai",
          done,
          total: targets.length,
          currentWord: target.bn_word,
          succeeded,
          failed,
        });
      }
    }

    const cancelled = batchCancelRef.current;
    if (mountedRef.current) {
      setBatchProgress(null);
      if (cancelled) {
        onToast(
          `Batch AI cancelled at ${done}/${targets.length} (${succeeded} ok, ${failed} failed)`,
          "info",
        );
      } else if (failed > 0) {
        onToast(
          `Batch AI finished: ${succeeded} succeeded, ${failed} failed`,
          succeeded > 0 ? "info" : "error",
        );
      } else {
        onToast(`Batch AI complete: ${succeeded} suggestions ready`, "success");
      }
      void fetchNotesRef.current();
      if (sourceFilter.trim()) {
        onNotesChanged();
      }
    }
  };

  const runBatchStatus = async (status: "needs_discussion" | "dismissed") => {
    if (!writesEnabled || batchProgress) return;
    const targets = notes.filter((n) => selectedIds.has(n.id));
    if (targets.length === 0) return;

    batchCancelRef.current = false;
    let succeeded = 0;
    let failed = 0;
    let done = 0;

    setBatchProgress({
      action: status,
      done: 0,
      total: targets.length,
      currentWord: targets[0].bn_word,
      succeeded: 0,
      failed: 0,
    });

    for (const target of targets) {
      if (batchCancelRef.current || !mountedRef.current) break;
      try {
        await api.patchNote(target.id, { status });
        succeeded += 1;
      } catch {
        failed += 1;
      }
      done += 1;
      if (mountedRef.current) {
        setBatchProgress({
          action: status,
          done,
          total: targets.length,
          currentWord: target.bn_word,
          succeeded,
          failed,
        });
      }
    }

    const cancelled = batchCancelRef.current;
    if (mountedRef.current) {
      setBatchProgress(null);
      setSelectedIds(new Set());
      const label = STATUS_LABELS[status] || status;
      if (cancelled) {
        onToast(`Batch update cancelled at ${done}/${targets.length}`, "info");
      } else if (failed > 0) {
        onToast(
          `Marked ${succeeded} as ${label} (${failed} failed)`,
          succeeded > 0 ? "info" : "error",
        );
      } else {
        onToast(`Marked ${succeeded} note${succeeded === 1 ? "" : "s"} as ${label}`, "success");
      }
      void fetchNotesRef.current();
      if (sourceFilter.trim()) {
        onNotesChanged();
      }
    }
  };

  const cancelBatch = () => {
    batchCancelRef.current = true;
  };

  const progressPct =
    batchProgress && batchProgress.total > 0
      ? Math.round((batchProgress.done / batchProgress.total) * 100)
      : 0;

  return (
    <div className="notes-tab">
      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Correction Notes &amp; AI Review Queue</h2>
          <div className="form-actions">
            <button
              type="button"
              className="btn btn-sm"
              disabled={loading}
              onClick={() => void fetchNotes()}
            >
              {loading ? "Refreshing…" : "Refresh"}
            </button>
          </div>
        </div>

        <div className="card-body">
          {/* Status filter pills */}
          <div className="note-status-pills" role="tablist" aria-label="Filter notes by status">
            {STATUS_FILTERS.map((sf) => {
              const active = statusFilter === sf.id;
              return (
                <button
                  key={sf.id}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  className={`note-status-pill${active ? " active" : ""}`}
                  onClick={() => setStatusFilter(sf.id)}
                >
                  <span>{sf.label}</span>
                  <span className="note-pill-count">{countForFilter(sf.id)}</span>
                </button>
              );
            })}
          </div>

          {/* Secondary filters */}
          <div className="note-filter-bar">
            <div className="field">
              <label htmlFor="notes-error-filter">Error Type</label>
              <select
                id="notes-error-filter"
                value={errorTypeFilter}
                onChange={(e) => setErrorTypeFilter(e.target.value)}
              >
                <option value="all">All Error Types</option>
                {ERROR_TYPES.map((opt) => (
                  <option key={opt.value} value={opt.value}>
                    {opt.label}
                  </option>
                ))}
              </select>
            </div>

            <div className="field">
              <label htmlFor="notes-author-filter">Flagged By</label>
              <select
                id="notes-author-filter"
                value={flaggedByFilter}
                onChange={(e) => setFlaggedByFilter(e.target.value)}
              >
                <option value="all">All Authors</option>
                {knownAuthors.map((author) => (
                  <option key={author} value={author}>
                    {author}
                  </option>
                ))}
              </select>
            </div>

            <div className="field">
              <label htmlFor="notes-source-filter">Source Page</label>
              <input
                id="notes-source-filter"
                type="text"
                value={sourceFilter}
                onChange={(e) => setSourceFilter(e.target.value)}
                placeholder="e.g. translator or wiki:ঢাকা"
              />
            </div>

            <div className="field note-search-field">
              <label htmlFor="notes-search">Search</label>
              <input
                id="notes-search"
                type="text"
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                placeholder="Search Bengali word, PA, context, or note…"
              />
            </div>
          </div>

          {/* Active deep-link / source filter chip */}
          {sourceFilter.trim() && (
            <div className="note-active-filter-row">
              <span className="note-source-chip">
                Source: <strong>{sourceFilter.trim()}</strong>
                <button
                  type="button"
                  className="note-source-chip-clear"
                  onClick={handleClearSource}
                >
                  Clear source filter ×
                </button>
              </span>
            </div>
          )}

          {/* Batch action bar */}
          {(selectedIds.size > 0 || batchProgress) && (
            <div className="note-batch-bar">
              {batchProgress ? (
                <div className="note-batch-progress">
                  <div className="note-batch-progress-head">
                    <span>
                      {batchProgress.action === "ai"
                        ? `Running AI ${batchProgress.done}/${batchProgress.total}`
                        : `Updating ${batchProgress.done}/${batchProgress.total}`}
                      {batchProgress.currentWord
                        ? ` — ${batchProgress.currentWord}`
                        : ""}
                    </span>
                    <button
                      type="button"
                      className="btn btn-sm btn-danger"
                      onClick={cancelBatch}
                    >
                      Cancel
                    </button>
                  </div>
                  <div
                    className="note-progress-track"
                    role="progressbar"
                    aria-valuenow={batchProgress.done}
                    aria-valuemin={0}
                    aria-valuemax={batchProgress.total}
                  >
                    <div
                      className="note-progress-fill"
                      style={{ width: `${progressPct}%` }}
                    />
                  </div>
                </div>
              ) : (
                <>
                  <span className="note-batch-count">
                    {selectedIds.size} selected
                  </span>
                  <div className="form-actions">
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      disabled={!writesEnabled}
                      onClick={() => void runBatchAi()}
                    >
                      Ask AI (Selected)
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-amber"
                      disabled={!writesEnabled}
                      onClick={() => void runBatchStatus("needs_discussion")}
                    >
                      Needs Discussion
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-danger"
                      disabled={!writesEnabled}
                      onClick={() => void runBatchStatus("dismissed")}
                    >
                      Dismiss
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => setSelectedIds(new Set())}
                    >
                      Clear
                    </button>
                  </div>
                </>
              )}
            </div>
          )}

          {/* Error banner */}
          {loadError && <div className="popover-error">{loadError}</div>}

          {/* Notes list */}
          {loading && notes.length === 0 ? (
            <div className="empty-state">Loading correction notes…</div>
          ) : notes.length === 0 ? (
            <div className="empty-state">
              No notes match the current filters.
              {sourceFilter.trim() && (
                <>
                  {" "}
                  <button
                    type="button"
                    className="link-chip"
                    onClick={handleClearSource}
                  >
                    Clear source filter
                  </button>
                </>
              )}
            </div>
          ) : (
            <div className="notes-list">
              <div className="notes-list-head">
                <label className="checkbox-field">
                  <input
                    type="checkbox"
                    checked={allVisibleSelected}
                    onChange={toggleSelectAll}
                  />
                  <span>Select all ({notes.length})</span>
                </label>
                <span className="status-note">
                  Click any note to expand review, live root preview &amp; comments
                </span>
              </div>

              {notes.map((note) => {
                const isExpanded = expandedId === note.id;
                const isSelected = selectedIds.has(note.id);
                return (
                  <article
                    key={note.id}
                    className={`note-item${isExpanded ? " expanded" : ""}${isSelected ? " selected" : ""}`}
                  >
                    <div className="note-row">
                      <div className="note-row-check">
                        <input
                          type="checkbox"
                          aria-label={`Select note for ${note.bn_word}`}
                          checked={isSelected}
                          onChange={() => toggleSelectOne(note.id)}
                        />
                      </div>

                      <div
                        className="note-row-main"
                        role="button"
                        tabIndex={0}
                        aria-expanded={isExpanded}
                        onClick={() =>
                          setExpandedId(isExpanded ? null : note.id)
                        }
                        onKeyDown={(e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            setExpandedId(isExpanded ? null : note.id);
                          }
                        }}
                      >
                        <div className="note-row-words">
                          <span className="cell-bn">{note.bn_word}</span>
                          <span className="note-arrow" aria-hidden="true">
                            →
                          </span>
                          <span className="cell-pa" dir="rtl">
                            {note.current_pa_clean || "—"}
                          </span>
                          {hasAiSuggestion(note) && (
                            <>
                              <span className="note-ai-sep">AI:</span>
                              <span className="cell-pa note-ai-preview-pa" dir="rtl">
                                {note.ai_pa_clean || note.ai_root_pa_clean}
                              </span>
                            </>
                          )}
                        </div>

                        <div className="note-row-badges">
                          <span
                            className={`status-badge status-${note.status}`}
                          >
                            {STATUS_LABELS[note.status] || note.status}
                          </span>
                          <span className="badge badge-protected">
                            {ERROR_TYPE_LABELS[note.error_type] ||
                              note.error_type}
                          </span>
                          {note.flag_count > 1 && (
                            <span className="flag-count-pill">
                              ×{note.flag_count}
                            </span>
                          )}
                          {note.ai_error && (
                            <span className="badge badge-g2p_fallback">
                              AI Error
                            </span>
                          )}
                          {note.ai_confidence !== null &&
                            note.ai_confidence !== undefined && (
                              <span
                                className={`conf-badge conf-${confidenceTone(note.ai_confidence)}`}
                              >
                                {formatConfidence(note.ai_confidence)}
                              </span>
                            )}
                          {/* STRICT resolution guard: never show resolved badge when reopened */}
                          {note.status === "resolved" &&
                            note.resolved_pa_clean && (
                              <span className="resolved-inline-pill">
                                Resolved as{" "}
                                <span dir="rtl">{note.resolved_pa_clean}</span>
                              </span>
                            )}
                        </div>

                        <div className="note-row-meta">
                          <span className={badgeClassForLayer(note.source_layer)}>
                            {note.source_layer || "unknown"}
                          </span>
                          <span>{note.flagged_by || "unknown"}</span>
                          {note.source_page && (
                            <span className="note-source-tag">
                              {note.source_page}
                            </span>
                          )}
                          <span>{formatTimestamp(note.updated_at)}</span>
                        </div>
                      </div>

                      <div className="note-row-action">
                        <button
                          type="button"
                          className="btn btn-sm"
                          aria-expanded={isExpanded}
                          onClick={() =>
                            setExpandedId(isExpanded ? null : note.id)
                          }
                        >
                          {isExpanded ? "Close" : "Review"}
                        </button>
                      </div>
                    </div>

                    {isExpanded && (
                      <NoteReviewDrawer
                        key={note.id}
                        note={note}
                        writesEnabled={writesEnabled}
                        onNoteUpdated={handleNoteUpdated}
                        onApproved={handleApproved}
                        onFilterBySource={(src) => setSourceFilter(src)}
                        onToast={onToast}
                      />
                    )}
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
