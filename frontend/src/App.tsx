import { useCallback, useEffect, useRef, useState } from "react";
import { api, getStoredAdminToken, setStoredAdminToken } from "./api";
import { RulesGuideModal } from "./components/RulesGuideModal";
import { ToastStack } from "./components/Toast";
import { GoldenTestsTab } from "./tabs/GoldenTestsTab";
import { LexiconRulesTab } from "./tabs/LexiconRulesTab";
import { NotesTab } from "./tabs/NotesTab";
import { ScannerTab } from "./tabs/ScannerTab";
import { SettingsTab } from "./tabs/SettingsTab";
import { TranslatorTab } from "./tabs/TranslatorTab";
import { WikiTab } from "./tabs/WikiTab";
import type {
  MeResponse,
  NoteStatusCounts,
  TabId,
  ToastKind,
  ToastMessage,
  WorkbenchSettings,
} from "./types";

interface TabDef {
  id: TabId;
  label: string;
}

const TABS: readonly TabDef[] = [
  { id: "translator", label: "Translator" },
  { id: "notes", label: "Notes" },
  { id: "lexicon", label: "Lexicon & Rules" },
  { id: "scanner", label: "Scanner" },
  { id: "golden", label: "Golden Tests" },
  { id: "wiki", label: "Wikipedia" },
  { id: "settings", label: "Settings" },
] as const;

const VALID_TABS = new Set<string>(TABS.map((t) => t.id));

interface ParsedHash {
  tab: TabId;
  params: URLSearchParams;
}

function parseHash(rawHash: string): ParsedHash {
  const cleaned = rawHash.replace(/^#/, "").trim();
  if (!cleaned) {
    return { tab: "translator", params: new URLSearchParams() };
  }
  const qIdx = cleaned.indexOf("?");
  const tabPart = (qIdx >= 0 ? cleaned.slice(0, qIdx) : cleaned).toLowerCase();
  const queryPart = qIdx >= 0 ? cleaned.slice(qIdx + 1) : "";
  const tab: TabId = VALID_TABS.has(tabPart) ? (tabPart as TabId) : "translator";
  return { tab, params: new URLSearchParams(queryPart) };
}

export function App() {
  const initialHash = parseHash(window.location.hash);
  const [activeTab, setActiveTab] = useState<TabId>(initialHash.tab);
  const [hashParams, setHashParams] = useState<URLSearchParams>(initialHash.params);

  const [me, setMe] = useState<MeResponse | null>(null);
  const [settings, setSettings] = useState<WorkbenchSettings | null>(null);
  const [openNotesCount, setOpenNotesCount] = useState<number>(0);
  const [adminTokenSet, setAdminTokenSet] = useState<boolean>(() => Boolean(getStoredAdminToken()));
  const [rulesOpen, setRulesOpen] = useState(false);

  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const toastIdRef = useRef(0);

  const pushToast = useCallback((message: string, kind: ToastKind = "success") => {
    const id = ++toastIdRef.current;
    setToasts((prev) => [...prev.slice(-4), { id, message, kind }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 4200);
  }, []);

  const dismissToast = useCallback((id: number) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const applyNoteCounts = useCallback((counts: NoteStatusCounts) => {
    const activeTotal =
      (counts.open ?? 0) + (counts.ai_ready ?? 0) + (counts.needs_discussion ?? 0);
    setOpenNotesCount(activeTotal);
  }, []);

  const refreshOpenNotesCount = useCallback(async () => {
    try {
      const res = await api.listNotes({ status: "active", limit: 1 });
      applyNoteCounts(res.counts || {});
    } catch {
      // Quietly keep previous count when unauthenticated or offline
    }
  }, [applyNoteCounts]);

  useEffect(() => {
    api
      .me()
      .then((res) => setMe(res))
      .catch(() => setMe(null));

    api
      .getSettings()
      .then((res) => setSettings(res.settings))
      .catch(() => setSettings(null));

    void refreshOpenNotesCount();
  }, [refreshOpenNotesCount]);

  useEffect(() => {
    const onHashChange = () => {
      const parsed = parseHash(window.location.hash);
      setActiveTab(parsed.tab);
      setHashParams(parsed.params);
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  const switchTab = (tab: TabId) => {
    setActiveTab(tab);
    setHashParams(new URLSearchParams());
    const nextHash = `#${tab}`;
    if (window.location.hash !== nextHash) {
      window.location.hash = nextHash;
    }
  };

  const handleAdminTokenToggle = () => {
    if (adminTokenSet) {
      setStoredAdminToken("");
      setAdminTokenSet(false);
      pushToast("Admin token cleared from session", "info");
      return;
    }
    const entered = window.prompt("Enter DOBHASHI_ADMIN_TOKEN to enable editing:");
    if (entered === null) return;
    const trimmed = entered.trim();
    if (!trimmed) return;
    setStoredAdminToken(trimmed);
    setAdminTokenSet(true);
    pushToast("Admin token saved for this session", "success");
  };

  const clearSourceFilterHash = useCallback(() => {
    if (!hashParams.has("source")) return;
    const next = new URLSearchParams(hashParams);
    next.delete("source");
    const qs = next.toString();
    const nextHash = `#${activeTab}${qs ? `?${qs}` : ""}`;
    window.history.replaceState(null, "", nextHash);
    setHashParams(next);
  }, [activeTab, hashParams]);

  const writesEnabled = me?.writes_enabled ?? true;
  const aiTriggerMode = settings?.ai_trigger_mode ?? "auto";

  return (
    <div className="app-shell">
      <header className="masthead">
        <div className="masthead-inner">
          <div className="masthead-top">
            <div className="brand">
              <h1 className="brand-title">Dobhashi Studio</h1>
              <span className="brand-script">دوبھاشی</span>
              <span className="brand-sub">bn → bn-Arab Workbench</span>
            </div>

            <div className="masthead-actions">
              <button
                type="button"
                className="masthead-btn"
                onClick={() => setRulesOpen(true)}
              >
                Rules Guide
              </button>

              {me?.requires_admin_token && (
                <button
                  type="button"
                  className={`admin-unlock-btn${adminTokenSet ? " unlocked" : ""}`}
                  onClick={handleAdminTokenToggle}
                >
                  {adminTokenSet ? "Admin Unlocked" : "Unlock Admin"}
                </button>
              )}

              {me && (
                <div className="user-badge" title={`Auth mode: ${me.auth_mode}`}>
                  <span className="user-badge-email">{me.email}</span>
                  {!me.writes_enabled && <span className="mode-pill readonly">Read-Only</span>}
                </div>
              )}
            </div>
          </div>

          <nav className="nav-tabs" role="tablist" aria-label="Workbench tabs">
            {TABS.map((tab) => {
              const isActive = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  className={`nav-tab${isActive ? " active" : ""}`}
                  onClick={() => switchTab(tab.id)}
                >
                  <span>{tab.label}</span>
                  {tab.id === "notes" && (
                    <span className={`count-pill${openNotesCount > 0 ? " has-open" : ""}`}>
                      {openNotesCount}
                    </span>
                  )}
                </button>
              );
            })}
          </nav>
        </div>
      </header>

      <main className="container">
        {activeTab === "translator" && (
          <TranslatorTab
            aiTriggerMode={aiTriggerMode}
            writesEnabled={writesEnabled}
            onNotesChanged={() => void refreshOpenNotesCount()}
            onToast={pushToast}
          />
        )}

        {activeTab === "notes" && (
          <NotesTab
            initialSourcePage={hashParams.get("source") || ""}
            writesEnabled={writesEnabled}
            onNotesChanged={() => void refreshOpenNotesCount()}
            onCountsUpdated={applyNoteCounts}
            onClearSourceFilter={clearSourceFilterHash}
            onToast={pushToast}
          />
        )}

        {activeTab === "lexicon" && (
          <LexiconRulesTab
            writesEnabled={writesEnabled}
            onNotesChanged={() => void refreshOpenNotesCount()}
            onToast={pushToast}
          />
        )}

        {activeTab === "scanner" && (
          <ScannerTab
            writesEnabled={writesEnabled}
            onNotesChanged={() => void refreshOpenNotesCount()}
            onToast={pushToast}
          />
        )}

        {activeTab === "golden" && (
          <GoldenTestsTab writesEnabled={writesEnabled} onToast={pushToast} />
        )}

        {activeTab === "wiki" && <WikiTab />}

        {activeTab === "settings" && (
          <SettingsTab
            me={me}
            settings={settings}
            writesEnabled={writesEnabled}
            onSettingsChanged={(next) => setSettings(next)}
            onToast={pushToast}
          />
        )}
      </main>

      <RulesGuideModal open={rulesOpen} onClose={() => setRulesOpen(false)} />
      <ToastStack toasts={toasts} onDismiss={dismissToast} />
    </div>
  );
}

export default App;
