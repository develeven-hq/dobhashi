import { type FormEvent, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api } from "../api";
import { ERROR_TYPES, type ErrorType, type ToastKind } from "../types";

export interface FlagTarget {
  bnWord: string;
  paClean: string;
  paVocalized: string;
  sourceLayer: string;
  origin: string;
  ipa: string;
  contextSentence: string;
  anchorRect: {
    left: number;
    top: number;
    right: number;
    bottom: number;
    width: number;
    height: number;
  };
}

interface FlagPopoverProps {
  target: FlagTarget;
  fullInputText: string;
  fullOutputClean: string;
  fullOutputVocalized: string;
  aiTriggerMode: string;
  writesEnabled: boolean;
  onClose: () => void;
  onFlagged: (bnWord: string) => void;
  onOverrideSaved: (bnWord: string) => void;
  onToast: (message: string, kind?: ToastKind) => void;
}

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

export function FlagPopover({
  target,
  fullInputText,
  fullOutputClean,
  fullOutputVocalized,
  aiTriggerMode,
  writesEnabled,
  onClose,
  onFlagged,
  onOverrideSaved,
  onToast,
}: FlagPopoverProps) {
  const defaultErrorType: ErrorType = target.bnWord.includes(" ")
    ? "phrase"
    : "wrong_etymology";

  const [errorType, setErrorType] = useState<ErrorType>(defaultErrorType);
  const [note, setNote] = useState("");
  const [showOverride, setShowOverride] = useState(false);
  const [paClean, setPaClean] = useState(target.paClean);
  const [paVocalized, setPaVocalized] = useState(target.paVocalized);
  const [origin, setOrigin] = useState(
    ORIGIN_OPTIONS.includes(target.origin) ? target.origin : "custom",
  );
  const [category, setCategory] = useState(
    target.bnWord.includes(" ") ? "phrase" : "custom",
  );
  const [allowSuffixSplit, setAllowSuffixSplit] = useState(!target.bnWord.includes(" "));
  const [goldenScope, setGoldenScope] = useState<"word" | "sentence">("word");
  const [busyAction, setBusyAction] = useState<"" | "flag" | "override" | "golden">("");
  const [error, setError] = useState("");
  const [position, setPosition] = useState<{ left: number; top: number }>({
    left: 24,
    top: 24,
  });

  const popoverRef = useRef<HTMLDivElement>(null);

  const canLockSentence =
    fullInputText.trim().length > 0 && fullInputText.trim() !== target.bnWord.trim();

  // Reset form state when target changes
  useEffect(() => {
    setErrorType(target.bnWord.includes(" ") ? "phrase" : "wrong_etymology");
    setNote("");
    setShowOverride(false);
    setPaClean(target.paClean);
    setPaVocalized(target.paVocalized);
    setOrigin(ORIGIN_OPTIONS.includes(target.origin) ? target.origin : "custom");
    setCategory(target.bnWord.includes(" ") ? "phrase" : "custom");
    setAllowSuffixSplit(!target.bnWord.includes(" "));
    setGoldenScope("word");
    setBusyAction("");
    setError("");
  }, [target]);

  // Clamp position inside viewport
  useLayoutEffect(() => {
    const el = popoverRef.current;
    if (!el) return;
    const margin = 12;
    const vw = window.innerWidth || 1024;
    const vh = window.innerHeight || 768;
    const width = el.offsetWidth || 390;
    const height = el.offsetHeight || 360;

    let left = target.anchorRect.left + target.anchorRect.width / 2 - width / 2;
    if (left + width > vw - margin) left = vw - width - margin;
    if (left < margin) left = margin;

    let top = target.anchorRect.bottom + 8;
    if (top + height > vh - margin) {
      const above = target.anchorRect.top - height - 8;
      top = above >= margin ? above : Math.max(margin, vh - height - margin);
    }

    setPosition({ left: Math.round(left), top: Math.round(top) });
  }, [target, showOverride, error]);

  // Escape & outside click dismissal
  useEffect(() => {
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") onClose();
    };
    const onMouseDown = (ev: MouseEvent) => {
      const el = popoverRef.current;
      if (!el) return;
      const node = ev.target as Node | null;
      if (node && !el.contains(node)) {
        // Ignore clicks on another preview word or selection chip (handled by parent)
        if (
          node instanceof Element &&
          (node.closest(".db-w") || node.closest(".selection-chip"))
        ) {
          return;
        }
        onClose();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onMouseDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onMouseDown);
    };
  }, [onClose]);

  const handleFlagToNotes = async (ev: FormEvent) => {
    ev.preventDefault();
    if (!writesEnabled) {
      setError("Server is in read-only mode.");
      return;
    }
    setError("");
    setBusyAction("flag");
    try {
      const res = await api.createNote({
        bn_word: target.bnWord,
        context_sentence: target.contextSentence,
        source_page: "translator",
        error_type: errorType,
        note: note.trim(),
      });
      onFlagged(target.bnWord);
      onClose();

      const savedId = res.note?.id;
      if (aiTriggerMode === "auto" && savedId) {
        onToast(`Flagged "${target.bnWord}" — requesting AI suggestion…`, "success");
        // Client-chained non-blocking AI suggestion
        api
          .suggestNote(savedId)
          .then(() => {
            onToast(`AI suggestion ready for "${target.bnWord}"`, "info");
            onFlagged(target.bnWord);
          })
          .catch((suggestErr: unknown) => {
            const msg =
              suggestErr instanceof Error ? suggestErr.message : "AI suggestion failed.";
            onToast(`Saved note for "${target.bnWord}", but AI failed: ${msg}`, "error");
          });
      } else {
        onToast(`Flagged "${target.bnWord}" to Notes`, "success");
      }
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to save note.");
      setBusyAction("");
    }
  };

  const handleQuickOverride = async () => {
    if (!writesEnabled) {
      setError("Server is in read-only mode.");
      return;
    }
    const cleanVal = paClean.trim();
    if (!cleanVal) {
      setError("Clean Perso-Arabic spelling is required.");
      return;
    }
    setError("");
    setBusyAction("override");
    try {
      await api.upsertException({
        bn_word: target.bnWord,
        pa_clean: cleanVal,
        pa_vocalized: paVocalized.trim() || cleanVal,
        ipa: target.ipa || "",
        origin,
        category,
        allow_suffix_split: allowSuffixSplit,
      });
      onOverrideSaved(target.bnWord);
      onToast(`Saved override for "${target.bnWord}" → ${cleanVal}`, "success");
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to save override.");
      setBusyAction("");
    }
  };

  const handleLockGolden = async () => {
    if (!writesEnabled) {
      setError("Server is in read-only mode.");
      return;
    }
    const isSentence = goldenScope === "sentence" && canLockSentence;
    const bnInput = isSentence ? fullInputText.trim() : target.bnWord;
    const expectedClean = isSentence ? fullOutputClean : target.paClean;
    const expectedVoc = isSentence ? fullOutputVocalized : target.paVocalized;

    setError("");
    setBusyAction("golden");
    try {
      await api.upsertGolden({
        bn_input: bnInput,
        expected_clean: expectedClean,
        expected_vocalized: expectedVoc,
        category: isSentence ? "sentence" : target.bnWord.includes(" ") ? "phrase" : "word",
        notes: note.trim() || `Locked from Translator (${errorType})`,
      });
      onToast(
        isSentence
          ? "Locked current sentence as Golden Test"
          : `Locked "${target.bnWord}" as Golden Test`,
        "success",
      );
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Failed to save golden test.");
      setBusyAction("");
    }
  };

  const layerBadgeCls = `badge badge-${target.sourceLayer.replace("+", "-")}`;

  return (
    <div
      ref={popoverRef}
      className="flag-popover"
      role="dialog"
      aria-label="Flag or override transliteration"
      style={{ left: `${position.left}px`, top: `${position.top}px` }}
    >
      <div className="popover-header">
        <h3 className="popover-title">Flag / Quick Action</h3>
        <button
          type="button"
          className="popover-close"
          aria-label="Close popover"
          onClick={onClose}
        >
          ×
        </button>
      </div>

      <div className="popover-body">
        <div className="popover-preview">
          <div>
            <div className="preview-label">Bengali</div>
            <div className="preview-bn">{target.bnWord}</div>
          </div>
          <div>
            <div className="preview-label">Current Output</div>
            <div className="preview-pa">{target.paClean}</div>
          </div>
        </div>

        <div className="popover-meta">
          <span className={layerBadgeCls}>{target.sourceLayer}</span>
          {target.origin && target.origin !== "unknown" && (
            <span className="origin-tag">{target.origin}</span>
          )}
          {target.ipa && <span>/{target.ipa}/</span>}
          <span>translator</span>
        </div>

        {!writesEnabled && (
          <div className="popover-readonly-note">
            Read-only mode is active; saving notes, overrides, and golden tests is disabled.
          </div>
        )}

        <form onSubmit={handleFlagToNotes} className="popover-divider">
          <div className="field">
            <label htmlFor="db-pop-error-type">Error Type</label>
            <select
              id="db-pop-error-type"
              value={errorType}
              onChange={(ev) => setErrorType(ev.target.value as ErrorType)}
            >
              {ERROR_TYPES.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>

          <div className="field">
            <label htmlFor="db-pop-note">Note (optional)</label>
            <textarea
              id="db-pop-note"
              value={note}
              onChange={(ev) => setNote(ev.target.value)}
              placeholder="Expected spelling, root, vowel, or context hint…"
            />
          </div>

          {error && <div className="popover-error">{error}</div>}

          <div className="form-actions">
            <button
              type="submit"
              className="btn btn-amber btn-sm"
              disabled={!writesEnabled || busyAction !== ""}
            >
              {busyAction === "flag" ? "Flagging…" : "Flag to Notes"}
            </button>
            <button
              type="button"
              className={`btn btn-sm ${showOverride ? "btn-toggle active" : ""}`}
              onClick={() => setShowOverride((prev) => !prev)}
            >
              Quick Override Now
            </button>
          </div>
        </form>

        {showOverride && (
          <div className="popover-divider">
            <div className="popover-section-label">Immediate Lexicon Override</div>
            <div className="popover-grid-2">
              <div className="field">
                <label htmlFor="db-ov-clean">Clean PA</label>
                <input
                  id="db-ov-clean"
                  type="text"
                  className="input-pa"
                  value={paClean}
                  onChange={(ev) => setPaClean(ev.target.value)}
                />
              </div>
              <div className="field">
                <label htmlFor="db-ov-voc">Vocalized PA</label>
                <input
                  id="db-ov-voc"
                  type="text"
                  className="input-pa"
                  value={paVocalized}
                  onChange={(ev) => setPaVocalized(ev.target.value)}
                />
              </div>
            </div>
            <div className="popover-grid-2">
              <div className="field">
                <label htmlFor="db-ov-origin">Origin</label>
                <select
                  id="db-ov-origin"
                  value={origin}
                  onChange={(ev) => setOrigin(ev.target.value)}
                >
                  {ORIGIN_OPTIONS.map((o) => (
                    <option key={o} value={o}>
                      {o}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label htmlFor="db-ov-cat">Category</label>
                <select
                  id="db-ov-cat"
                  value={category}
                  onChange={(ev) => setCategory(ev.target.value)}
                >
                  {CATEGORY_OPTIONS.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            <label className="checkbox-field">
              <input
                type="checkbox"
                checked={allowSuffixSplit}
                onChange={(ev) => setAllowSuffixSplit(ev.target.checked)}
              />
              Allow suffix splitting on this stem
            </label>
            <div className="form-actions">
              <button
                type="button"
                className="btn btn-primary btn-sm"
                disabled={!writesEnabled || busyAction !== ""}
                onClick={handleQuickOverride}
              >
                {busyAction === "override" ? "Saving…" : "Save Override & Re-translate"}
              </button>
            </div>
          </div>
        )}

        <div className="popover-divider">
          <div className="popover-section-label">Lock as Golden Test</div>
          {canLockSentence && (
            <div className="radio-row">
              <label>
                <input
                  type="radio"
                  name="golden-scope"
                  checked={goldenScope === "word"}
                  onChange={() => setGoldenScope("word")}
                />
                This word/phrase
              </label>
              <label>
                <input
                  type="radio"
                  name="golden-scope"
                  checked={goldenScope === "sentence"}
                  onChange={() => setGoldenScope("sentence")}
                />
                Current sentence
              </label>
            </div>
          )}
          <div className="form-actions">
            <button
              type="button"
              className="btn btn-sm"
              disabled={!writesEnabled || busyAction !== ""}
              onClick={handleLockGolden}
            >
              {busyAction === "golden" ? "Locking…" : "Lock as Golden Test"}
            </button>
            <button type="button" className="btn btn-sm" onClick={onClose}>
              Cancel
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
