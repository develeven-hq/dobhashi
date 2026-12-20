import { type ChangeEvent, type FormEvent, Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type {
  GoldenRunResponse,
  GoldenRunResult,
  GoldenTest,
  GoldenTestRequest,
  ToastKind,
  TranslationToken,
} from "../types";

interface GoldenTestsTabProps {
  writesEnabled: boolean;
  onToast: (message: string, kind?: ToastKind) => void;
}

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

function badgeClass(layer: string): string {
  return `badge badge-${layer.replace("+", "-")}`;
}

function parseGoldenImport(rawText: string): GoldenTestRequest[] {
  const parsed: unknown = JSON.parse(rawText);
  const rows = Array.isArray(parsed)
    ? parsed
    : parsed && typeof parsed === "object" && Array.isArray((parsed as { items?: unknown }).items)
      ? (parsed as { items: unknown[] }).items
      : null;
  if (!rows) {
    throw new Error("Expected a JSON array or an object with an 'items' array.");
  }
  const normalized: GoldenTestRequest[] = [];
  for (let i = 0; i < rows.length; i += 1) {
    const r = rows[i];
    if (!r || typeof r !== "object") {
      throw new Error(`Item ${i + 1} is not an object.`);
    }
    const rec = r as Record<string, unknown>;
    const bn_input = String(rec.bn_input ?? "").trim();
    const expected_clean = String(rec.expected_clean ?? "").trim();
    if (!bn_input || !expected_clean) {
      throw new Error(`Item ${i + 1} must include 'bn_input' and 'expected_clean'.`);
    }
    normalized.push({
      bn_input,
      expected_clean,
      expected_vocalized: String(rec.expected_vocalized ?? "").trim(),
      category: String(rec.category ?? "general").trim() || "general",
      notes: String(rec.notes ?? "").trim(),
    });
  }
  return normalized;
}

export function GoldenTestsTab({ writesEnabled, onToast }: GoldenTestsTabProps) {
  const [tests, setTests] = useState<GoldenTest[]>([]);
  const [loading, setLoading] = useState(true);
  const [categoryFilter, setCategoryFilter] = useState("all");
  const [resultFilter, setResultFilter] = useState<"all" | "failed">("all");

  const [runReport, setRunReport] = useState<GoldenRunResponse | null>(null);
  const [running, setRunning] = useState(false);

  const [showForm, setShowForm] = useState(false);
  const [bnInput, setBnInput] = useState("");
  const [expectedClean, setExpectedClean] = useState("");
  const [expectedVocalized, setExpectedVocalized] = useState("");
  const [category, setCategory] = useState("general");
  const [notes, setNotes] = useState("");
  const [saving, setSaving] = useState(false);

  const [traceRowId, setTraceRowId] = useState<number | null>(null);
  const [traceTokens, setTraceTokens] = useState<Record<number, TranslationToken[]>>({});
  const [traceLoadingId, setTraceLoadingId] = useState<number | null>(null);

  const [importOpen, setImportOpen] = useState(false);
  const [importText, setImportText] = useState("");
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState("");

  const loadTests = useCallback(async () => {
    setLoading(true);
    try {
      const res = await api.listGolden();
      setTests(res.items);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to load golden tests.";
      onToast(msg, "error");
    } finally {
      setLoading(false);
    }
  }, [onToast]);

  useEffect(() => {
    void loadTests();
  }, [loadTests]);

  const categories = useMemo(() => {
    const s = new Set<string>();
    for (const t of tests) {
      if (t.category) s.add(t.category);
    }
    return Array.from(s).sort();
  }, [tests]);

  const resultById = useMemo(() => {
    const m = new Map<number, GoldenRunResult>();
    if (runReport) {
      for (const r of runReport.results) m.set(r.id, r);
    }
    return m;
  }, [runReport]);

  const visibleTests = useMemo(() => {
    return tests.filter((t) => {
      if (categoryFilter !== "all" && t.category !== categoryFilter) return false;
      if (resultFilter === "failed" && runReport) {
        const res = resultById.get(t.id);
        return Boolean(res && !res.passed);
      }
      return true;
    });
  }, [tests, categoryFilter, resultFilter, runReport, resultById]);

  const handleSave = async (ev: FormEvent) => {
    ev.preventDefault();
    if (!writesEnabled) return;
    if (!bnInput.trim() || !expectedClean.trim()) {
      onToast("Bengali input and expected clean output are required.", "error");
      return;
    }
    setSaving(true);
    try {
      const res = await api.upsertGolden({
        bn_input: bnInput.trim(),
        expected_clean: expectedClean.trim(),
        expected_vocalized: expectedVocalized.trim(),
        category: category.trim() || "general",
        notes: notes.trim(),
      });
      setBnInput("");
      setExpectedClean("");
      setExpectedVocalized("");
      setCategory("general");
      setNotes("");
      setShowForm(false);
      setTests((prev) => {
        const next = prev.some((t) => t.id === res.test.id)
          ? prev.map((t) => (t.id === res.test.id ? res.test : t))
          : [...prev, res.test];
        return next.sort(
          (a, b) => a.category.localeCompare(b.category) || a.id - b.id,
        );
      });
      onToast("Golden test saved", "success");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to save golden test.";
      onToast(msg, "error");
    } finally {
      setSaving(false);
    }
  };

  const handleEdit = (test: GoldenTest) => {
    setBnInput(test.bn_input);
    setExpectedClean(test.expected_clean);
    setExpectedVocalized(test.expected_vocalized);
    setCategory(test.category || "general");
    setNotes(test.notes || "");
    setShowForm(true);
  };

  const handleDelete = async (test: GoldenTest) => {
    if (!writesEnabled) return;
    const ok = window.confirm(`Delete golden test "${test.bn_input}"?`);
    if (!ok) return;
    try {
      await api.deleteGolden(test.id);
      setTests((prev) => prev.filter((t) => t.id !== test.id));
      if (runReport) {
        const nextResults = runReport.results.filter((r) => r.id !== test.id);
        const passed = nextResults.filter((r) => r.passed).length;
        setRunReport({
          total: nextResults.length,
          passed,
          failed: nextResults.length - passed,
          results: nextResults,
        });
      }
      onToast("Golden test deleted", "info");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to delete golden test.";
      onToast(msg, "error");
    }
  };

  const handleRunAll = async () => {
    setRunning(true);
    try {
      const res = await api.runGolden();
      setRunReport(res);
      setResultFilter("all");
      onToast(
        `Golden suite: ${res.passed}/${res.total} passed${res.failed > 0 ? `, ${res.failed} failed` : ""}`,
        res.failed > 0 ? "error" : "success",
      );
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to run golden tests.";
      onToast(msg, "error");
    } finally {
      setRunning(false);
    }
  };

  const handleToggleTrace = async (test: GoldenTest) => {
    if (traceRowId === test.id) {
      setTraceRowId(null);
      return;
    }
    setTraceRowId(test.id);
    if (traceTokens[test.id]) return;
    setTraceLoadingId(test.id);
    try {
      const res = await api.translate(test.bn_input);
      setTraceTokens((prev) => ({ ...prev, [test.id]: res.tokens }));
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to fetch token trace.";
      onToast(msg, "error");
    } finally {
      setTraceLoadingId((prev) => (prev === test.id ? null : prev));
    }
  };

  const handleExport = async () => {
    try {
      const payload = await api.exportGolden();
      downloadJsonFile("dobhashi-golden-tests.json", payload);
      onToast(`Exported ${payload.total} golden tests`, "info");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to export golden tests.";
      onToast(msg, "error");
    }
  };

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
    let items: GoldenTestRequest[];
    try {
      items = parseGoldenImport(importText);
    } catch (err: unknown) {
      setImportError(err instanceof Error ? err.message : "Invalid JSON.");
      return;
    }
    setImporting(true);
    try {
      const res = await api.importGolden(items);
      setImportOpen(false);
      setImportText("");
      await loadTests();
      onToast(`Imported ${res.imported} golden tests (total ${res.total})`, "success");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to import golden tests.";
      setImportError(msg);
      onToast(msg, "error");
    } finally {
      setImporting(false);
    }
  };

  return (
    <div className="workbench-stack">
      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Golden Tests Regression Suite</h2>
          <div className="form-actions">
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setShowForm((v) => !v)}
              disabled={!writesEnabled}
            >
              {showForm ? "Close Form" : "+ Add Test"}
            </button>
            <button type="button" className="btn btn-sm" onClick={() => void handleExport()}>
              Export JSON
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
              disabled={running || tests.length === 0}
              onClick={() => void handleRunAll()}
            >
              {running ? "Running…" : "Run All Tests"}
            </button>
          </div>
        </div>

        <div className="card-body">
          {!writesEnabled && (
            <div className="popover-readonly-note">
              Read-only mode is active. You can run and export golden tests, but adding, importing,
              or deleting is disabled.
            </div>
          )}

          <div className="toolbar-row">
            <div className="field toolbar-select">
              <label htmlFor="golden-category-filter">Category</label>
              <select
                id="golden-category-filter"
                value={categoryFilter}
                onChange={(ev) => setCategoryFilter(ev.target.value)}
              >
                <option value="all">All categories ({tests.length})</option>
                {categories.map((cat) => (
                  <option key={cat} value={cat}>
                    {cat}
                  </option>
                ))}
              </select>
            </div>

            {runReport && (
              <div className="golden-summary-bar" role="status">
                <span className="badge badge-protected">Total: {runReport.total}</span>
                <span className="badge badge-lexicon">Passed: {runReport.passed}</span>
                <span
                  className={`badge ${runReport.failed > 0 ? "badge-g2p_fallback" : "badge-lexicon"}`}
                >
                  Failed: {runReport.failed}
                </span>
                <div className="segmented" role="group" aria-label="Filter test results">
                  <button
                    type="button"
                    className={resultFilter === "all" ? "active" : ""}
                    onClick={() => setResultFilter("all")}
                  >
                    All
                  </button>
                  <button
                    type="button"
                    className={resultFilter === "failed" ? "active" : ""}
                    onClick={() => setResultFilter("failed")}
                  >
                    Failures Only
                  </button>
                </div>
              </div>
            )}
          </div>

          {showForm && writesEnabled && (
            <form className="inline-panel-form" onSubmit={(ev) => void handleSave(ev)}>
              <div className="popover-section-label">Add / Update Golden Test</div>
              <div className="form-grid-3">
                <div className="field">
                  <label htmlFor="golden-bn-input">Bengali Input *</label>
                  <input
                    id="golden-bn-input"
                    type="text"
                    className="input-bn"
                    value={bnInput}
                    onChange={(ev) => setBnInput(ev.target.value)}
                    required
                  />
                </div>
                <div className="field">
                  <label htmlFor="golden-exp-clean">Expected Clean *</label>
                  <input
                    id="golden-exp-clean"
                    type="text"
                    className="input-pa"
                    value={expectedClean}
                    onChange={(ev) => setExpectedClean(ev.target.value)}
                    required
                  />
                </div>
                <div className="field">
                  <label htmlFor="golden-exp-voc">Expected Vocalized (optional)</label>
                  <input
                    id="golden-exp-voc"
                    type="text"
                    className="input-pa"
                    value={expectedVocalized}
                    onChange={(ev) => setExpectedVocalized(ev.target.value)}
                  />
                </div>
              </div>
              <div className="form-grid-2">
                <div className="field">
                  <label htmlFor="golden-category">Category</label>
                  <input
                    id="golden-category"
                    type="text"
                    value={category}
                    onChange={(ev) => setCategory(ev.target.value)}
                    placeholder="general, loanword, notes…"
                  />
                </div>
                <div className="field">
                  <label htmlFor="golden-notes">Notes</label>
                  <input
                    id="golden-notes"
                    type="text"
                    value={notes}
                    onChange={(ev) => setNotes(ev.target.value)}
                    placeholder="Why this case is locked"
                  />
                </div>
              </div>
              <div className="form-actions">
                <button type="submit" className="btn btn-primary btn-sm" disabled={saving}>
                  {saving ? "Saving…" : "Save Golden Test"}
                </button>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => setShowForm(false)}
                >
                  Cancel
                </button>
              </div>
            </form>
          )}
        </div>

        <div className="table-wrap">
          {loading ? (
            <div className="empty-state">Loading golden tests…</div>
          ) : visibleTests.length === 0 ? (
            <div className="empty-state">
              {tests.length === 0
                ? "No golden tests yet. Lock test cases from the Translator, Notes, or add one above."
                : "No golden tests match the active filter."}
            </div>
          ) : (
            <table>
              <thead>
                <tr>
                  <th style={{ width: "86px" }}>Status</th>
                  <th>Bengali Input</th>
                  <th>Category / Notes</th>
                  <th>Clean (Expected vs Actual)</th>
                  <th>Vocalized (Expected vs Actual)</th>
                  <th style={{ width: "175px" }}>Actions</th>
                </tr>
              </thead>
              <tbody>
                {visibleTests.map((test) => {
                  const res = resultById.get(test.id);
                  const isExpanded = traceRowId === test.id;
                  const tokens = traceTokens[test.id];
                  return (
                    <Fragment key={test.id}>
                      <tr className={res && !res.passed ? "row-diff-fail" : ""}>
                        <td>
                          {!res ? (
                            <span className="badge badge-protected">—</span>
                          ) : res.passed ? (
                            <span className="badge badge-lexicon">PASS</span>
                          ) : (
                            <span className="badge badge-g2p_fallback">FAIL</span>
                          )}
                        </td>
                        <td className="cell-bn">{test.bn_input}</td>
                        <td>
                          <span className="origin-tag">{test.category || "general"}</span>
                          {test.notes && <div className="status-note">{test.notes}</div>}
                        </td>
                        <td>
                          <div className="golden-diff-cell">
                            <div className="golden-diff-line">
                              <span className="preview-label">exp</span>
                              <span className="cell-pa">{test.expected_clean}</span>
                            </div>
                            {res && (
                              <div
                                className={`golden-diff-line${res.clean_ok ? "" : " mismatch"}`}
                              >
                                <span className="preview-label">act</span>
                                <span className="cell-pa">{res.actual_clean}</span>
                              </div>
                            )}
                          </div>
                        </td>
                        <td>
                          <div className="golden-diff-cell">
                            {test.expected_vocalized ? (
                              <div className="golden-diff-line">
                                <span className="preview-label">exp</span>
                                <span className="cell-pa">{test.expected_vocalized}</span>
                              </div>
                            ) : (
                              <span className="status-note">(not asserted)</span>
                            )}
                            {res && test.expected_vocalized && (
                              <div
                                className={`golden-diff-line${res.vocalized_ok ? "" : " mismatch"}`}
                              >
                                <span className="preview-label">act</span>
                                <span className="cell-pa">{res.actual_vocalized}</span>
                              </div>
                            )}
                          </div>
                        </td>
                        <td>
                          <div className="row-actions-wrap">
                            <button
                              type="button"
                              className="btn btn-sm"
                              onClick={() => void handleToggleTrace(test)}
                            >
                              {isExpanded ? "Hide Trace" : "Trace"}
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={!writesEnabled}
                              onClick={() => handleEdit(test)}
                            >
                              Edit
                            </button>
                            <button
                              type="button"
                              className="btn btn-danger btn-sm"
                              disabled={!writesEnabled}
                              onClick={() => void handleDelete(test)}
                            >
                              Delete
                            </button>
                          </div>
                        </td>
                      </tr>

                      {isExpanded && (
                        <tr className="trace-expand-row">
                          <td colSpan={6}>
                            {traceLoadingId === test.id ? (
                              <div className="status-note">Loading token trace…</div>
                            ) : !tokens || tokens.length === 0 ? (
                              <div className="status-note">No token trace available.</div>
                            ) : (
                              <div className="trace-chip-grid">
                                {tokens.map((tok, idx) => (
                                  <div key={`${tok.original}-${idx}`} className="trace-chip">
                                    <span className="cell-bn">{tok.original}</span>
                                    <span className="cell-pa">{tok.clean}</span>
                                    <span className={badgeClass(tok.source_layer)}>
                                      {tok.source_layer}
                                    </span>
                                    {tok.ipa && <span className="cell-ipa">/{tok.ipa}/</span>}
                                  </div>
                                ))}
                              </div>
                            )}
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

      {/* Import JSON Modal */}
      {importOpen && (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="Import Golden Tests JSON"
          onClick={(ev) => {
            if (ev.target === ev.currentTarget) setImportOpen(false);
          }}
        >
          <div className="modal-panel modal-panel-sm">
            <div className="modal-header">
              <h3 className="modal-title">Import Golden Tests JSON</h3>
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
                <label htmlFor="golden-import-file">Load JSON File</label>
                <input
                  id="golden-import-file"
                  type="file"
                  accept="application/json,.json"
                  onChange={(ev) => void handleImportFile(ev)}
                />
              </div>
              <div className="field">
                <label htmlFor="golden-import-text">Or Paste JSON Array / Export Payload</label>
                <textarea
                  id="golden-import-text"
                  className="input-mono"
                  rows={10}
                  placeholder='[{"bn_input":"জরুরী","expected_clean":"ضروری","expected_vocalized":"ضَرُورِی","category":"loanword"}]'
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
                  {importing ? "Importing…" : "Import Tests"}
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
