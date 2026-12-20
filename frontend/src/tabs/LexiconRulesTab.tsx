import { type ChangeEvent, type FormEvent, Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type {
  ExceptionUpsertRequest,
  LexiconEntry,
  PrefixRule,
  ReviewItem,
  SeedDiffResponse,
  SuffixRule,
  SyncExportTarget,
  ToastKind,
  TranslateResponse,
} from "../types";

type LexiconSubTab = "exceptions" | "affixes" | "queue";

const ORIGIN_OPTIONS = [
  "arabic",
  "persian",
  "turkic",
  "bengali",
  "proper_noun",
  "english",
  "custom",
] as const;

const CATEGORY_OPTIONS = ["loanword", "custom", "proper_noun", "phrase", "native"] as const;
const AFFIX_TEST_SAMPLES = ["বেআইনি", "খবরদারি", "কিতাবগুলোতে", "বদহজম", "গরহাজির"] as const;

function downloadJsonFile(filename: string, data: unknown): void {
  const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function parseExceptionsImport(rawText: string): ExceptionUpsertRequest[] {
  const parsed: unknown = JSON.parse(rawText);
  let rows: unknown[] | null = null;
  if (Array.isArray(parsed)) {
    rows = parsed;
  } else if (parsed && typeof parsed === "object") {
    const obj = parsed as Record<string, unknown>;
    if (Array.isArray(obj.entries)) rows = obj.entries;
    else if (Array.isArray(obj.items)) rows = obj.items;
  }
  if (!rows) {
    throw new Error("Expected a JSON array or an object with 'entries' or 'items'.");
  }
  const out: ExceptionUpsertRequest[] = [];
  for (let i = 0; i < rows.length; i += 1) {
    const row = rows[i];
    if (!row || typeof row !== "object") {
      throw new Error(`Entry ${i + 1} is not an object.`);
    }
    const r = row as Record<string, unknown>;
    const bn_word = String(r.bn_word ?? "").trim();
    const pa_clean = String(r.pa_clean ?? "").trim();
    if (!bn_word || !pa_clean) {
      throw new Error(`Entry ${i + 1} must include 'bn_word' and 'pa_clean'.`);
    }
    out.push({
      bn_word,
      pa_clean,
      pa_vocalized: r.pa_vocalized ? String(r.pa_vocalized).trim() : null,
      ipa: String(r.ipa ?? "").trim(),
      category: String(r.category ?? "custom").trim() || "custom",
      origin: String(r.origin ?? "custom").trim() || "custom",
      allow_suffix_split: r.allow_suffix_split === undefined ? true : Boolean(r.allow_suffix_split),
    });
  }
  return out;
}

function badgeClass(layer: string): string {
  return `badge badge-${layer.replace("+", "-")}`;
}

function optionsWithCurrent(base: readonly string[], current: string): string[] {
  const val = current.trim();
  if (!val || base.includes(val)) return [...base];
  return [...base, val];
}

interface LexiconRulesTabProps {
  writesEnabled: boolean;
  onNotesChanged: () => void;
  onToast: (message: string, kind?: ToastKind) => void;
}

export function LexiconRulesTab({
  writesEnabled,
  onNotesChanged,
  onToast,
}: LexiconRulesTabProps) {
  const [subTab, setSubTab] = useState<LexiconSubTab>("exceptions");

  // --- Sub-tab 1: Lexicon Exceptions ---
  const [entries, setEntries] = useState<LexiconEntry[]>([]);
  const [lexTotal, setLexTotal] = useState(0);
  const [lexLoading, setLexLoading] = useState(true);
  const [searchInput, setSearchInput] = useState("");
  const [originFilter, setOriginFilter] = useState("");
  const [visibleLimit, setVisibleLimit] = useState(120);

  const [showAddForm, setShowAddForm] = useState(false);
  const [addForm, setAddForm] = useState({
    bn_word: "",
    pa_clean: "",
    pa_vocalized: "",
    ipa: "",
    origin: "custom",
    category: "custom",
    allow_suffix_split: true,
  });
  const [addSaving, setAddSaving] = useState(false);

  const [editingId, setEditingId] = useState<number | null>(null);
  const [editDraft, setEditDraft] = useState({
    bn_word: "",
    pa_clean: "",
    pa_vocalized: "",
    ipa: "",
    origin: "custom",
    category: "custom",
    allow_suffix_split: true,
  });
  const [editSaving, setEditSaving] = useState(false);

  const [diffOpen, setDiffOpen] = useState(false);
  const [diffData, setDiffData] = useState<SeedDiffResponse | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffCategory, setDiffCategory] = useState<"lexicon" | "prefixes" | "suffixes">("lexicon");

  const [importOpen, setImportOpen] = useState(false);
  const [importText, setImportText] = useState("");
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState("");

  // --- Sub-tab 2: Prefix & Suffix Rules ---
  const [prefixes, setPrefixes] = useState<PrefixRule[]>([]);
  const [suffixes, setSuffixes] = useState<SuffixRule[]>([]);
  const [affixLoading, setAffixLoading] = useState(false);

  const [newPrefix, setNewPrefix] = useState({ bn_prefix: "", pa_prefix: "", pa_vocalized_prefix: "" });
  const [editPrefixId, setEditPrefixId] = useState<number | null>(null);
  const [editPrefixDraft, setEditPrefixDraft] = useState({
    bn_prefix: "",
    pa_prefix: "",
    pa_vocalized_prefix: "",
  });

  const [newSuffix, setNewSuffix] = useState({ bn_suffix: "", pa_suffix: "", pa_vocalized_suffix: "" });
  const [editSuffixId, setEditSuffixId] = useState<number | null>(null);
  const [editSuffixDraft, setEditSuffixDraft] = useState({
    bn_suffix: "",
    pa_suffix: "",
    pa_vocalized_suffix: "",
  });

  const [affixTestInput, setAffixTestInput] = useState("বেআইনি খবরদারি কিতাবগুলোতে");
  const [affixTestResult, setAffixTestResult] = useState<TranslateResponse | null>(null);
  const [affixTesting, setAffixTesting] = useState(false);

  // --- Sub-tab 3: G2P Review Queue ---
  const [queueItems, setQueueItems] = useState<ReviewItem[]>([]);
  const [queueTotal, setQueueTotal] = useState(0);
  const [queueLoading, setQueueLoading] = useState(false);
  const [promotingWord, setPromotingWord] = useState<string | null>(null);
  const [promoteDraft, setPromoteDraft] = useState({
    pa_clean: "",
    pa_vocalized: "",
    ipa: "",
    origin: "custom",
    category: "custom",
    allow_suffix_split: true,
  });
  const [promoteSaving, setPromoteSaving] = useState(false);

  // Fetch Exceptions
  const loadExceptions = useCallback(
    async (q: string, origin: string) => {
      setLexLoading(true);
      try {
        const res = await api.listExceptions({
          q: q.trim() || undefined,
          origin: origin || undefined,
        });
        setEntries(res.items);
        setLexTotal(res.total);
        setVisibleLimit(120);
      } catch (err: unknown) {
        onToast(err instanceof Error ? err.message : "Failed to load lexicon.", "error");
      } finally {
        setLexLoading(false);
      }
    },
    [onToast],
  );

  // Debounced exceptions load
  useEffect(() => {
    if (subTab !== "exceptions") return;
    const timer = window.setTimeout(() => {
      void loadExceptions(searchInput, originFilter);
    }, 220);
    return () => window.clearTimeout(timer);
  }, [subTab, searchInput, originFilter, loadExceptions]);

  const loadAffixes = useCallback(async () => {
    setAffixLoading(true);
    try {
      const [prefRes, suffRes] = await Promise.all([api.listPrefixes(), api.listSuffixes()]);
      setPrefixes(prefRes.items);
      setSuffixes(suffRes.items);
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to load affix rules.", "error");
    } finally {
      setAffixLoading(false);
    }
  }, [onToast]);

  const loadQueue = useCallback(async () => {
    setQueueLoading(true);
    try {
      const res = await api.getReviewQueue(200);
      setQueueItems(res.items);
      setQueueTotal(res.total);
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to load review queue.", "error");
    } finally {
      setQueueLoading(false);
    }
  }, [onToast]);

  useEffect(() => {
    void api
      .listPrefixes()
      .then((res) => setPrefixes(res.items))
      .catch(() => undefined);
    void api
      .listSuffixes()
      .then((res) => setSuffixes(res.items))
      .catch(() => undefined);
    void api
      .getReviewQueue(1)
      .then((res) => setQueueTotal(res.total))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    if (subTab === "affixes") void loadAffixes();
    if (subTab === "queue") void loadQueue();
  }, [subTab, loadAffixes, loadQueue]);

  // Load seed diff
  const loadDiff = useCallback(async () => {
    setDiffLoading(true);
    try {
      const res = await api.syncDiff();
      setDiffData(res);
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to compute seed diff.", "error");
    } finally {
      setDiffLoading(false);
    }
  }, [onToast]);

  const handleToggleDiff = () => {
    const next = !diffOpen;
    setDiffOpen(next);
    if (next && !diffData) {
      void loadDiff();
    }
  };

  const handleExport = async (target: SyncExportTarget) => {
    try {
      const res = await api.syncExport(target);
      downloadJsonFile(`dobhashi-${target}.json`, res);
      onToast(`Downloaded dobhashi-${target}.json (${res.total} items)`, "info");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : `Failed to export ${target}.`, "error");
    }
  };

  // Add exception
  const handleAddException = async (ev: FormEvent) => {
    ev.preventDefault();
    if (!writesEnabled) return;
    if (!addForm.bn_word.trim() || !addForm.pa_clean.trim()) return;
    setAddSaving(true);
    try {
      const res = await api.upsertException({
        bn_word: addForm.bn_word.trim(),
        pa_clean: addForm.pa_clean.trim(),
        pa_vocalized: addForm.pa_vocalized.trim() || null,
        ipa: addForm.ipa.trim(),
        origin: addForm.origin,
        category: addForm.category,
        allow_suffix_split: addForm.allow_suffix_split,
      });
      setAddForm({
        bn_word: "",
        pa_clean: "",
        pa_vocalized: "",
        ipa: "",
        origin: "custom",
        category: "custom",
        allow_suffix_split: true,
      });
      setShowAddForm(false);
      const saved = res.entry;
      const matchesOrigin =
        originFilter === "all" ||
        (saved.origin || "").toLowerCase() === originFilter.toLowerCase();
      if (!searchInput.trim() && matchesOrigin) {
        const exists = entries.some((e) => e.id === saved.id);
        setEntries((prev) => {
          const next = prev.some((e) => e.id === saved.id)
            ? prev.map((e) => (e.id === saved.id ? saved : e))
            : [...prev, saved];
          return next.sort(
            (a, b) => b.priority - a.priority || a.bn_word.localeCompare(b.bn_word),
          );
        });
        if (!exists) {
          setLexTotal((t) => t + 1);
        }
      } else {
        await loadExceptions(searchInput, originFilter);
      }
      if (diffOpen) void loadDiff();
      onToast("Lexicon entry saved", "success");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to save entry.", "error");
    } finally {
      setAddSaving(false);
    }
  };

  // Inline edit exception
  const startEditRow = (entry: LexiconEntry) => {
    setEditingId(entry.id);
    setEditDraft({
      bn_word: entry.bn_word,
      pa_clean: entry.pa_clean,
      pa_vocalized: entry.pa_vocalized,
      ipa: entry.ipa,
      origin: entry.origin || "custom",
      category: entry.category || "custom",
      allow_suffix_split: Boolean(entry.allow_suffix_split),
    });
  };

  const handleSaveEdit = async (entryId: number) => {
    if (!writesEnabled) return;
    if (!editDraft.bn_word.trim() || !editDraft.pa_clean.trim()) {
      onToast("Bengali word and clean Perso-Arabic output are required.", "error");
      return;
    }
    setEditSaving(true);
    try {
      const res = await api.updateExceptionById(entryId, {
        bn_word: editDraft.bn_word.trim(),
        pa_clean: editDraft.pa_clean.trim(),
        pa_vocalized: editDraft.pa_vocalized.trim() || null,
        ipa: editDraft.ipa.trim(),
        origin: editDraft.origin,
        category: editDraft.category,
        allow_suffix_split: editDraft.allow_suffix_split,
      });
      setEntries((prev) => prev.map((e) => (e.id === entryId ? res.entry : e)));
      setEditingId(null);
      if (diffOpen) void loadDiff();
      onToast(`Updated "${res.entry.bn_word}"`, "success");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to update entry.", "error");
    } finally {
      setEditSaving(false);
    }
  };

  const handleDeleteEntry = async (entry: LexiconEntry) => {
    if (!writesEnabled) return;
    if (!window.confirm(`Delete lexicon entry "${entry.bn_word}"?`)) return;
    try {
      await api.deleteException(entry.bn_word);
      setEntries((prev) => prev.filter((e) => e.id !== entry.id));
      setLexTotal((prev) => Math.max(0, prev - 1));
      if (diffOpen) void loadDiff();
      onToast(`Deleted "${entry.bn_word}"`, "info");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to delete entry.", "error");
    }
  };

  // Bulk import
  const handleImportFile = async (ev: ChangeEvent<HTMLInputElement>) => {
    const file = ev.target.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      setImportText(text);
      setImportError("");
    } catch {
      setImportError("Could not read selected file.");
    }
  };

  const handleImportSubmit = async () => {
    if (!writesEnabled) return;
    setImportError("");
    let parsed: ExceptionUpsertRequest[];
    try {
      parsed = parseExceptionsImport(importText);
    } catch (err: unknown) {
      setImportError(err instanceof Error ? err.message : "Invalid JSON.");
      return;
    }
    setImporting(true);
    try {
      const res = await api.importExceptions(parsed);
      setImportOpen(false);
      setImportText("");
      await loadExceptions(searchInput, originFilter);
      if (diffOpen) void loadDiff();
      onToast(`Imported ${res.imported} entries (total ${res.total})`, "success");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Import failed.";
      setImportError(msg);
      onToast(msg, "error");
    } finally {
      setImporting(false);
    }
  };

  // Affix handlers
  const handleRunAffixTest = async (textOverride?: string) => {
    const target = (textOverride ?? affixTestInput).trim();
    if (!target) return;
    setAffixTesting(true);
    try {
      const res = await api.translate(target);
      setAffixTestResult(res);
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Affix test failed.", "error");
    } finally {
      setAffixTesting(false);
    }
  };

  const handleAddPrefix = async (ev: FormEvent) => {
    ev.preventDefault();
    if (!writesEnabled || !newPrefix.bn_prefix.trim() || !newPrefix.pa_prefix.trim()) return;
    try {
      const res = await api.upsertPrefix({
        bn_prefix: newPrefix.bn_prefix.trim(),
        pa_prefix: newPrefix.pa_prefix.trim(),
        pa_vocalized_prefix: newPrefix.pa_vocalized_prefix.trim() || null,
      });
      setNewPrefix({ bn_prefix: "", pa_prefix: "", pa_vocalized_prefix: "" });
      setPrefixes((prev) => {
        const next = prev.some((r) => r.id === res.rule.id)
          ? prev.map((r) => (r.id === res.rule.id ? res.rule : r))
          : [...prev, res.rule];
        return next.sort(
          (a, b) => b.bn_prefix.length - a.bn_prefix.length || a.id - b.id,
        );
      });
      onToast("Prefix rule saved", "success");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to save prefix rule.", "error");
    }
  };

  const handleSavePrefixEdit = async () => {
    if (!writesEnabled || !editPrefixDraft.bn_prefix.trim() || !editPrefixDraft.pa_prefix.trim()) {
      return;
    }
    try {
      const res = await api.upsertPrefix({
        bn_prefix: editPrefixDraft.bn_prefix.trim(),
        pa_prefix: editPrefixDraft.pa_prefix.trim(),
        pa_vocalized_prefix: editPrefixDraft.pa_vocalized_prefix.trim() || null,
      });
      setEditPrefixId(null);
      setPrefixes((prev) => {
        const next = prev.some((r) => r.id === res.rule.id)
          ? prev.map((r) => (r.id === res.rule.id ? res.rule : r))
          : [...prev, res.rule];
        return next.sort(
          (a, b) => b.bn_prefix.length - a.bn_prefix.length || a.id - b.id,
        );
      });
      onToast("Prefix rule updated", "success");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to update prefix rule.", "error");
    }
  };

  const handleDeletePrefix = async (rule: PrefixRule) => {
    if (!writesEnabled || !window.confirm(`Delete prefix rule "${rule.bn_prefix}"?`)) return;
    try {
      await api.deletePrefix(rule.bn_prefix);
      setPrefixes((prev) => prev.filter((r) => r.id !== rule.id));
      onToast(`Deleted prefix "${rule.bn_prefix}"`, "info");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to delete prefix rule.", "error");
    }
  };

  const handleAddSuffix = async (ev: FormEvent) => {
    ev.preventDefault();
    if (!writesEnabled || !newSuffix.bn_suffix.trim() || !newSuffix.pa_suffix.trim()) return;
    try {
      const res = await api.upsertSuffix({
        bn_suffix: newSuffix.bn_suffix.trim(),
        pa_suffix: newSuffix.pa_suffix.trim(),
        pa_vocalized_suffix: newSuffix.pa_vocalized_suffix.trim() || null,
      });
      setNewSuffix({ bn_suffix: "", pa_suffix: "", pa_vocalized_suffix: "" });
      setSuffixes((prev) => {
        const next = prev.some((r) => r.id === res.rule.id)
          ? prev.map((r) => (r.id === res.rule.id ? res.rule : r))
          : [...prev, res.rule];
        return next.sort(
          (a, b) => b.bn_suffix.length - a.bn_suffix.length || a.id - b.id,
        );
      });
      onToast("Suffix rule saved", "success");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to save suffix rule.", "error");
    }
  };

  const handleSaveSuffixEdit = async () => {
    if (!writesEnabled || !editSuffixDraft.bn_suffix.trim() || !editSuffixDraft.pa_suffix.trim()) {
      return;
    }
    try {
      const res = await api.upsertSuffix({
        bn_suffix: editSuffixDraft.bn_suffix.trim(),
        pa_suffix: editSuffixDraft.pa_suffix.trim(),
        pa_vocalized_suffix: editSuffixDraft.pa_vocalized_suffix.trim() || null,
      });
      setEditSuffixId(null);
      setSuffixes((prev) => {
        const next = prev.some((r) => r.id === res.rule.id)
          ? prev.map((r) => (r.id === res.rule.id ? res.rule : r))
          : [...prev, res.rule];
        return next.sort(
          (a, b) => b.bn_suffix.length - a.bn_suffix.length || a.id - b.id,
        );
      });
      onToast("Suffix rule updated", "success");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to update suffix rule.", "error");
    }
  };

  const handleDeleteSuffix = async (rule: SuffixRule) => {
    if (!writesEnabled || !window.confirm(`Delete suffix rule "${rule.bn_suffix}"?`)) return;
    try {
      await api.deleteSuffix(rule.bn_suffix);
      setSuffixes((prev) => prev.filter((r) => r.id !== rule.id));
      onToast(`Deleted suffix "${rule.bn_suffix}"`, "info");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to delete suffix rule.", "error");
    }
  };

  // Review Queue handlers
  const handleSendQueueToNotes = async (item: ReviewItem) => {
    if (!writesEnabled) return;
    try {
      await api.createNote({
        bn_word: item.bn_word,
        context_sentence: item.sample_sentence,
        source_page: "review-queue",
        error_type: "g2p_bug",
        note: `Promoted from G2P Review Queue (seen ${item.seen_count}x)`,
      });
      onNotesChanged();
      onToast(`Sent "${item.bn_word}" to Correction Notes`, "success");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to create note.", "error");
    }
  };

  const handleOpenPromote = (item: ReviewItem) => {
    setPromotingWord(item.bn_word);
    setPromoteDraft({
      pa_clean: item.auto_output || "",
      pa_vocalized: item.auto_output || "",
      ipa: item.ipa_guess || "",
      origin: "custom",
      category: "custom",
      allow_suffix_split: true,
    });
  };

  const handleConfirmPromote = async (item: ReviewItem) => {
    if (!writesEnabled || !promoteDraft.pa_clean.trim()) return;
    setPromoteSaving(true);
    try {
      await api.upsertException({
        bn_word: item.bn_word,
        pa_clean: promoteDraft.pa_clean.trim(),
        pa_vocalized: promoteDraft.pa_vocalized.trim() || null,
        ipa: promoteDraft.ipa.trim(),
        origin: promoteDraft.origin,
        category: promoteDraft.category,
        allow_suffix_split: promoteDraft.allow_suffix_split,
      });
      await api.deleteReviewWord(item.bn_word).catch(() => undefined);
      setQueueItems((prev) => prev.filter((q) => q.bn_word !== item.bn_word));
      setQueueTotal((prev) => Math.max(0, prev - 1));
      setPromotingWord(null);
      onToast(`Promoted "${item.bn_word}" to lexicon`, "success");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to promote word.", "error");
    } finally {
      setPromoteSaving(false);
    }
  };

  const handleDismissQueueWord = async (bnWord: string) => {
    if (!writesEnabled) return;
    try {
      await api.deleteReviewWord(bnWord);
      setQueueItems((prev) => prev.filter((q) => q.bn_word !== bnWord));
      setQueueTotal((prev) => Math.max(0, prev - 1));
      onToast(`Dismissed "${bnWord}"`, "info");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to dismiss word.", "error");
    }
  };

  const handleClearQueue = async () => {
    if (!writesEnabled) return;
    if (!window.confirm(`Clear all ${queueTotal} items from the G2P Review Queue?`)) return;
    try {
      const res = await api.clearReviewQueue();
      setQueueItems([]);
      setQueueTotal(0);
      onToast(`Cleared ${res.cleared} queue items`, "info");
    } catch (err: unknown) {
      onToast(err instanceof Error ? err.message : "Failed to clear queue.", "error");
    }
  };

  const visibleEntries = useMemo(
    () => entries.slice(0, visibleLimit),
    [entries, visibleLimit],
  );

  const activeDiffBucket = diffData ? diffData[diffCategory] : null;

  return (
    <div className="workbench-stack">
      {/* Sub-tab bar */}
      <div className="subtab-bar" role="tablist" aria-label="Lexicon and rules sections">
        <button
          type="button"
          role="tab"
          aria-selected={subTab === "exceptions"}
          className={`note-status-pill${subTab === "exceptions" ? " active" : ""}`}
          onClick={() => setSubTab("exceptions")}
        >
          <span>Lexicon Exceptions</span>
          <span className="note-pill-count">{lexTotal}</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={subTab === "affixes"}
          className={`note-status-pill${subTab === "affixes" ? " active" : ""}`}
          onClick={() => setSubTab("affixes")}
        >
          <span>Prefix &amp; Suffix Rules</span>
          <span className="note-pill-count">{prefixes.length + suffixes.length}</span>
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={subTab === "queue"}
          className={`note-status-pill${subTab === "queue" ? " active" : ""}`}
          onClick={() => setSubTab("queue")}
        >
          <span>G2P Review Queue</span>
          <span className="note-pill-count">{queueTotal}</span>
        </button>
      </div>

      {!writesEnabled && (
        <div className="popover-readonly-note">
          Read-only mode is active. Searching, inspecting seed diffs, and exporting remain enabled;
          edits and deletes are disabled.
        </div>
      )}

      {/* ==================== SUB-TAB 1: LEXICON EXCEPTIONS ==================== */}
      {subTab === "exceptions" && (
        <div className="workbench-stack">
          <div className="card">
            <div className="card-header">
              <h2 className="card-title">Curated Lexicon Exceptions ({lexTotal})</h2>
              <div className="form-actions">
                <button
                  type="button"
                  className={`btn btn-sm btn-toggle${diffOpen ? " active" : ""}`}
                  onClick={handleToggleDiff}
                >
                  Seed Diff &amp; Git Sync
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={!writesEnabled}
                  onClick={() => {
                    setImportOpen(true);
                    setImportError("");
                  }}
                >
                  Import JSON
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  disabled={!writesEnabled}
                  onClick={() => setShowAddForm((v) => !v)}
                >
                  {showAddForm ? "Close Form" : "+ Add Entry"}
                </button>
              </div>
            </div>

            <div className="card-body">
              <div className="lex-filter-row">
                <div className="field">
                  <label htmlFor="lex-search">Search Bengali / Perso-Arabic / IPA</label>
                  <input
                    id="lex-search"
                    type="text"
                    placeholder="e.g. জরুরী, ضرورت, zɔruri…"
                    value={searchInput}
                    onChange={(ev) => setSearchInput(ev.target.value)}
                  />
                </div>
                <div className="field">
                  <label htmlFor="lex-origin">Origin Filter</label>
                  <select
                    id="lex-origin"
                    value={originFilter}
                    onChange={(ev) => setOriginFilter(ev.target.value)}
                  >
                    <option value="">All origins</option>
                    {ORIGIN_OPTIONS.map((o) => (
                      <option key={o} value={o}>
                        {o}
                      </option>
                    ))}
                  </select>
                </div>
                {(searchInput || originFilter) && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    onClick={() => {
                      setSearchInput("");
                      setOriginFilter("");
                    }}
                  >
                    Reset
                  </button>
                )}
              </div>

              {/* Seed Diff & Git Sync Drawer */}
              {diffOpen && (
                <div className="sync-drawer">
                  <div className="popover-header">
                    <span className="popover-title">Seed Diff &amp; Git Sync</span>
                    <div className="form-actions">
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={diffLoading}
                        onClick={() => void loadDiff()}
                      >
                        {diffLoading ? "Refreshing…" : "Refresh Diff"}
                      </button>
                      <button
                        type="button"
                        className="popover-close"
                        onClick={() => setDiffOpen(false)}
                        aria-label="Close diff drawer"
                      >
                        ×
                      </button>
                    </div>
                  </div>
                  <div className="card-body">
                    <div className="sync-download-row">
                      <span className="popover-section-label">1-Click JSON Downloads:</span>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => void handleExport("custom")}
                      >
                        Custom Diff
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => void handleExport("lexicon")}
                      >
                        Full Lexicon
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => void handleExport("affixes")}
                      >
                        Affix Rules
                      </button>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => void handleExport("golden")}
                      >
                        Golden Tests
                      </button>
                    </div>

                    {diffLoading && !diffData ? (
                      <div className="status-note">
                        Comparing live DB against seed JSON files…
                      </div>
                    ) : diffData ? (
                      <>
                        <div className="diff-summary-grid">
                          {(["lexicon", "prefixes", "suffixes"] as const).map((cat) => {
                            const b = diffData[cat];
                            return (
                              <button
                                key={cat}
                                type="button"
                                className={`diff-cat-card${diffCategory === cat ? " active" : ""}`}
                                onClick={() => setDiffCategory(cat)}
                              >
                                <span className="preview-label">{cat}</span>
                                <div className="diff-counts-row">
                                  <span className="badge badge-lexicon">+{b.added.length}</span>
                                  <span className="badge badge-stem-suffix">
                                    ~{b.modified.length}
                                  </span>
                                  <span className="badge badge-g2p_fallback">
                                    -{b.deleted.length}
                                  </span>
                                </div>
                              </button>
                            );
                          })}
                        </div>

                        {activeDiffBucket && (
                          <div className="diff-preview-list">
                            {activeDiffBucket.added.length === 0 &&
                            activeDiffBucket.modified.length === 0 &&
                            activeDiffBucket.deleted.length === 0 ? (
                              <div className="status-note">
                                No drift detected in <strong>{diffCategory}</strong> vs seed JSON.
                              </div>
                            ) : (
                              (["added", "modified", "deleted"] as const).map((kind) => {
                                const rows = activeDiffBucket[kind];
                                if (rows.length === 0) return null;
                                return (
                                  <div key={kind} className="diff-bucket-block">
                                    <div className="popover-section-label">
                                      {kind} ({rows.length})
                                    </div>
                                    <div className="diff-chips">
                                      {rows.slice(0, 40).map((row, idx) => {
                                        const label = String(
                                          row.bn_word ?? row.bn_prefix ?? row.bn_suffix ?? idx,
                                        );
                                        const target = String(
                                          row.pa_clean ?? row.pa_prefix ?? row.pa_suffix ?? "",
                                        );
                                        return (
                                          <span
                                            key={`${kind}-${label}-${idx}`}
                                            className={`diff-chip diff-chip-${kind}`}
                                          >
                                            <span className="cell-bn">{label}</span>
                                            {target && (
                                              <span className="diff-chip-pa">{target}</span>
                                            )}
                                          </span>
                                        );
                                      })}
                                      {rows.length > 40 && (
                                        <span className="status-note">
                                          +{rows.length - 40} more…
                                        </span>
                                      )}
                                    </div>
                                  </div>
                                );
                              })
                            )}
                          </div>
                        )}
                      </>
                    ) : null}
                  </div>
                </div>
              )}

              {/* Add Entry Form */}
              {showAddForm && writesEnabled && (
                <form className="inline-panel-form" onSubmit={(ev) => void handleAddException(ev)}>
                  <div className="popover-section-label">Add / Upsert Lexicon Entry</div>
                  <div className="form-grid-3">
                    <div className="field">
                      <label htmlFor="lex-add-bn">Bengali Word / Phrase *</label>
                      <input
                        id="lex-add-bn"
                        type="text"
                        className="input-bn"
                        value={addForm.bn_word}
                        onChange={(ev) => setAddForm((f) => ({ ...f, bn_word: ev.target.value }))}
                        required
                      />
                    </div>
                    <div className="field">
                      <label htmlFor="lex-add-clean">Perso-Arabic Clean *</label>
                      <input
                        id="lex-add-clean"
                        type="text"
                        className="input-pa"
                        value={addForm.pa_clean}
                        onChange={(ev) => setAddForm((f) => ({ ...f, pa_clean: ev.target.value }))}
                        required
                      />
                    </div>
                    <div className="field">
                      <label htmlFor="lex-add-voc">Vocalized (optional)</label>
                      <input
                        id="lex-add-voc"
                        type="text"
                        className="input-pa"
                        value={addForm.pa_vocalized}
                        onChange={(ev) =>
                          setAddForm((f) => ({ ...f, pa_vocalized: ev.target.value }))
                        }
                      />
                    </div>
                  </div>
                  <div className="note-form-grid note-form-grid-4" style={{ padding: 0 }}>
                    <div className="field">
                      <label htmlFor="lex-add-ipa">IPA</label>
                      <input
                        id="lex-add-ipa"
                        type="text"
                        className="input-mono"
                        value={addForm.ipa}
                        onChange={(ev) => setAddForm((f) => ({ ...f, ipa: ev.target.value }))}
                      />
                    </div>
                    <div className="field">
                      <label htmlFor="lex-add-origin">Origin</label>
                      <select
                        id="lex-add-origin"
                        value={addForm.origin}
                        onChange={(ev) => setAddForm((f) => ({ ...f, origin: ev.target.value }))}
                      >
                        {ORIGIN_OPTIONS.map((o) => (
                          <option key={o} value={o}>
                            {o}
                          </option>
                        ))}
                      </select>
                    </div>
                    <div className="field">
                      <label htmlFor="lex-add-cat">Category</label>
                      <select
                        id="lex-add-cat"
                        value={addForm.category}
                        onChange={(ev) => setAddForm((f) => ({ ...f, category: ev.target.value }))}
                      >
                        {CATEGORY_OPTIONS.map((c) => (
                          <option key={c} value={c}>
                            {c}
                          </option>
                        ))}
                      </select>
                    </div>
                    <label className="checkbox-field note-checkbox-align">
                      <input
                        type="checkbox"
                        checked={addForm.allow_suffix_split}
                        onChange={(ev) =>
                          setAddForm((f) => ({ ...f, allow_suffix_split: ev.target.checked }))
                        }
                      />
                      <span>Allow suffix split</span>
                    </label>
                  </div>
                  <div className="form-actions">
                    <button type="submit" className="btn btn-primary btn-sm" disabled={addSaving}>
                      {addSaving ? "Saving…" : "Save Entry"}
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => setShowAddForm(false)}
                    >
                      Cancel
                    </button>
                  </div>
                </form>
              )}
            </div>

            <div className="table-wrap">
              {lexLoading ? (
                <div className="empty-state">Loading lexicon entries…</div>
              ) : entries.length === 0 ? (
                <div className="empty-state">No lexicon entries match your filter.</div>
              ) : (
                <>
                  <table>
                    <thead>
                      <tr>
                        <th>Bengali</th>
                        <th>Clean</th>
                        <th>Vocalized</th>
                        <th>IPA</th>
                        <th>Origin / Cat</th>
                        <th style={{ width: "68px" }}>Split</th>
                        <th style={{ width: "145px" }}>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {visibleEntries.map((entry) => {
                        const isEditing = editingId === entry.id;
                        if (isEditing) {
                          return (
                            <tr key={entry.id} className="row-editing">
                              <td>
                                <input
                                  type="text"
                                  className="table-edit-input input-bn"
                                  aria-label="Edit Bengali word"
                                  value={editDraft.bn_word}
                                  onChange={(ev) =>
                                    setEditDraft((d) => ({ ...d, bn_word: ev.target.value }))
                                  }
                                />
                              </td>
                              <td>
                                <input
                                  type="text"
                                  className="table-edit-input input-pa"
                                  aria-label="Edit Perso-Arabic clean"
                                  value={editDraft.pa_clean}
                                  onChange={(ev) =>
                                    setEditDraft((d) => ({ ...d, pa_clean: ev.target.value }))
                                  }
                                />
                              </td>
                              <td>
                                <input
                                  type="text"
                                  className="table-edit-input input-pa"
                                  aria-label="Edit Perso-Arabic vocalized"
                                  value={editDraft.pa_vocalized}
                                  onChange={(ev) =>
                                    setEditDraft((d) => ({ ...d, pa_vocalized: ev.target.value }))
                                  }
                                />
                              </td>
                              <td>
                                <input
                                  type="text"
                                  className="table-edit-input input-mono"
                                  aria-label="Edit IPA"
                                  value={editDraft.ipa}
                                  onChange={(ev) =>
                                    setEditDraft((d) => ({ ...d, ipa: ev.target.value }))
                                  }
                                />
                              </td>
                              <td>
                                <div className="table-edit-stack">
                                  <select
                                    aria-label="Edit origin"
                                    value={editDraft.origin}
                                    onChange={(ev) =>
                                      setEditDraft((d) => ({ ...d, origin: ev.target.value }))
                                    }
                                  >
                                    {optionsWithCurrent(ORIGIN_OPTIONS, editDraft.origin).map((o) => (
                                      <option key={o} value={o}>
                                        {o}
                                      </option>
                                    ))}
                                  </select>
                                  <select
                                    aria-label="Edit category"
                                    value={editDraft.category}
                                    onChange={(ev) =>
                                      setEditDraft((d) => ({ ...d, category: ev.target.value }))
                                    }
                                  >
                                    {optionsWithCurrent(CATEGORY_OPTIONS, editDraft.category).map(
                                      (c) => (
                                        <option key={c} value={c}>
                                          {c}
                                        </option>
                                      ),
                                    )}
                                  </select>
                                </div>
                              </td>
                              <td>
                                <input
                                  type="checkbox"
                                  aria-label="Allow suffix split"
                                  checked={editDraft.allow_suffix_split}
                                  onChange={(ev) =>
                                    setEditDraft((d) => ({
                                      ...d,
                                      allow_suffix_split: ev.target.checked,
                                    }))
                                  }
                                />
                              </td>
                              <td>
                                <div className="row-actions-wrap">
                                  <button
                                    type="button"
                                    className="btn btn-primary btn-sm"
                                    disabled={editSaving}
                                    onClick={() => void handleSaveEdit(entry.id)}
                                  >
                                    Save
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn-sm"
                                    onClick={() => setEditingId(null)}
                                  >
                                    Cancel
                                  </button>
                                </div>
                              </td>
                            </tr>
                          );
                        }

                        return (
                          <tr key={entry.id}>
                            <td className="cell-bn">{entry.bn_word}</td>
                            <td className="cell-pa">{entry.pa_clean}</td>
                            <td className="cell-pa">{entry.pa_vocalized}</td>
                            <td className="cell-ipa">{entry.ipa ? `/${entry.ipa}/` : "—"}</td>
                            <td>
                              <span className="origin-tag" style={{ marginLeft: 0 }}>
                                {entry.origin || "unknown"}
                              </span>
                              <div className="status-note">{entry.category}</div>
                            </td>
                            <td className="cell-ipa">{entry.allow_suffix_split ? "yes" : "no"}</td>
                            <td>
                              <div className="row-actions-wrap">
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  disabled={!writesEnabled}
                                  onClick={() => startEditRow(entry)}
                                >
                                  Edit
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-danger btn-sm"
                                  disabled={!writesEnabled}
                                  onClick={() => void handleDeleteEntry(entry)}
                                >
                                  Delete
                                </button>
                              </div>
                            </td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                  {entries.length > visibleLimit && (
                    <div className="table-more-bar">
                      <span className="status-note">
                        Showing {visibleLimit} of {entries.length} entries
                      </span>
                      <button
                        type="button"
                        className="btn btn-sm"
                        onClick={() => setVisibleLimit((prev) => prev + 120)}
                      >
                        Show 120 more
                      </button>
                    </div>
                  )}
                </>
              )}
            </div>
          </div>
        </div>
      )}

      {/* ==================== SUB-TAB 2: PREFIX & SUFFIX RULES ==================== */}
      {subTab === "affixes" && (
        <div className="workbench-stack">
          {/* Live Affix Test Box */}
          <div className="card">
            <div className="card-header">
              <h2 className="card-title">Live Affix &amp; Root Decomposition Test</h2>
              <div className="samples-row">
                {AFFIX_TEST_SAMPLES.map((sample) => (
                  <button
                    key={sample}
                    type="button"
                    className="chip"
                    onClick={() => {
                      setAffixTestInput(sample);
                      void handleRunAffixTest(sample);
                    }}
                  >
                    {sample}
                  </button>
                ))}
              </div>
            </div>
            <div className="card-body">
              <div className="affix-test-row">
                <input
                  type="text"
                  className="input-bn"
                  aria-label="Test Bengali word for affix decomposition"
                  placeholder="Enter a Bengali word or phrase…"
                  value={affixTestInput}
                  onChange={(ev) => setAffixTestInput(ev.target.value)}
                />
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={affixTesting}
                  onClick={() => void handleRunAffixTest()}
                >
                  {affixTesting ? "Testing…" : "Test Affix Split"}
                </button>
              </div>
              {affixTestResult && (
                <div className="trace-chip-grid">
                  {affixTestResult.tokens.map((tok, idx) => (
                    <div key={`${tok.original}-${idx}`} className="trace-chip">
                      <span className="cell-bn">{tok.original}</span>
                      <span className="cell-pa">{tok.clean}</span>
                      {tok.vocalized && tok.vocalized !== tok.clean && (
                        <span className="scanner-voc-sub">{tok.vocalized}</span>
                      )}
                      <span className={badgeClass(tok.source_layer)}>{tok.source_layer}</span>
                      {tok.origin && <span className="origin-tag">{tok.origin}</span>}
                      {tok.ipa && <span className="cell-ipa">/{tok.ipa}/</span>}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          <div className="split-grid">
            {/* Prefix Rules */}
            <div className="card">
              <div className="card-header">
                <h2 className="card-title">Prefix Rules ({prefixes.length})</h2>
              </div>
              <div className="card-body">
                {writesEnabled && (
                  <form className="affix-add-form" onSubmit={(ev) => void handleAddPrefix(ev)}>
                    <input
                      type="text"
                      className="input-bn"
                      placeholder="bn prefix (বে)"
                      value={newPrefix.bn_prefix}
                      onChange={(ev) =>
                        setNewPrefix((p) => ({ ...p, bn_prefix: ev.target.value }))
                      }
                      required
                    />
                    <input
                      type="text"
                      className="input-pa"
                      placeholder="clean (بے)"
                      value={newPrefix.pa_prefix}
                      onChange={(ev) =>
                        setNewPrefix((p) => ({ ...p, pa_prefix: ev.target.value }))
                      }
                      required
                    />
                    <input
                      type="text"
                      className="input-pa"
                      placeholder="vocalized"
                      value={newPrefix.pa_vocalized_prefix}
                      onChange={(ev) =>
                        setNewPrefix((p) => ({ ...p, pa_vocalized_prefix: ev.target.value }))
                      }
                    />
                    <button type="submit" className="btn btn-primary btn-sm">
                      Add
                    </button>
                  </form>
                )}
              </div>
              <div className="table-wrap">
                {affixLoading ? (
                  <div className="empty-state">Loading prefixes…</div>
                ) : prefixes.length === 0 ? (
                  <div className="empty-state">No prefix rules found.</div>
                ) : (
                  <table>
                    <thead>
                      <tr>
                        <th>BN Prefix</th>
                        <th>PA Clean</th>
                        <th>PA Vocalized</th>
                        <th style={{ width: "130px" }}>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {prefixes.map((rule) =>
                        editPrefixId === rule.id ? (
                          <tr key={rule.id} className="row-editing">
                            <td className="cell-bn">{rule.bn_prefix}</td>
                            <td>
                              <input
                                type="text"
                                className="table-edit-input input-pa"
                                value={editPrefixDraft.pa_prefix}
                                onChange={(ev) =>
                                  setEditPrefixDraft((d) => ({ ...d, pa_prefix: ev.target.value }))
                                }
                              />
                            </td>
                            <td>
                              <input
                                type="text"
                                className="table-edit-input input-pa"
                                value={editPrefixDraft.pa_vocalized_prefix}
                                onChange={(ev) =>
                                  setEditPrefixDraft((d) => ({
                                    ...d,
                                    pa_vocalized_prefix: ev.target.value,
                                  }))
                                }
                              />
                            </td>
                            <td>
                              <div className="row-actions-wrap">
                                <button
                                  type="button"
                                  className="btn btn-primary btn-sm"
                                  onClick={() => void handleSavePrefixEdit()}
                                >
                                  Save
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  onClick={() => setEditPrefixId(null)}
                                >
                                  Cancel
                                </button>
                              </div>
                            </td>
                          </tr>
                        ) : (
                          <tr key={rule.id}>
                            <td className="cell-bn">{rule.bn_prefix}</td>
                            <td className="cell-pa">{rule.pa_prefix}</td>
                            <td className="cell-pa">{rule.pa_vocalized_prefix}</td>
                            <td>
                              <div className="row-actions-wrap">
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  disabled={!writesEnabled}
                                  onClick={() => {
                                    setEditPrefixId(rule.id);
                                    setEditPrefixDraft({
                                      bn_prefix: rule.bn_prefix,
                                      pa_prefix: rule.pa_prefix,
                                      pa_vocalized_prefix: rule.pa_vocalized_prefix,
                                    });
                                  }}
                                >
                                  Edit
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-danger btn-sm"
                                  disabled={!writesEnabled}
                                  onClick={() => void handleDeletePrefix(rule)}
                                >
                                  Delete
                                </button>
                              </div>
                            </td>
                          </tr>
                        ),
                      )}
                    </tbody>
                  </table>
                )}
              </div>
            </div>

            {/* Suffix Rules */}
            <div className="card">
              <div className="card-header">
                <h2 className="card-title">Suffix Rules ({suffixes.length})</h2>
              </div>
              <div className="card-body">
                {writesEnabled && (
                  <form className="affix-add-form" onSubmit={(ev) => void handleAddSuffix(ev)}>
                    <input
                      type="text"
                      className="input-bn"
                      placeholder="bn suffix (গুলো)"
                      value={newSuffix.bn_suffix}
                      onChange={(ev) =>
                        setNewSuffix((s) => ({ ...s, bn_suffix: ev.target.value }))
                      }
                      required
                    />
                    <input
                      type="text"
                      className="input-pa"
                      placeholder="clean (گلو)"
                      value={newSuffix.pa_suffix}
                      onChange={(ev) =>
                        setNewSuffix((s) => ({ ...s, pa_suffix: ev.target.value }))
                      }
                      required
                    />
                    <input
                      type="text"
                      className="input-pa"
                      placeholder="vocalized"
                      value={newSuffix.pa_vocalized_suffix}
                      onChange={(ev) =>
                        setNewSuffix((s) => ({ ...s, pa_vocalized_suffix: ev.target.value }))
                      }
                    />
                    <button type="submit" className="btn btn-primary btn-sm">
                      Add
                    </button>
                  </form>
                )}
              </div>
              <div className="table-wrap">
                {affixLoading ? (
                  <div className="empty-state">Loading suffixes…</div>
                ) : suffixes.length === 0 ? (
                  <div className="empty-state">No suffix rules found.</div>
                ) : (
                  <table>
                    <thead>
                      <tr>
                        <th>BN Suffix</th>
                        <th>PA Clean</th>
                        <th>PA Vocalized</th>
                        <th style={{ width: "130px" }}>Actions</th>
                      </tr>
                    </thead>
                    <tbody>
                      {suffixes.map((rule) =>
                        editSuffixId === rule.id ? (
                          <tr key={rule.id} className="row-editing">
                            <td className="cell-bn">{rule.bn_suffix}</td>
                            <td>
                              <input
                                type="text"
                                className="table-edit-input input-pa"
                                value={editSuffixDraft.pa_suffix}
                                onChange={(ev) =>
                                  setEditSuffixDraft((d) => ({ ...d, pa_suffix: ev.target.value }))
                                }
                              />
                            </td>
                            <td>
                              <input
                                type="text"
                                className="table-edit-input input-pa"
                                value={editSuffixDraft.pa_vocalized_suffix}
                                onChange={(ev) =>
                                  setEditSuffixDraft((d) => ({
                                    ...d,
                                    pa_vocalized_suffix: ev.target.value,
                                  }))
                                }
                              />
                            </td>
                            <td>
                              <div className="row-actions-wrap">
                                <button
                                  type="button"
                                  className="btn btn-primary btn-sm"
                                  onClick={() => void handleSaveSuffixEdit()}
                                >
                                  Save
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  onClick={() => setEditSuffixId(null)}
                                >
                                  Cancel
                                </button>
                              </div>
                            </td>
                          </tr>
                        ) : (
                          <tr key={rule.id}>
                            <td className="cell-bn">{rule.bn_suffix}</td>
                            <td className="cell-pa">{rule.pa_suffix}</td>
                            <td className="cell-pa">{rule.pa_vocalized_suffix}</td>
                            <td>
                              <div className="row-actions-wrap">
                                <button
                                  type="button"
                                  className="btn btn-sm"
                                  disabled={!writesEnabled}
                                  onClick={() => {
                                    setEditSuffixId(rule.id);
                                    setEditSuffixDraft({
                                      bn_suffix: rule.bn_suffix,
                                      pa_suffix: rule.pa_suffix,
                                      pa_vocalized_suffix: rule.pa_vocalized_suffix,
                                    });
                                  }}
                                >
                                  Edit
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-danger btn-sm"
                                  disabled={!writesEnabled}
                                  onClick={() => void handleDeleteSuffix(rule)}
                                >
                                  Delete
                                </button>
                              </div>
                            </td>
                          </tr>
                        ),
                      )}
                    </tbody>
                  </table>
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ==================== SUB-TAB 3: G2P REVIEW QUEUE ==================== */}
      {subTab === "queue" && (
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">G2P Review Queue ({queueTotal})</h2>
            <div className="form-actions">
              <button
                type="button"
                className="btn btn-sm"
                disabled={queueLoading}
                onClick={() => void loadQueue()}
              >
                Refresh
              </button>
              <button
                type="button"
                className="btn btn-danger btn-sm"
                disabled={!writesEnabled || queueTotal === 0}
                onClick={() => void handleClearQueue()}
              >
                Clear Queue
              </button>
            </div>
          </div>

          <div className="table-wrap">
            {queueLoading ? (
              <div className="empty-state">Loading G2P review queue…</div>
            ) : queueItems.length === 0 ? (
              <div className="empty-state">
                Review queue is empty. Unseen words falling through to G2P appear here.
              </div>
            ) : (
              <table>
                <thead>
                  <tr>
                    <th>Bengali Word</th>
                    <th style={{ width: "68px" }}>Seen</th>
                    <th>Auto Output</th>
                    <th>IPA Guess</th>
                    <th>Sample Context</th>
                    <th style={{ width: "265px" }}>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {queueItems.map((item) => {
                    const isPromoting = promotingWord === item.bn_word;
                    return (
                      <Fragment key={item.bn_word}>
                        <tr>
                          <td className="cell-bn">{item.bn_word}</td>
                          <td className="cell-ipa">×{item.seen_count}</td>
                          <td className="cell-pa">{item.auto_output}</td>
                          <td className="cell-ipa">
                            {item.ipa_guess ? `/${item.ipa_guess}/` : "—"}
                          </td>
                          <td className="scanner-context-cell">{item.sample_sentence || "—"}</td>
                          <td>
                            <div className="row-actions-wrap">
                              <button
                                type="button"
                                className="btn btn-amber btn-sm"
                                disabled={!writesEnabled}
                                onClick={() => void handleSendQueueToNotes(item)}
                              >
                                Send to Notes
                              </button>
                              <button
                                type="button"
                                className="btn btn-primary btn-sm"
                                disabled={!writesEnabled}
                                onClick={() =>
                                  isPromoting ? setPromotingWord(null) : handleOpenPromote(item)
                                }
                              >
                                {isPromoting ? "Close" : "Promote"}
                              </button>
                              <button
                                type="button"
                                className="btn btn-danger btn-sm"
                                disabled={!writesEnabled}
                                onClick={() => void handleDismissQueueWord(item.bn_word)}
                              >
                                Dismiss
                              </button>
                            </div>
                          </td>
                        </tr>
                        {isPromoting && (
                          <tr className="trace-expand-row">
                            <td colSpan={6}>
                              <div className="inline-panel-form">
                                <div className="popover-section-label">
                                  Promote “{item.bn_word}” Directly to Lexicon
                                </div>
                                <div className="form-grid-3">
                                  <div className="field">
                                    <label>Perso-Arabic Clean *</label>
                                    <input
                                      type="text"
                                      className="input-pa"
                                      value={promoteDraft.pa_clean}
                                      onChange={(ev) =>
                                        setPromoteDraft((d) => ({
                                          ...d,
                                          pa_clean: ev.target.value,
                                        }))
                                      }
                                    />
                                  </div>
                                  <div className="field">
                                    <label>Vocalized</label>
                                    <input
                                      type="text"
                                      className="input-pa"
                                      value={promoteDraft.pa_vocalized}
                                      onChange={(ev) =>
                                        setPromoteDraft((d) => ({
                                          ...d,
                                          pa_vocalized: ev.target.value,
                                        }))
                                      }
                                    />
                                  </div>
                                  <div className="field">
                                    <label>IPA</label>
                                    <input
                                      type="text"
                                      className="input-mono"
                                      value={promoteDraft.ipa}
                                      onChange={(ev) =>
                                        setPromoteDraft((d) => ({ ...d, ipa: ev.target.value }))
                                      }
                                    />
                                  </div>
                                </div>
                                <div className="form-actions">
                                  <select
                                    aria-label="Origin"
                                    className="compact-select"
                                    value={promoteDraft.origin}
                                    onChange={(ev) =>
                                      setPromoteDraft((d) => ({ ...d, origin: ev.target.value }))
                                    }
                                  >
                                    {ORIGIN_OPTIONS.map((o) => (
                                      <option key={o} value={o}>
                                        {o}
                                      </option>
                                    ))}
                                  </select>
                                  <select
                                    aria-label="Category"
                                    className="compact-select"
                                    value={promoteDraft.category}
                                    onChange={(ev) =>
                                      setPromoteDraft((d) => ({
                                        ...d,
                                        category: ev.target.value,
                                      }))
                                    }
                                  >
                                    {CATEGORY_OPTIONS.map((c) => (
                                      <option key={c} value={c}>
                                        {c}
                                      </option>
                                    ))}
                                  </select>
                                  <label className="checkbox-field">
                                    <input
                                      type="checkbox"
                                      checked={promoteDraft.allow_suffix_split}
                                      onChange={(ev) =>
                                        setPromoteDraft((d) => ({
                                          ...d,
                                          allow_suffix_split: ev.target.checked,
                                        }))
                                      }
                                    />
                                    <span>Allow suffix split</span>
                                  </label>
                                  <button
                                    type="button"
                                    className="btn btn-primary btn-sm"
                                    disabled={promoteSaving || !promoteDraft.pa_clean.trim()}
                                    onClick={() => void handleConfirmPromote(item)}
                                  >
                                    {promoteSaving ? "Saving…" : "Save & Remove from Queue"}
                                  </button>
                                </div>
                              </div>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    );
                  })}
                </tbody>
              </table>
            )}
          </div>
        </div>
      )}

      {/* Bulk Import JSON Modal */}
      {importOpen && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="Bulk Import Lexicon JSON"
          onClick={(ev) => {
            if (ev.target === ev.currentTarget) setImportOpen(false);
          }}
        >
          <div className="modal-panel modal-panel-sm">
            <div className="modal-header">
              <h3 className="modal-title">Bulk Import Lexicon JSON</h3>
              <button
                type="button"
                className="popover-close"
                onClick={() => setImportOpen(false)}
                aria-label="Close modal"
              >
                ×
              </button>
            </div>
            <div className="modal-content workbench-stack">
              <div className="field">
                <label htmlFor="lex-import-file">Load JSON File</label>
                <input
                  id="lex-import-file"
                  type="file"
                  accept="application/json,.json"
                  onChange={(ev) => void handleImportFile(ev)}
                />
              </div>
              <div className="field">
                <label htmlFor="lex-import-text">Or Paste JSON Array / Export Payload</label>
                <textarea
                  id="lex-import-text"
                  className="input-mono"
                  rows={10}
                  placeholder='[{"bn_word":"জরুরী","pa_clean":"ضروری","pa_vocalized":"ضَرُورِی","origin":"arabic"}]'
                  value={importText}
                  onChange={(ev) => setImportText(ev.target.value)}
                />
              </div>
              {importError && <div className="popover-error">{importError}</div>}
              <div className="form-actions">
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={importing || !importText.trim()}
                  onClick={() => void handleImportSubmit()}
                >
                  {importing ? "Importing…" : "Import Entries"}
                </button>
                <button type="button" className="btn" onClick={() => setImportOpen(false)}>
                  Cancel
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
