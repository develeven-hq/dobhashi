import {
  type MouseEvent as ReactMouseEvent,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { api } from "../api";
import { FlagPopover, type FlagTarget } from "../components/FlagPopover";
import {
  WORD_LAYERS,
  type OutputFont,
  type OutputMode,
  type ToastKind,
  type TranslateResponse,
  type TranslationToken,
} from "../types";

const SAMPLES: Record<string, { label: string; text: string }> = {
  loanwords: {
    label: "Loanwords",
    text: "আসসালামু আলাইকুম! জরুরী ও জরুরি খবর, কলম, গরীব, ফকীর, জুলুম, সবর, ইজ্জত ও আদালত।",
  },
  inflections: {
    label: "Inflections",
    text: "জরুরীভাবে বেআইনি খবরদারি ও কিতাবগুলোতে শহরের মানুষদেরকে দেখাতে হবে।",
  },
  conjuncts: {
    label: "Conjuncts",
    text: "কমল ও সকল নয়ন, মধু, অতি সুন্দর আকাশ, সত্য, বিজ্ঞান, স্বাধীন, রক্ষা, জ্ঞান, পদ্ম ও বিস্তার।",
  },
  mixed: {
    label: "Mixed + URL",
    text: "১৯৭১ থেকে ২০২৬ সাল পর্যন্ত ১২,৩৪৫ জন মানুষ Python 3.12 এবং https://bn.wikipedia.org/wiki/ঢাকা দেখুন [১২] [1]।",
  },
};

const DEFAULT_TEXT =
  "আসসালামু আলাইকুম! জরুরী খবরদার, ১৯৭১ সালে বেআইনি জুলুম থেকে গরীব ও ফকীরদের ইজ্জত রক্ষা করা ফরজ ছিল [১২]।";

const ORIGIN_SHORT: Record<string, string> = {
  arabic: "ar",
  persian: "fa",
  turkic: "tr",
  bengali: "bn",
  proper_noun: "prop",
  english: "en",
  custom: "custom",
};

interface PendingPhraseSelection {
  bnWord: string;
  paClean: string;
  paVocalized: string;
  ipa: string;
  contextSentence: string;
  rect: FlagTarget["anchorRect"];
}

interface TranslatorTabProps {
  aiTriggerMode: string;
  writesEnabled: boolean;
  onNotesChanged: () => void;
  onToast: (message: string, kind?: ToastKind) => void;
}

function extractContextSentence(fullText: string, needle: string, maxLen = 240): string {
  const cleanNeedle = needle.trim();
  if (!fullText.trim()) return cleanNeedle;
  const parts = fullText.split(/[।\n!?]+/);
  for (const part of parts) {
    const normalized = part.replace(/\s+/g, " ").trim();
    if (cleanNeedle && normalized.includes(cleanNeedle)) {
      if (normalized.length <= maxLen) return normalized;
      const idx = normalized.indexOf(cleanNeedle);
      const start = Math.max(0, idx - 90);
      const end = Math.min(normalized.length, idx + cleanNeedle.length + 90);
      return normalized.slice(start, end).trim();
    }
  }
  const fallback = fullText.replace(/\s+/g, " ").trim();
  return fallback.length <= maxLen ? fallback : fallback.slice(0, maxLen).trim();
}

function rectToPlain(r: DOMRect): FlagTarget["anchorRect"] {
  return {
    left: r.left,
    top: r.top,
    right: r.right,
    bottom: r.bottom,
    width: r.width,
    height: r.height,
  };
}

function badgeClass(layer: string): string {
  return `badge badge-${layer.replace("+", "-")}`;
}

export function TranslatorTab({
  aiTriggerMode,
  writesEnabled,
  onNotesChanged,
  onToast,
}: TranslatorTabProps) {
  const [inputText, setInputText] = useState(DEFAULT_TEXT);
  const [outMode, setOutMode] = useState<OutputMode>("clean");
  const [outFont, setOutFont] = useState<OutputFont>("naskh");
  const [fontSize, setFontSize] = useState(30);
  const [showGloss, setShowGloss] = useState(false);

  const [result, setResult] = useState<TranslateResponse>({
    clean: "",
    vocalized: "",
    tokens: [],
    segments: [],
    flagged_words: [],
  });
  const [localFlagged, setLocalFlagged] = useState<string[]>([]);
  const [status, setStatus] = useState("Ready");
  const [statusError, setStatusError] = useState(false);
  const [translating, setTranslating] = useState(false);

  const [flagTarget, setFlagTarget] = useState<FlagTarget | null>(null);
  const [phraseChip, setPhraseChip] = useState<PendingPhraseSelection | null>(null);

  const previewRef = useRef<HTMLDivElement>(null);
  const reqSeqRef = useRef(0);

  const flaggedSet = useMemo(() => {
    const s = new Set<string>();
    for (const w of result.flagged_words) s.add(w.trim());
    for (const w of localFlagged) s.add(w.trim());
    return s;
  }, [result.flagged_words, localFlagged]);

  const runTranslate = useCallback(async (text: string) => {
    const seq = ++reqSeqRef.current;
    if (!text.trim()) {
      setResult({ clean: "", vocalized: "", tokens: [], segments: [], flagged_words: [] });
      setStatus("Ready");
      setStatusError(false);
      setTranslating(false);
      return;
    }

    setTranslating(true);
    setStatus("Translating…");
    setStatusError(false);
    try {
      const data = await api.translate(text);
      if (seq !== reqSeqRef.current) return;
      setResult(data);
      setLocalFlagged([]);
      setStatus(
        `${data.tokens.length} token${data.tokens.length === 1 ? "" : "s"} translated`,
      );
      setStatusError(false);
    } catch (err: unknown) {
      if (seq !== reqSeqRef.current) return;
      const msg = err instanceof Error ? err.message : "Translation failed.";
      setStatus(msg);
      setStatusError(true);
    } finally {
      if (seq === reqSeqRef.current) {
        setTranslating(false);
      }
    }
  }, []);

  // Debounced live translation
  useEffect(() => {
    const timer = window.setTimeout(() => {
      void runTranslate(inputText);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [inputText, runTranslate]);

  // Clear phrase selection chip when clicking outside
  useEffect(() => {
    if (!phraseChip) return;
    const onMouseDown = (ev: MouseEvent) => {
      const node = ev.target as Node | null;
      if (node instanceof Element && node.closest(".selection-chip")) return;
      setPhraseChip(null);
    };
    document.addEventListener("mousedown", onMouseDown);
    return () => document.removeEventListener("mousedown", onMouseDown);
  }, [phraseChip]);

  const openWordPopover = (seg: TranslationToken, el: HTMLElement) => {
    setPhraseChip(null);
    const rect = rectToPlain(el.getBoundingClientRect());
    setFlagTarget({
      bnWord: seg.original,
      paClean: seg.clean,
      paVocalized: seg.vocalized,
      sourceLayer: seg.source_layer,
      origin: seg.origin,
      ipa: seg.ipa,
      contextSentence: extractContextSentence(inputText, seg.original),
      anchorRect: rect,
    });
  };

  const handlePreviewMouseUp = () => {
    const preview = previewRef.current;
    if (!preview) return;
    const sel = window.getSelection();
    if (!sel || sel.isCollapsed || sel.rangeCount === 0) {
      setPhraseChip(null);
      return;
    }

    const range = sel.getRangeAt(0);
    if (!preview.contains(range.commonAncestorContainer)) {
      return;
    }

    const wordEls = Array.from(preview.querySelectorAll<HTMLElement>(".db-w[data-seg-idx]")).filter(
      (el) => range.intersectsNode(el),
    );
    if (wordEls.length < 2) {
      setPhraseChip(null);
      return;
    }

    const firstIdx = Number(wordEls[0].dataset.segIdx);
    const lastIdx = Number(wordEls[wordEls.length - 1].dataset.segIdx);
    if (!Number.isFinite(firstIdx) || !Number.isFinite(lastIdx) || lastIdx <= firstIdx) {
      return;
    }

    const slice = result.segments.slice(firstIdx, lastIdx + 1);
    const bnWord = slice
      .map((s) => s.original)
      .join("")
      .replace(/\s+/g, " ")
      .trim();
    const paClean = slice
      .map((s) => s.clean)
      .join("")
      .replace(/\s+/g, " ")
      .trim();
    const paVocalized = slice
      .map((s) => s.vocalized)
      .join("")
      .replace(/\s+/g, " ")
      .trim();
    const ipa = slice
      .map((s) => s.ipa.trim())
      .filter(Boolean)
      .join(" ");

    if (!bnWord || !bnWord.includes(" ")) return;

    const r = rectToPlain(range.getBoundingClientRect());
    setFlagTarget(null);
    setPhraseChip({
      bnWord,
      paClean,
      paVocalized,
      ipa,
      contextSentence: extractContextSentence(inputText, bnWord),
      rect: r,
    });
  };

  const handleOpenPhraseFromChip = () => {
    if (!phraseChip) return;
    setFlagTarget({
      bnWord: phraseChip.bnWord,
      paClean: phraseChip.paClean,
      paVocalized: phraseChip.paVocalized,
      sourceLayer: "phrase",
      origin: "custom",
      ipa: phraseChip.ipa,
      contextSentence: phraseChip.contextSentence,
      anchorRect: phraseChip.rect,
    });
    setPhraseChip(null);
    window.getSelection()?.removeAllRanges();
  };

  const handleCopyOutput = async () => {
    const text = outMode === "clean" ? result.clean : result.vocalized;
    if (!text.trim()) return;
    try {
      await navigator.clipboard.writeText(text);
      onToast("Copied Perso-Arabic output", "info");
    } catch {
      onToast("Could not access clipboard", "error");
    }
  };

  const handleFlagged = (bnWord: string) => {
    setLocalFlagged((prev) => (prev.includes(bnWord) ? prev : [...prev, bnWord]));
    onNotesChanged();
  };

  const handleOverrideSaved = (_bnWord: string) => {
    void runTranslate(inputText);
  };

  const hasOutput = (outMode === "clean" ? result.clean : result.vocalized).trim().length > 0;
  const g2pCount = useMemo(
    () => result.tokens.filter((t) => t.source_layer === "g2p_fallback").length,
    [result.tokens],
  );
  const flaggedInResultCount = useMemo(
    () => result.tokens.filter((t) => flaggedSet.has(t.original.trim())).length,
    [result.tokens, flaggedSet],
  );

  return (
    <div>
      <div className="split-grid">
        {/* Input Card */}
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">Bengali Input (LTR)</h2>
            <div className="samples-row">
              <span className="samples-label">Samples:</span>
              {Object.entries(SAMPLES).map(([key, sample]) => (
                <button
                  key={key}
                  type="button"
                  className="chip"
                  onClick={() => {
                    setInputText(sample.text);
                    setFlagTarget(null);
                    setPhraseChip(null);
                  }}
                >
                  {sample.label}
                </button>
              ))}
            </div>
          </div>
          <div className="card-body">
            <textarea
              id="bn-input"
              className="bn-input"
              dir="ltr"
              lang="bn"
              placeholder="Type or paste Bengali text here…"
              aria-label="Bengali source text"
              value={inputText}
              onChange={(ev) => setInputText(ev.target.value)}
            />
            <div className="input-footer">
              <span className={`status-note${statusError ? " error" : ""}`}>
                {status}
              </span>
              <div className="form-actions">
                <button
                  type="button"
                  className="btn"
                  onClick={() => {
                    setInputText("");
                    setFlagTarget(null);
                    setPhraseChip(null);
                  }}
                >
                  Clear
                </button>
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={translating}
                  onClick={() => void runTranslate(inputText)}
                >
                  {translating ? "Translating…" : "Translate"}
                </button>
              </div>
            </div>
          </div>
        </div>

        {/* Output Card */}
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">Perso-Arabic Output (RTL)</h2>
            <div className="output-controls">
              <div className="segmented" role="group" aria-label="Output mode">
                <button
                  type="button"
                  className={outMode === "clean" ? "active" : ""}
                  onClick={() => setOutMode("clean")}
                >
                  Clean
                </button>
                <button
                  type="button"
                  className={outMode === "vocalized" ? "active" : ""}
                  onClick={() => setOutMode("vocalized")}
                >
                  Vocalized
                </button>
              </div>

              <div className="segmented" role="group" aria-label="Arabic font">
                <button
                  type="button"
                  className={outFont === "naskh" ? "active" : ""}
                  onClick={() => setOutFont("naskh")}
                >
                  Naskh
                </button>
                <button
                  type="button"
                  className={outFont === "nastaliq" ? "active" : ""}
                  onClick={() => setOutFont("nastaliq")}
                >
                  Nastaliq
                </button>
              </div>

              <label className="slider-wrap" title="Output font size">
                <span>{fontSize}px</span>
                <input
                  type="range"
                  min={20}
                  max={48}
                  step={1}
                  value={fontSize}
                  onChange={(ev) => setFontSize(Number(ev.target.value))}
                />
              </label>

              <button
                type="button"
                className={`btn btn-sm btn-toggle${showGloss ? " active" : ""}`}
                aria-pressed={showGloss}
                onClick={() => setShowGloss((prev) => !prev)}
              >
                Show Bengali Gloss
              </button>

              <button
                type="button"
                className="btn btn-sm"
                disabled={!hasOutput}
                onClick={() => void handleCopyOutput()}
              >
                Copy
              </button>
            </div>
          </div>

          <div className="card-body">
            <div
              ref={previewRef}
              id="rtl-preview"
              className={[
                "rtl-preview",
                outFont === "nastaliq" ? "font-nastaliq" : "",
                showGloss ? "show-gloss" : "",
                !hasOutput ? "empty" : "",
              ]
                .filter(Boolean)
                .join(" ")}
              style={{ fontSize: hasOutput ? `${fontSize}px` : undefined }}
              onMouseUp={handlePreviewMouseUp}
            >
              {!hasOutput
                ? "Transliterated Perso-Arabic text will appear here."
                : result.segments.map((seg, idx) => {
                    const text = outMode === "clean" ? seg.clean : seg.vocalized;
                    if (!WORD_LAYERS.has(seg.source_layer)) {
                      return <span key={idx}>{text}</span>;
                    }
                    const isFlagged = flaggedSet.has(seg.original.trim());
                    const isG2p = seg.source_layer === "g2p_fallback";
                    const cls = [
                      "db-w",
                      isFlagged ? "is-flagged" : "",
                      isG2p ? "is-g2p" : "",
                    ]
                      .filter(Boolean)
                      .join(" ");

                    return (
                      <span
                        key={idx}
                        className={cls}
                        data-b={seg.original}
                        data-layer={seg.source_layer}
                        data-seg-idx={idx}
                        title={`${seg.original} • ${seg.source_layer}${seg.ipa ? ` • /${seg.ipa}/` : ""}${isFlagged ? " • flagged" : ""} — click to flag or override`}
                        onClick={(ev: ReactMouseEvent<HTMLSpanElement>) => {
                          const sel = window.getSelection();
                          if (sel && !sel.isCollapsed) return;
                          openWordPopover(seg, ev.currentTarget);
                        }}
                      >
                        {text}
                      </span>
                    );
                  })}
            </div>

            <div className="preview-hint">
              <span>
                Click any word to flag, override, or lock as golden. Drag across words to flag a
                multi-word phrase.
              </span>
              <span className="preview-legend">
                <span>
                  <span className="legend-dot flagged" />
                  Flagged ({flaggedInResultCount})
                </span>
                <span>
                  <span className="legend-dot g2p" />
                  G2P fallback ({g2pCount})
                </span>
              </span>
            </div>
          </div>
        </div>
      </div>

      {/* Token Trace Table */}
      <div className="card section-gap">
        <div className="card-header">
          <h2 className="card-title">Token Trace</h2>
          <span className="status-note">
            {result.tokens.length} token{result.tokens.length === 1 ? "" : "s"}
            {g2pCount > 0 ? ` · ${g2pCount} G2P fallback` : ""}
            {flaggedInResultCount > 0 ? ` · ${flaggedInResultCount} flagged` : ""}
          </span>
        </div>

        <div className="table-wrap">
          {result.tokens.length === 0 ? (
            <div className="empty-state">Enter Bengali text above to inspect token layers.</div>
          ) : (
            <table>
              <thead>
                <tr>
                  <th>Original</th>
                  <th>Output ({outMode})</th>
                  <th>Layer</th>
                  <th>IPA</th>
                  <th style={{ width: "110px" }}>Action</th>
                </tr>
              </thead>
              <tbody>
                {result.tokens.map((tok, idx) => {
                  const isFlagged = flaggedSet.has(tok.original.trim());
                  const canFlag = WORD_LAYERS.has(tok.source_layer);
                  const originShort =
                    tok.origin && tok.origin !== "unknown"
                      ? ORIGIN_SHORT[tok.origin] || tok.origin
                      : "";

                  return (
                    <tr key={`${tok.original}-${idx}`} className={isFlagged ? "row-flagged" : ""}>
                      <td className="cell-bn">
                        {tok.original}
                        {isFlagged && <span className="badge badge-flagged">flagged</span>}
                      </td>
                      <td className="cell-pa">
                        {outMode === "clean" ? tok.clean : tok.vocalized}
                      </td>
                      <td>
                        <span className={badgeClass(tok.source_layer)}>{tok.source_layer}</span>
                        {originShort && (
                          <span className="origin-tag" title={`Origin: ${tok.origin}`}>
                            {originShort}
                          </span>
                        )}
                      </td>
                      <td className="cell-ipa">{tok.ipa ? `/${tok.ipa}/` : "—"}</td>
                      <td>
                        {canFlag ? (
                          <button
                            type="button"
                            className="btn btn-amber btn-sm"
                            onClick={(ev) => openWordPopover(tok, ev.currentTarget)}
                          >
                            Flag
                          </button>
                        ) : (
                          <span className="status-note">—</span>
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

      {/* Floating selection chip for multi-word phrase flagging */}
      {phraseChip && (
        <button
          type="button"
          className="selection-chip"
          style={{
            left: `${Math.max(12, Math.min((window.innerWidth || 1024) - 240, phraseChip.rect.left))}px`,
            top: `${Math.max(12, phraseChip.rect.top - 40)}px`,
          }}
          onClick={handleOpenPhraseFromChip}
        >
          Flag phrase: “{phraseChip.bnWord.slice(0, 28)}
          {phraseChip.bnWord.length > 28 ? "…" : ""}”
        </button>
      )}

      {/* Contextual Flag / Override / Golden Popover */}
      {flagTarget && (
        <FlagPopover
          target={flagTarget}
          fullInputText={inputText}
          fullOutputClean={result.clean}
          fullOutputVocalized={result.vocalized}
          aiTriggerMode={aiTriggerMode}
          writesEnabled={writesEnabled}
          onClose={() => setFlagTarget(null)}
          onFlagged={handleFlagged}
          onOverrideSaved={handleOverrideSaved}
          onToast={onToast}
        />
      )}
    </div>
  );
}
