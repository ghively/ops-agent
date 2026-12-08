"use client";

import { Icon } from "@/components/icons";
import { ToolStep, failed } from "@/components/tool-rendering";
import type { ToolCardProps } from "./registry";
import { kiwiPageUrl } from "@/lib/oa-api";

export interface KbPage {
  path: string;
  title: string;
  snippet: string;
  steps: string[];
}

function clean(line: string): string {
  return line.replace(/\[\[([^\]|]+)\|?([^\]]*)\]\]/g, (_m, a, b) => b || a).replace(/[*_`]/g, "").trim();
}

/** Title (first # heading, else the file name), first paragraph, and the first numbered list as steps. */
export function summarizePage(path: string, text: string): KbPage {
  const lines = text.split("\n");
  const heading = lines.find((line) => /^#\s+/.test(line));
  const file = path.split("/").pop()?.replace(/\.md$/, "") || path;
  const title = heading ? clean(heading.replace(/^#\s+/, "")) : file;
  let snippet = "";
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) { if (snippet) break; continue; }
    if (/^(#|[-*+]\s|\d+[.)]\s|>|\||```|---)/.test(line)) { if (snippet) break; continue; }
    snippet += (snippet ? " " : "") + clean(line);
  }
  const steps: string[] = [];
  let inList = false;
  for (const raw of lines) {
    const match = raw.match(/^\s{0,3}\d+[.)]\s+(.*)$/);
    if (match) { steps.push(clean(match[1])); inList = true; }
    else if (inList && raw.trim() && !/^\s{2,}/.test(raw)) break;
    if (steps.length >= 15) break;
  }
  return { path, title, snippet: snippet.length > 280 ? `${snippet.slice(0, 277)}…` : snippet, steps };
}

/** Citation card for kb_read: which page the answer used, its gist, and its steps if it is a runbook. */
export function KbPageCard({ name, status, parameters, result }: ToolCardProps) {
  const path = typeof parameters.path === "string" ? parameters.path : "";
  if (status !== "complete" || !result || failed(result) || !path) {
    return <ToolStep name={name} status={status} result={result} note={path ? path.split("/").pop() : undefined} />;
  }
  const page = summarizePage(path, result);
  const folder = path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
  return (
    <section className="media-card oa-kb" aria-label={`Source: ${page.title}`} data-testid="oa-kb-page">
      <header className="oa-kb__head">
        <span className="oa-kb__icon" aria-hidden="true"><Icon name="book" size={15} /></span>
        <div>
          <p className="oa-kb__eyebrow">Source{folder ? ` · ${folder}` : ""}</p>
          <h3 className="oa-kb__title">
            <a href={kiwiPageUrl(path) ?? undefined} target="_blank" rel="noreferrer" title="Open in KiwiFS">{page.title}</a>
          </h3>
        </div>
      </header>
      {page.snippet && <p className="oa-kb__snippet">{page.snippet}</p>}
      {page.steps.length > 1 && (
        <details className="oa-kb__steps">
          <summary>Steps ({page.steps.length})</summary>
          <ol>{page.steps.map((step, index) => <li key={index}>{step}</li>)}</ol>
        </details>
      )}
      <p className="oa-kb__path"><a href={kiwiPageUrl(path) ?? undefined} target="_blank" rel="noreferrer"><code>{path}</code></a></p>
    </section>
  );
}

/** kb_search: the step line, with the pages it found tucked under a toggle. */
export function KbSearchCard({ name, status, parameters, result }: ToolCardProps) {
  const query = typeof parameters.query === "string" ? parameters.query : "";
  const hits = (result || "").split("\n").map((line) => line.match(/^- ([^:]+\.md):\s*(.*)$/)).filter(Boolean) as RegExpMatchArray[];
  if (status !== "complete" || hits.length === 0) {
    return <ToolStep name={name} status={status} result={result} note={status === "complete" ? "no pages" : undefined} />;
  }
  return (
    <details className="oa-search">
      <summary>
        <ToolStep name={name} status={status} result={result} note={`${hits.length} pages${query ? ` for “${query}”` : ""}`} />
      </summary>
      <ul>
        {hits.map(([, path, snippet]) => (
          <li key={path}>
            <a href={kiwiPageUrl(path) ?? undefined} target="_blank" rel="noreferrer"><code>{path}</code></a>
            {snippet && <span>{snippet.trim().slice(0, 140)}</span>}
          </li>
        ))}
      </ul>
    </details>
  );
}
