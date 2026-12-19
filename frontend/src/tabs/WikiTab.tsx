import { useMemo, useState } from "react";
import type { OutputFont, OutputMode } from "../types";

const PRESETS: readonly { title: string; subtitle: string }[] = [
  { title: "ঢাকা", subtitle: "Capital of Bangladesh" },
  { title: "বাংলাদেশ", subtitle: "Country overview" },
  { title: "বাংলা ভাষা", subtitle: "Bengali language" },
  { title: "ইতিহাস", subtitle: "History" },
] as const;

export function WikiTab() {
  const [title, setTitle] = useState("ঢাকা");
  const [mode, setMode] = useState<OutputMode>("clean");
  const [font, setFont] = useState<OutputFont>("naskh");

  const effectiveTitle = title.trim() || "ঢাকা";
  const targetHref = useMemo(() => {
    const encoded = encodeURIComponent(effectiveTitle);
    const params = new URLSearchParams({ mode, font });
    return `/wiki/${encoded}?${params.toString()}`;
  }, [effectiveTitle, mode, font]);

  return (
    <div className="workbench-stack">
      <div className="split-grid">
        <div className="card">
          <div className="card-header">
            <h2 className="card-title">Bengali Wikipedia Launcher</h2>
            <span className="status-note">RTL Proxy + Interactive Overlay</span>
          </div>
          <div className="card-body">
            <div className="field">
              <label htmlFor="wiki-title-input">Article Title (bn.wikipedia.org)</label>
              <input
                id="wiki-title-input"
                type="text"
                className="input-bn"
                dir="ltr"
                lang="bn"
                maxLength={200}
                placeholder="e.g. ঢাকা, বাংলাদেশ, কাজী নজরুল ইসলাম"
                value={title}
                onChange={(ev) => setTitle(ev.target.value)}
              />
            </div>

            <div className="wiki-options-row">
              <div className="field">
                <label>Output Mode</label>
                <div className="segmented" role="group" aria-label="Wikipedia output mode">
                  <button
                    type="button"
                    className={mode === "clean" ? "active" : ""}
                    onClick={() => setMode("clean")}
                  >
                    Clean
                  </button>
                  <button
                    type="button"
                    className={mode === "vocalized" ? "active" : ""}
                    onClick={() => setMode("vocalized")}
                  >
                    Vocalized
                  </button>
                </div>
              </div>

              <div className="field">
                <label>Arabic Script Font</label>
                <div className="segmented" role="group" aria-label="Wikipedia script font">
                  <button
                    type="button"
                    className={font === "naskh" ? "active" : ""}
                    onClick={() => setFont("naskh")}
                  >
                    Naskh
                  </button>
                  <button
                    type="button"
                    className={font === "nastaliq" ? "active" : ""}
                    onClick={() => setFont("nastaliq")}
                  >
                    Nastaliq
                  </button>
                </div>
              </div>
            </div>

            <div className="wiki-url-preview">
              <span className="preview-label">Proxy URL</span>
              <code>{targetHref}</code>
            </div>

            <div className="form-actions">
              <a
                href={targetHref}
                target="_blank"
                rel="noopener noreferrer"
                className="btn btn-primary"
              >
                Open Article in New Tab ↗
              </a>
              <a href={targetHref} className="btn">
                Open Here
              </a>
            </div>
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <h2 className="card-title">Quick Presets</h2>
            <span className="status-note">1-Click Launch</span>
          </div>
          <div className="card-body">
            <div className="wiki-preset-grid">
              {PRESETS.map((preset) => {
                const params = new URLSearchParams({ mode, font });
                const href = `/wiki/${encodeURIComponent(preset.title)}?${params.toString()}`;
                const isSelected = effectiveTitle === preset.title;
                return (
                  <div
                    key={preset.title}
                    className={`wiki-preset-card${isSelected ? " active" : ""}`}
                  >
                    <button
                      type="button"
                      className="wiki-preset-select"
                      onClick={() => setTitle(preset.title)}
                    >
                      <span className="cell-bn">{preset.title}</span>
                      <span className="status-note">{preset.subtitle}</span>
                    </button>
                    <a
                      href={href}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="btn btn-sm"
                    >
                      Open ↗
                    </a>
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </div>

      <div className="card">
        <div className="card-header">
          <h2 className="card-title">Interactive Review Tools on Proxied Articles</h2>
        </div>
        <div className="card-body">
          <div className="wiki-guide-grid">
            <div className="wiki-guide-item">
              <div className="popover-section-label">Flag Mode</div>
              <p>
                Toggle <strong>Flag Mode</strong> in the sticky article bar to turn every word on
                the Wikipedia page into a clickable review target. Clicking a word opens the same
                flag/override popover used in the Translator tab and links the note back to{" "}
                <code>wiki:&lt;title&gt;</code>.
              </p>
            </div>
            <div className="wiki-guide-item">
              <div className="popover-section-label">Alt + Click Shortcut</div>
              <p>
                Even while Flag Mode is off, hold <strong>Alt</strong> and click any word or phrase
                to inspect its source layer, IPA, and flag or override it immediately without
                following Wikipedia hyperlinks.
              </p>
            </div>
            <div className="wiki-guide-item">
              <div className="popover-section-label">Bengali Gloss Overlay</div>
              <p>
                Toggle <strong>Show Bengali Gloss</strong> in the article bar to display the
                original Bengali word interlinearly beneath each Perso-Arabic token for fast
                side-by-side proofreading.
              </p>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
