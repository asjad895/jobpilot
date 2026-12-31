import { useMemo, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import rehypeSanitize from 'rehype-sanitize';
import type { CitationItem } from '../lib/api';

/** Turn legacy Mermaid pie blocks into markdown lists; drop other diagram fences. */
function mermaidToMarkdown(code: string): string {
  const trimmed = code.trim();
  if (!/^pie\b/i.test(trimmed)) {
    return '';
  }
  const lines = trimmed.split('\n').map((l) => l.trim()).filter(Boolean);
  const titleLine = lines.find((l) => /^pie\s+title\b/i.test(l));
  const title = titleLine
    ? titleLine.replace(/^pie\s+title\s+/i, '').trim()
    : 'Skills demand';
  const items: string[] = [];
  for (const line of lines) {
    const m = /^"([^"]+)"\s*:\s*([\d.]+)\s*$/.exec(line);
    if (m) items.push(`- **${m[1]}** — ${m[2]}%`);
  }
  if (items.length === 0) return '';
  return `**${title}**\n\n${items.join('\n')}`;
}

/** Fix GFM table quirks; convert/remove Mermaid so the UI never runs a diagram engine. */
function normalizeReportMarkdown(md: string): string {
  let text = md
    .replace(/\r\n/g, '\n')
    .replace(/<br\s*\/?>/gi, ' · ')
    .replace(/```mermaid\s*\n([\s\S]*?)```/gi, (_full, code: string) => {
      const converted = mermaidToMarkdown(String(code));
      return converted ? `\n${converted}\n` : '\n';
    });

  const lines = text.split('\n');
  const out: string[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const isTableRow = /^\s*\|.*\|\s*$/.test(line);
    if (!isTableRow) {
      out.push(line);
      i += 1;
      continue;
    }
    out.push(line.trim());
    i += 1;
    while (i < lines.length) {
      const next = lines[i];
      if (next.trim() === '') {
        let j = i + 1;
        while (j < lines.length && lines[j].trim() === '') j += 1;
        if (j < lines.length && /^\s*\|.*\|\s*$/.test(lines[j])) {
          i = j;
          continue;
        }
        break;
      }
      if (/^\s*\|.*\|\s*$/.test(next)) {
        out.push(next.trim());
        i += 1;
        continue;
      }
      break;
    }
  }
  return out.join('\n').replace(/\n{3,}/g, '\n\n');
}

export function slugifyHeading(text: string): string {
  return text
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, 64);
}

/** Build unique heading ids in document order (shared by nav + rendered h2). */
export function allocateHeadingId(
  label: string,
  seen: Map<string, number>,
): string {
  const base = slugifyHeading(label) || 'section';
  const n = (seen.get(base) ?? 0) + 1;
  seen.set(base, n);
  return n === 1 ? base : `${base}-${n}`;
}

/**
 * Dynamic section nav from whatever ## (or fallback #) headings the report has.
 * No hardcoded section list — unknown extra sections appear automatically.
 * IDs are allocated in document order for every # / ## so they match rendered anchors.
 */
export function extractReportSections(md: string): { id: string; label: string }[] {
  const normalized = normalizeReportMarkdown(md);
  const all: { id: string; label: string; level: number }[] = [];
  const seen = new Map<string, number>();

  for (const line of normalized.split('\n')) {
    const m = /^(#{1,2})\s+(.+)$/.exec(line.trim());
    if (!m) continue;
    const label = m[2].replace(/\*\*/g, '').trim();
    if (!label) continue;
    all.push({
      id: allocateHeadingId(label, seen),
      label,
      level: m[1].length,
    });
  }

  const h2 = all.filter((x) => x.level === 2);
  if (h2.length > 0) return h2.map(({ id, label }) => ({ id, label }));

  const h1 = all.filter((x) => x.level === 1);
  if (h1.length <= 1) return h1.map(({ id, label }) => ({ id, label }));
  return h1.slice(1).map(({ id, label }) => ({ id, label }));
}

function plainText(children: ReactNode): string {
  if (typeof children === 'string' || typeof children === 'number') return String(children);
  if (Array.isArray(children)) return children.map(plainText).join('');
  if (children && typeof children === 'object' && 'props' in children) {
    // @ts-expect-error react element
    return plainText(children.props?.children);
  }
  return '';
}

function splitCompanyRole(children: ReactNode): { company: string; role: string } | null {
  const text = plainText(children).replace(/\s+/g, ' ').trim();
  const m = /^(.+?)\s*[—–-]\s+(.+)$/.exec(text);
  if (!m) return null;
  const company = m[1].trim();
  const role = m[2].trim();
  // Heuristic: company chips, not long prose bullets
  if (company.length < 2 || company.length > 48 || role.length < 4) return null;
  if (company.split(' ').length > 6) return null;
  return { company, role };
}

function extractCodeText(children: ReactNode): string {
  if (typeof children === 'string') return children;
  if (Array.isArray(children)) return children.map(extractCodeText).join('');
  if (children && typeof children === 'object' && 'props' in children) {
    // @ts-expect-error react element children
    return extractCodeText(children.props?.children);
  }
  return '';
}

type ReportMarkdownProps = {
  content: string;
  citations?: CitationItem[];
};

/** Replace inline [src-NNN] tags with clickable Markdown links when known. */
function linkifyCitations(md: string, citations?: CitationItem[]): string {
  if (!citations || citations.length === 0) return md;
  const byId = new Map<string, CitationItem>();
  for (const c of citations) {
    byId.set(c.source_id, c);
  }
  return md.replace(/\[(src-\d{3,})\]/g, (_full, id: string) => {
    const item = byId.get(id);
    if (!item || !item.canonical_url) return `[${id}]`;
    const safeTitle = `${item.title} — ${item.company}`.replace(/["[\]]/g, '');
    return `[${id}](${item.canonical_url} "${safeTitle}")`;
  });
}

export default function ReportMarkdown({ content, citations }: ReportMarkdownProps) {
  const normalized = useMemo(() => {
    if (!content?.trim()) return '';
    return linkifyCitations(normalizeReportMarkdown(content), citations);
  }, [content, citations]);
  const headingIds = new Map<string, number>();

  if (!normalized) return null;

  const nextHeadingId = (label: string) => allocateHeadingId(label, headingIds);

  return (
    <div className="report-markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={[rehypeSanitize]}
        components={{
          h1: ({ children }) => {
            const label = plainText(children).trim();
            const id = nextHeadingId(label);
            return (
              <h1
                id={id}
                className="mb-5 scroll-mt-28 text-2xl font-bold tracking-tight text-white first:mt-0 mt-10"
              >
                {children}
              </h1>
            );
          },
          h2: ({ children }) => {
            const label = plainText(children).trim();
            const id = nextHeadingId(label);
            return (
              <h2
                id={id}
                className="mt-10 mb-4 scroll-mt-28 border-b border-white/10 pb-2 text-lg font-bold text-sky-300"
              >
                {children}
              </h2>
            );
          },
          h3: ({ children }) => (
            <h3 className="mt-6 mb-2 text-base font-semibold text-emerald-400/95">{children}</h3>
          ),
          h4: ({ children }) => (
            <h4 className="mt-4 mb-2 text-sm font-semibold text-gray-200">{children}</h4>
          ),
          p: ({ children }) => (
            <p className="mb-3 max-w-3xl text-sm leading-relaxed text-gray-300">{children}</p>
          ),
          strong: ({ children }) => (
            <strong className="font-semibold text-white">{children}</strong>
          ),
          em: ({ children }) => <em className="italic text-gray-200">{children}</em>,
          ul: ({ children }) => (
            <ul className="report-ul mb-5 space-y-1.5 pl-0 text-sm text-gray-300">{children}</ul>
          ),
          ol: ({ children }) => (
            <ol className="mb-5 list-decimal space-y-1.5 pl-5 text-sm text-gray-300">{children}</ol>
          ),
          li: ({ children }) => {
            const company = splitCompanyRole(children);
            if (company) {
              return (
                <li className="company-chip list-none rounded-xl border border-white/10 bg-white/[0.04] px-3.5 py-3">
                  <div className="text-sm font-semibold text-white leading-snug">{company.company}</div>
                  <div className="mt-1 text-xs leading-relaxed text-gray-400">{company.role}</div>
                </li>
              );
            }
            return (
              <li className="ml-5 list-disc leading-relaxed marker:text-emerald-500/70">{children}</li>
            );
          },
          hr: () => <hr className="my-8 border-white/10" />,
          a: ({ href, children }) => (
            <a
              href={href}
              target="_blank"
              rel="noreferrer"
              className="text-emerald-400 underline decoration-emerald-400/40 underline-offset-2 hover:text-emerald-300"
            >
              {children}
            </a>
          ),
          blockquote: ({ children }) => (
            <blockquote className="my-4 border-l-2 border-emerald-500/40 pl-4 text-sm text-gray-400 italic">
              {children}
            </blockquote>
          ),
          table: ({ children }) => (
            <div className="my-5 w-full overflow-x-auto rounded-xl border border-white/10">
              <table className="w-full border-collapse text-left text-sm table-fixed">
                {children}
              </table>
            </div>
          ),
          thead: ({ children }) => (
            <thead className="bg-white/[0.06] text-gray-100">{children}</thead>
          ),
          tbody: ({ children }) => <tbody>{children}</tbody>,
          tr: ({ children }) => (
            <tr className="align-top odd:bg-transparent even:bg-white/[0.03] border-b border-white/5 last:border-0">
              {children}
            </tr>
          ),
          th: ({ children }) => (
            <th className="px-3 py-2.5 text-xs font-semibold uppercase tracking-wide text-gray-300 whitespace-normal break-words">
              {children}
            </th>
          ),
          td: ({ children }) => (
            <td className="px-3 py-2.5 text-gray-300 leading-relaxed whitespace-normal break-words align-top">
              {children}
            </td>
          ),
          code: ({ className, children, ...props }) => {
            const match = /language-(\w+)/.exec(className || '');
            const lang = match?.[1];

            // Legacy reports may still contain mermaid fences; never render a diagram engine
            if (lang === 'mermaid') {
              const text = extractCodeText(children).replace(/\n$/, '');
              const asMd = mermaidToMarkdown(text);
              if (asMd) {
                return (
                  <div className="my-4 rounded-xl border border-white/10 bg-white/[0.03] px-4 py-3 text-sm text-gray-300">
                    <ReactMarkdown remarkPlugins={[remarkGfm]} rehypePlugins={[rehypeSanitize]}>
                      {asMd}
                    </ReactMarkdown>
                  </div>
                );
              }
              return null;
            }

            if (lang || className) {
              return (
                <pre className="my-4 overflow-x-auto rounded-xl border border-white/10 bg-black/40 p-4 text-xs text-gray-200">
                  <code className={className} {...props}>
                    {children}
                  </code>
                </pre>
              );
            }

            return (
              <code
                className="rounded bg-white/10 px-1.5 py-0.5 text-[0.85em] text-emerald-300"
                {...props}
              >
                {children}
              </code>
            );
          },
          pre: ({ children }) => <>{children}</>,
        }}
      >
        {normalized}
      </ReactMarkdown>

      {citations && citations.length > 0 && (
        <div className="mt-6 pt-4 border-t border-white/10">
          <p className="text-[11px] font-semibold uppercase tracking-wider text-gray-400 mb-2">
            Verified Sources ({citations.length})
          </p>
          <div className="flex flex-wrap gap-2">
            {citations.map((c) => (
              <a
                key={c.source_id}
                href={c.canonical_url || c.url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1.5 rounded-lg border border-white/10 bg-white/[0.04] hover:border-emerald-400/40 px-2.5 py-1 text-xs text-gray-300 hover:text-white transition-colors"
                title={`${c.title} @ ${c.company} (${c.source_tool})`}
              >
                <span className="font-mono text-emerald-400">[{c.source_id}]</span>
                <span className="truncate max-w-[180px]">{c.company || c.title}</span>
              </a>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
