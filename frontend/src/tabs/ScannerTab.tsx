import { type FormEvent, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import type { ScannerItem, ScannerResponse, ToastKind } from "../types";

const MAX_SCAN_TEXT = 100_000;
const WIKI_PRESETS = ["ঢাকা", "বাংলাদেশ", "বাংলা ভাষা", "ইতিহাস"] as const;

interface CoverageSegment {
  key: string;
  label: string;
  count: number;
  pct: number;
  colorClass: string;
}

interface BatchProgress {
  phase: "adding" | "ai";
  done: number;
  total: number;
  currentWord: string;
  succeeded: number;
  failed: number;
  cancelled: boolean;
  lastError: string;
}

interface ScannerTabProps {
  writesEnabled: boolean;
  onNotesChanged: () => void;
  onToast: (message: string, kind?: ToastKind) => void;
}

export function ScannerTab({ writesEnabled, onNotesChanged, onToast }: ScannerTabProps) {
  const [inputMode, setInputMode] = useState<"text" | "wiki">("text");
  const [textInput, setTextInput] = useState("");
  const [wikiTitle, setWikiTitle] = useState("ঢাকা");
  const [limit, setLimit] = useState(100);

  const [scanning, setScanning] = useState(false);
  const [scanError, setScanError] = useState("");
  const [result, setResult] = useState<ScannerResponse | null>(null);

  const [selectedWords, setSelectedWords] = useState<Set<string>>(new Set());
  const [autoRunAi, setAutoRunAi] = useState(false);
  const [batchRunning, setBatchRunning] = useState(false);
  const [batchProgress, setBatchProgress] = useState<BatchProgress | null>(null);
  const cancelRef = useRef(false);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      cancelRef.current = true;
    };
  }, []);

  const handleScan = async (ev: FormEvent) => {
    ev.preventDefault();
    setScanError("");
    const payload =
      inputMode === "wiki"
        ? { wiki_title: wikiTitle.trim(), limit }
        : { text: textInput.trim(), limit };

    if (inputMode === "wiki" && !payload.wiki_title) {
      setScanError("Enter a Bengali Wikipedia article title to scan.");
      return;
    }
    if (inputMode === "text" && !payload.text) {
      setScanError("Paste Bengali text to scan.");
      return;
    }

    setScanning(true);
    try {
      const data = await api.scan(payload);
      if (!mountedRef.current) return;
      setResult(data);
      setSelectedWords(new Set());
      setBatchProgress(null);
      onToast(
        `Scanned ${data.total_tokens.toLocaleString()} tokens (${data.coverage_pct.toFixed(1)}% covered)`,
        "info",
      );
    } catch (err: unknown) {
      if (!mountedRef.current) return;
      const msg = err instanceof Error ? err.message : "Scan failed.";
      setScanError(msg);
      onToast(msg, "error");
    } finally {
      if (mountedRef.current) {
        setScanning(false);
      }
    }
  };

  const coverageSegments = useMemo<CoverageSegment[]>(() => {
    if (!result) return [];
    const lc = result.layer_counts || {};
    const defs = [
      { key: "lexicon", label: "Lexicon", colorClass: "cov-lexicon" },
      { key: "phrase", label: "Phrase", colorClass: "cov-phrase" },
      { key: "affix+root", label: "Affix+Root", colorClass: "cov-affix" },
      { key: "stem+suffix", label: "Stem+Suffix", colorClass: "cov-stem" },
      { key: "g2p_fallback", label: "G2P Fallback", colorClass: "cov-g2p" },
    ];
    const trackedTotal = defs.reduce((sum, d) => sum + (lc[d.key] ?? 0), 0);
    const denom = trackedTotal > 0 ? trackedTotal : result.total_tokens || 1;
    return defs.map((d) => {
      const count = lc[d.key] ?? 0;
      return {
        key: d.key,
        label: d.label,
        count,
        pct: Math.round((count / denom) * 1000) / 10,
        colorClass: d.colorClass,
      };
    });
  }, [result]);

  const otherTokensCount = useMemo(() => {
    if (!result) return 0;
    const lc = result.layer_counts || {};
    const tracked =
      (lc.lexicon ?? 0) +
      (lc.phrase ?? 0) +
      (lc["affix+root"] ?? 0) +
      (lc["stem+suffix"] ?? 0) +
      (lc.g2p_fallback ?? 0);
    return Math.max(0, result.total_tokens - tracked);
  }, [result]);

  const toggleWord = (word: string) => {
    setSelectedWords((prev) => {
      const next = new Set(prev);
      if (next.has(word)) next.delete(word);
      else next.add(word);
      return next;
    });
  };

  const selectAllUnflagged = () => {
    if (!result) return;
    setSelectedWords(new Set(result.items.filter((it) => !it.flagged).map((it) => it.bn_word)));
  };

  const clearSelection = () => setSelectedWords(new Set());

  const handleAddSelectedToNotes = async () => {
    if (!writesEnabled || !result || selectedWords.size === 0 || batchRunning) return;

    const chosen: ScannerItem[] = result.items.filter((it) => selectedWords.has(it.bn_word));
    if (chosen.length === 0) return;

    cancelRef.current = false;
    setBatchRunning(true);
    setBatchProgress({
      phase: "adding",
      done: 0,
      total: chosen.length,
      currentWord: chosen[0].bn_word,
      succeeded: 0,
      failed: 0,
      cancelled: false,
      lastError: "",
    });

    const createdNoteIds: { id: number; word: string }[] = [];
    const newlyFlagged = new Set<string>();
    let addSucceeded = 0;
    let addFailed = 0;
    let addLastError = "";
    let cancelled = false;

    for (let i = 0; i < chosen.length; i += 1) {
      if (cancelRef.current) {
        cancelled = true;
        break;
      }
      const item = chosen[i];
      if (mountedRef.current) {
        setBatchProgress({
          phase: "adding",
          done: i,
          total: chosen.length,
          currentWord: item.bn_word,
          succeeded: addSucceeded,
          failed: addFailed,
          cancelled: false,
          lastError: addLastError,
        });
      }
      try {
        const res = await api.createNote({
          bn_word: item.bn_word,
          context_sentence: item.context_sentence,
          source_page: result.source,
          error_type: "g2p_bug",
          note: `Scanner fallback (seen ${item.count}x)`,
        });
        addSucceeded += 1;
        newlyFlagged.add(item.bn_word);
        createdNoteIds.push({ id: res.note.id, word: item.bn_word });
      } catch (err: unknown) {
        addFailed += 1;
        addLastError = err instanceof Error ? err.message : String(err);
      }
    }

    if (newlyFlagged.size > 0) {
      if (mountedRef.current) {
        setResult((prev) =>
          prev
            ? {
                ...prev,
                items: prev.items.map((it) =>
                  newlyFlagged.has(it.bn_word) ? { ...it, flagged: true } : it,
                ),
              }
            : prev,
        );
        setSelectedWords(new Set());
      }
      onNotesChanged();
    }

    if (autoRunAi && createdNoteIds.length > 0 && !cancelled) {
      let aiSucceeded = 0;
      let aiFailed = 0;
      let aiLastError = "";
      for (let i = 0; i < createdNoteIds.length; i += 1) {
        if (cancelRef.current) {
          cancelled = true;
          break;
        }
        const entry = createdNoteIds[i];
        if (mountedRef.current) {
          setBatchProgress({
            phase: "ai",
            done: i,
            total: createdNoteIds.length,
            currentWord: entry.word,
            succeeded: aiSucceeded,
            failed: aiFailed,
            cancelled: false,
            lastError: aiLastError,
          });
        }
        try {
          await api.suggestNote(entry.id);
          aiSucceeded += 1;
        } catch (err: unknown) {
          aiFailed += 1;
          aiLastError = err instanceof Error ? err.message : String(err);
        }
      }
      if (!mountedRef.current) return;
      const summaryError = aiLastError || addLastError;
      setBatchProgress({
        phase: "ai",
        done: cancelled ? aiSucceeded + aiFailed : createdNoteIds.length,
        total: createdNoteIds.length,
        currentWord: "",
        succeeded: aiSucceeded,
        failed: aiFailed,
        cancelled,
        lastError: summaryError,
      });
      onNotesChanged();
      const errSuffix = summaryError ? ` — ${summaryError}` : "";
      onToast(
        cancelled
          ? `Added ${addSucceeded} notes; AI stopped early (${aiSucceeded}/${createdNoteIds.length})${errSuffix}`
          : `Added ${addSucceeded} notes; AI ready on ${aiSucceeded}/${createdNoteIds.length}${aiFailed > 0 ? ` (${aiFailed} failed)` : ""}${errSuffix}`,
        aiFailed > 0 ? "error" : cancelled ? "info" : "success",
      );
    } else {
      if (!mountedRef.current) return;
      setBatchProgress({
        phase: "adding",
        done: addSucceeded + addFailed,
        total: chosen.length,
        currentWord: "",
        succeeded: addSucceeded,
        failed: addFailed,
        cancelled,
        lastError: addLastError,
      });
      const errSuffix = addLastError ? ` — ${addLastError}` : "";
      onToast(
        cancelled
          ? `Cancelled after adding ${addSucceeded}/${chosen.length} notes${errSuffix}`
          : `Added ${addSucceeded} word${addSucceeded === 1 ? "" : "s"} to Correction Notes${addFailed > 0 ? ` (${addFailed} failed)` : ""}${errSuffix}`,
        addFailed > 0 ? "error" : "success",
      );
    }

    if (mountedRef.current) {
      setBatchRunning(false);
    }
  };

  const progressPct =
    batchProgress && batchProgress.total > 0
      ? Math.round((batchProgress.done / batchProgress.total) * 100)
      : 0;

  return (
    <div className="workbench-stack">
      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Corpus &amp; Wikipedia Scanner</h2>
          <div className="segmented" role="group" aria-label="Scanner input mode">
            <button
              type="button"
              className={inputMode === "text" ? "active" : ""}
              onClick={() => {
                setInputMode("text");
                setScanError("");
              }}
            >
              Paste Text
            </button>
            <button
              type="button"
              className={inputMode === "wiki" ? "active" : ""}
              onClick={() => {
                setInputMode("wiki");
                setScanError("");
              }}
            >
              Wikipedia Article
            </button>
          </div>
        </div>

        <form className="card-body" onSubmit={(ev) => void handleScan(ev)}>
          {inputMode === "text" ? (
            <div className="field">
              <div className="field-label-row">
                <label htmlFor="scanner-text-input">Bengali Text (up to 100,000 chars)</label>
                <span className="status-note">
                  {textInput.length.toLocaleString()} / {MAX_SCAN_TEXT.toLocaleString()}
                </span>
              </div>
              <textarea
                id="scanner-text-input"
                className="bn-input"
                rows={7}
                maxLength={MAX_SCAN_TEXT}
                placeholder="Paste a Bengali passage, article, or book excerpt to rank G2P fallback words…"
                value={textInput}
                onChange={(ev) => setTextInput(ev.target.value)}
              />
            </div>
          ) : (
            <div className="workbench-stack">
              <div className="field">
                <label htmlFor="scanner-wiki-title">Bengali Wikipedia Article Title</label>
                <input
                  id="scanner-wiki-title"
                  type="text"
                  className="input-bn"
                  dir="ltr"
                  lang="bn"
                  maxLength={200}
                  placeholder="e.g. ঢাকা, বাংলাদেশ, ইতিহাস"
                  value={wikiTitle}
                  onChange={(ev) => setWikiTitle(ev.target.value)}
                />
              </div>
              <div className="samples-row">
                <span className="samples-label">Presets:</span>
                {WIKI_PRESETS.map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    className="chip"
                    onClick={() => setWikiTitle(preset)}
                  >
                    {preset}
                  </button>
                ))}
              </div>
            </div>
          )}

          {scanError && <div className="popover-error">{scanError}</div>}

          <div className="input-footer">
            <label className="slider-wrap">
              <span>Top results:</span>
              <select
                aria-label="Scanner result limit"
                className="compact-select"
                value={limit}
                onChange={(ev) => setLimit(Number(ev.target.value))}
              >
                <option value={50}>50</option>
                <option value={100}>100</option>
                <option value={200}>200</option>
                <option value={500}>500</option>
              </select>
            </label>

            <div className="form-actions">
              {inputMode === "text" && textInput && (
                <button type="button" className="btn" onClick={() => setTextInput("")}>
                  Clear
                </button>
              )}
              <button type="submit" className="btn btn-primary" disabled={scanning}>
                {scanning ? "Scanning…" : "Scan Coverage"}
              </button>
            </div>
          </div>
        </form>
      </div>

      {result && (
        <>
          {/* Coverage Breakdown */}
          <div className="card">
            <div className="card-header">
              <h2 className="card-title">Coverage Breakdown</h2>
              <span className="status-note">Source: {result.source}</span>
            </div>
            <div className="card-body">
              <div className="scanner-kpi-grid">
                <div className="sysinfo-item">
                  <span className="preview-label">Coverage</span>
                  <span className="kpi-value">{result.coverage_pct.toFixed(1)}%</span>
                </div>
                <div className="sysinfo-item">
                  <span className="preview-label">Total Word Tokens</span>
                  <span className="kpi-value">{result.total_tokens.toLocaleString()}</span>
                </div>
                <div className="sysinfo-item">
                  <span className="preview-label">Unique G2P Fallbacks</span>
                  <span className="kpi-value">{result.unique_g2p_count.toLocaleString()}</span>
                </div>
                <div className="sysinfo-item">
                  <span className="preview-label">Other (Protected / Numeral)</span>
                  <span className="kpi-value">{otherTokensCount.toLocaleString()}</span>
                </div>
              </div>

              <div className="coverage-bar" role="img" aria-label="Token coverage breakdown bar">
                {coverageSegments.map((seg) =>
                  seg.count > 0 ? (
                    <div
                      key={seg.key}
                      className={`coverage-seg ${seg.colorClass}`}
                      style={{ width: `${Math.max(seg.pct, 0.6)}%` }}
                      title={`${seg.label}: ${seg.count} (${seg.pct}%)`}
                    />
                  ) : null,
                )}
              </div>

              <div className="coverage-legend">
                {coverageSegments.map((seg) => (
                  <div key={seg.key} className="coverage-legend-item">
                    <span className={`cov-swatch ${seg.colorClass}`} />
                    <span>
                      <strong>{seg.label}</strong>: {seg.count.toLocaleString()} ({seg.pct}%)
                    </span>
                  </div>
                ))}
              </div>
            </div>
          </div>

          {/* Fallback Table & Batch Add */}
          <div className="card">
            <div className="card-header">
              <h2 className="card-title">
                Ranked G2P Fallback Words ({result.items.length} shown of{" "}
                {result.unique_g2p_count})
              </h2>
              <div className="form-actions">
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={batchRunning || result.items.length === 0}
                  onClick={selectAllUnflagged}
                >
                  Select Unflagged
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  disabled={batchRunning || selectedWords.size === 0}
                  onClick={clearSelection}
                >
                  Clear ({selectedWords.size})
                </button>
              </div>
            </div>

            <div className="card-body">
              {!writesEnabled && (
                <div className="popover-readonly-note">
                  Read-only mode is active. Adding scanned words to Correction Notes is disabled.
                </div>
              )}

              <div className="note-batch-bar">
                <div className="scanner-batch-left">
                  <span className="note-batch-count">{selectedWords.size} selected</span>
                  <label className="checkbox-field">
                    <input
                      type="checkbox"
                      disabled={!writesEnabled || batchRunning}
                      checked={autoRunAi}
                      onChange={(ev) => setAutoRunAi(ev.target.checked)}
                    />
                    <span>Auto-run AI on added batch (1-by-1)</span>
                  </label>
                </div>

                <div className="form-actions">
                  {batchRunning ? (
                    <button
                      type="button"
                      className="btn btn-danger btn-sm"
                      onClick={() => {
                        cancelRef.current = true;
                      }}
                    >
                      Cancel Batch
                    </button>
                  ) : (
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      disabled={!writesEnabled || selectedWords.size === 0}
                      onClick={() => void handleAddSelectedToNotes()}
                    >
                      Add to Correction Notes
                    </button>
                  )}
                </div>

                {batchProgress && (
                  <div className="note-batch-progress" role="status">
                    <div className="note-batch-progress-head">
                      <span>
                        {batchProgress.phase === "ai"
                          ? batchRunning
                            ? `Running AI suggestions… ${batchProgress.done}/${batchProgress.total}`
                            : `AI batch finished: ${batchProgress.succeeded}/${batchProgress.total}`
                          : batchRunning
                            ? `Adding notes… ${batchProgress.done}/${batchProgress.total}`
                            : `Added ${batchProgress.succeeded}/${batchProgress.total} notes`}
                        {batchProgress.currentWord ? ` · ${batchProgress.currentWord}` : ""}
                        {batchProgress.failed > 0 ? ` · ${batchProgress.failed} failed` : ""}
                        {batchProgress.cancelled ? " · Cancelled" : ""}
                      </span>
                      <span>{progressPct}%</span>
                    </div>
                    <div className="note-progress-track">
                      <div className="note-progress-fill" style={{ width: `${progressPct}%` }} />
                    </div>
                    {batchProgress.lastError && (
                      <div className="popover-error">Latest error: {batchProgress.lastError}</div>
                    )}
                  </div>
                )}
              </div>
            </div>

            <div className="table-wrap">
              {result.items.length === 0 ? (
                <div className="empty-state">
                  Zero G2P fallbacks found in this text. Great lexicon coverage!
                </div>
              ) : (
                <table>
                  <thead>
                    <tr>
                      <th style={{ width: "42px" }}>Sel</th>
                      <th>Bengali Word</th>
                      <th style={{ width: "74px" }}>Freq</th>
                      <th>Current Output</th>
                      <th>IPA</th>
                      <th>Sample Context</th>
                      <th style={{ width: "100px" }}>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.items.map((item) => {
                      const checked = selectedWords.has(item.bn_word);
                      return (
                        <tr key={item.bn_word} className={item.flagged ? "row-flagged" : ""}>
                          <td>
                            <input
                              type="checkbox"
                              aria-label={`Select ${item.bn_word}`}
                              disabled={!writesEnabled || batchRunning}
                              checked={checked}
                              onChange={() => toggleWord(item.bn_word)}
                            />
                          </td>
                          <td className="cell-bn">{item.bn_word}</td>
                          <td className="cell-ipa">×{item.count}</td>
                          <td>
                            <div className="cell-pa">{item.current_clean}</div>
                            {item.current_vocalized &&
                              item.current_vocalized !== item.current_clean && (
                                <div className="scanner-voc-sub">{item.current_vocalized}</div>
                              )}
                          </td>
                          <td className="cell-ipa">{item.ipa ? `/${item.ipa}/` : "—"}</td>
                          <td className="scanner-context-cell">{item.context_sentence || "—"}</td>
                          <td>
                            {item.flagged ? (
                              <span className="badge badge-flagged" style={{ marginLeft: 0 }}>
                                flagged
                              </span>
                            ) : (
                              <span className="status-note">unflagged</span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
}
