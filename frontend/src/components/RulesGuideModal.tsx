import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";

interface RulesGuideModalProps {
  open: boolean;
  onClose: () => void;
}

interface HeadingItem {
  id: string;
  level: number;
  text: string;
}

type MdBlock =
  | { kind: "heading"; id: string; level: number; text: string }
  | { kind: "code"; lang: string; content: string }
  | { kind: "table"; headers: string[]; rows: string[][] }
  | { kind: "ul"; items: string[] }
  | { kind: "ol"; items: string[] }
  | { kind: "blockquote"; lines: string[] }
  | { kind: "hr" }
  | { kind: "paragraph"; text: string };

function slugify(text: string): string {
  const clean = text
    .toLowerCase()
    .replace(/[^\p{L}\p{N}\s-]/gu, "")
    .trim()
    .replace(/\s+/g, "-");
  return clean || "section";
}

function splitTableRow(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  return trimmed.split("|").map((cell) => cell.trim());
}

function isTableSeparator(line: string): boolean {
  const trimmed = line.trim();
  if (!trimmed.includes("-")) return false;
  return /^\|?[\s:|-]+\|?$/.test(trimmed);
}

function parseMarkdown(source: string): { blocks: MdBlock[]; headings: HeadingItem[] } {
  const lines = source.replace(/\r\n/g, "\n").split("\n");
  const blocks: MdBlock[] = [];
  const headings: HeadingItem[] = [];
  const seenSlugs = new Map<string, number>();

  const uniqueSlug = (text: string): string => {
    const base = slugify(text);
    const count = seenSlugs.get(base) ?? 0;
    seenSlugs.set(base, count + 1);
    return count === 0 ? base : `${base}-${count + 1}`;
  };

  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i += 1;
      continue;
    }

    // Fenced code block
    if (trimmed.startsWith("```")) {
      const lang = trimmed.slice(3).trim();
      const buf: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        buf.push(lines[i]);
        i += 1;
      }
      i += 1; // Skip closing fence if present
      blocks.push({ kind: "code", lang, content: buf.join("\n") });
      continue;
    }

    // Heading
    const headingMatch = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      const text = headingMatch[2].replace(/\s+#+\s*$/, "").trim();
      const id = uniqueSlug(text);
      blocks.push({ kind: "heading", id, level, text });
      if (level <= 3) {
        headings.push({ id, level, text });
      }
      i += 1;
      continue;
    }

    // Horizontal rule
    if (/^(?:---+|\*\*\*+|___+)$/.test(trimmed)) {
      blocks.push({ kind: "hr" });
      i += 1;
      continue;
    }

    // Table
    if (
      trimmed.includes("|") &&
      i + 1 < lines.length &&
      isTableSeparator(lines[i + 1])
    ) {
      const headers = splitTableRow(trimmed);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().includes("|") && lines[i].trim() !== "") {
        rows.push(splitTableRow(lines[i]));
        i += 1;
      }
      blocks.push({ kind: "table", headers, rows });
      continue;
    }

    // Blockquote
    if (trimmed.startsWith(">")) {
      const buf: string[] = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        buf.push(lines[i].trim().replace(/^>\s?/, ""));
        i += 1;
      }
      blocks.push({ kind: "blockquote", lines: buf });
      continue;
    }

    // Unordered list
    if (/^[-*+]\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^[-*+]\s+/, ""));
        i += 1;
      }
      blocks.push({ kind: "ul", items });
      continue;
    }

    // Ordered list
    if (/^\d+\.\s+/.test(trimmed)) {
      const items: string[] = [];
      while (i < lines.length && /^\d+\.\s+/.test(lines[i].trim())) {
        items.push(lines[i].trim().replace(/^\d+\.\s+/, ""));
        i += 1;
      }
      blocks.push({ kind: "ol", items });
      continue;
    }

    // Paragraph (coalesce consecutive plain lines)
    const paraLines: string[] = [trimmed];
    i += 1;
    while (i < lines.length) {
      const nxt = lines[i].trim();
      if (
        !nxt ||
        nxt.startsWith("```") ||
        /^#{1,4}\s+/.test(nxt) ||
        /^[-*+]\s+/.test(nxt) ||
        /^\d+\.\s+/.test(nxt) ||
        nxt.startsWith(">") ||
        (nxt.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1]))
      ) {
        break;
      }
      paraLines.push(nxt);
      i += 1;
    }
    blocks.push({ kind: "paragraph", text: paraLines.join(" ") });
  }

  return { blocks, headings };
}

function isSafeHref(rawUrl: string): boolean {
  const url = rawUrl.trim();
  if (url.startsWith("#")) return true;
  try {
    const parsed = new URL(url, window.location.origin);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

const INLINE_TOKEN_RE = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*\n]+\*|\[[^\]]+\]\([^)]+\))/g;

function renderInline(text: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  INLINE_TOKEN_RE.lastIndex = 0;

  let key = 0;
  while ((match = INLINE_TOKEN_RE.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index));
    }
    const token = match[0];
    if (token.startsWith("`") && token.endsWith("`")) {
      nodes.push(<code key={key++}>{token.slice(1, -1)}</code>);
    } else if (token.startsWith("**") && token.endsWith("**")) {
      nodes.push(<strong key={key++}>{token.slice(2, -2)}</strong>);
    } else if (token.startsWith("*") && token.endsWith("*")) {
      nodes.push(<em key={key++}>{token.slice(1, -1)}</em>);
    } else if (token.startsWith("[")) {
      const linkMatch = token.match(/^\[([^\]]+)\]\(([^)]+)\)$/);
      if (linkMatch && isSafeHref(linkMatch[2])) {
        const external = /^https?:\/\//i.test(linkMatch[2].trim());
        nodes.push(
          <a
            key={key++}
            href={linkMatch[2].trim()}
            target={external ? "_blank" : undefined}
            rel={external ? "noopener noreferrer" : undefined}
          >
            {linkMatch[1]}
          </a>,
        );
      } else {
        nodes.push(token);
      }
    } else {
      nodes.push(token);
    }
    lastIndex = match.index + token.length;
  }

  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex));
  }
  return nodes;
}

export function RulesGuideModal({ open, onClose }: RulesGuideModalProps) {
  const [content, setContent] = useState<string>("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string>("");
  const [loadedOnce, setLoadedOnce] = useState(false);
  const [retrySeq, setRetrySeq] = useState(0);
  const contentRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (ev: KeyboardEvent) => {
      if (ev.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  useEffect(() => {
    if (!open || loadedOnce) return;
    let cancelled = false;
    setLoading(true);
    setError("");
    api
      .rulesReadme()
      .then((res) => {
        if (cancelled) return;
        setContent(res.content || "");
        setLoadedOnce(true);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "Failed to load rules guide.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, loadedOnce, retrySeq]);

  const parsed = useMemo(() => parseMarkdown(content), [content]);

  if (!open) return null;

  const jumpTo = (id: string) => {
    const container = contentRef.current;
    if (!container) return;
    const target = container.querySelector<HTMLElement>(`[data-heading-id="${CSS.escape(id)}"]`);
    if (target) {
      target.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="presentation"
      onClick={(ev) => {
        if (ev.target === ev.currentTarget) onClose();
      }}
    >
      <div
        className="modal-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="rules-guide-title"
      >
        <div className="modal-header">
          <h2 id="rules-guide-title" className="modal-title">
            Dobhashi Rules &amp; Architecture Guide
          </h2>
          <button
            type="button"
            className="popover-close"
            aria-label="Close rules guide"
            onClick={onClose}
          >
            ×
          </button>
        </div>

        <div className="modal-layout">
          <aside className="modal-toc" aria-label="Section navigation">
            <div className="modal-toc-title">Sections</div>
            {parsed.headings.length === 0 ? (
              <span className="status-note">—</span>
            ) : (
              parsed.headings.map((h) => (
                <button
                  key={h.id}
                  type="button"
                  className={`toc-link level-${h.level}`}
                  onClick={() => jumpTo(h.id)}
                >
                  {h.text}
                </button>
              ))
            )}
          </aside>

          <div className="modal-content md-view" ref={contentRef}>
            {loading && <div className="empty-state">Loading README rules guide…</div>}
            {error && (
              <div className="popover-error">
                {error}{" "}
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => {
                    setLoadedOnce(false);
                    setRetrySeq((n) => n + 1);
                  }}
                >
                  Retry
                </button>
              </div>
            )}
            {!loading &&
              !error &&
              parsed.blocks.map((block, idx) => {
                switch (block.kind) {
                  case "heading": {
                    if (block.level === 1) {
                      return (
                        <h1 key={idx} data-heading-id={block.id}>
                          {renderInline(block.text)}
                        </h1>
                      );
                    }
                    if (block.level === 2) {
                      return (
                        <h2 key={idx} data-heading-id={block.id}>
                          {renderInline(block.text)}
                        </h2>
                      );
                    }
                    if (block.level === 3) {
                      return (
                        <h3 key={idx} data-heading-id={block.id}>
                          {renderInline(block.text)}
                        </h3>
                      );
                    }
                    return (
                      <h4 key={idx} data-heading-id={block.id}>
                        {renderInline(block.text)}
                      </h4>
                    );
                  }
                  case "code":
                    return (
                      <pre key={idx} data-lang={block.lang || undefined}>
                        <code>{block.content}</code>
                      </pre>
                    );
                  case "table":
                    return (
                      <div key={idx} className="table-wrap">
                        <table>
                          <thead>
                            <tr>
                              {block.headers.map((head, hIdx) => (
                                <th key={hIdx}>{renderInline(head)}</th>
                              ))}
                            </tr>
                          </thead>
                          <tbody>
                            {block.rows.map((row, rIdx) => (
                              <tr key={rIdx}>
                                {block.headers.map((_, cIdx) => (
                                  <td key={cIdx}>{renderInline(row[cIdx] ?? "")}</td>
                                ))}
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    );
                  case "ul":
                    return (
                      <ul key={idx}>
                        {block.items.map((item, iIdx) => (
                          <li key={iIdx}>{renderInline(item)}</li>
                        ))}
                      </ul>
                    );
                  case "ol":
                    return (
                      <ol key={idx}>
                        {block.items.map((item, iIdx) => (
                          <li key={iIdx}>{renderInline(item)}</li>
                        ))}
                      </ol>
                    );
                  case "blockquote":
                    return (
                      <blockquote key={idx}>
                        {block.lines.map((line, lIdx) => (
                          <p key={lIdx}>{renderInline(line)}</p>
                        ))}
                      </blockquote>
                    );
                  case "hr":
                    return <hr key={idx} />;
                  case "paragraph":
                    return <p key={idx}>{renderInline(block.text)}</p>;
                }
              })}
          </div>
        </div>
      </div>
    </div>
  );
}
