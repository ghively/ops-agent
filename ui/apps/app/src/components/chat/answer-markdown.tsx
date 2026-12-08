"use client";

import { useLayoutEffect, useRef, type ComponentProps, type ReactNode } from "react";
import { CopilotChatAssistantMessage } from "@copilotkit/react-core/v2";
import { defaultRehypePlugins } from "streamdown";
import type { Element, ElementContent, Root, RootContent } from "hast";
import { observeAnswerBlocks } from "./reveal-blocks";
import { ZoomImage } from "@/components/visuals/zoom";
import { SvgSketch } from "@/components/visuals/svg-sketch";
import { ChartFence } from "@/components/generative-ui/charts/chart-card";
import { kiwiPageUrl } from "@/lib/oa-api";

/**
 * Visual fences the agent can draw, besides Streamdown's own ```mermaid (rendered client-side with the
 * vendored mermaid package) and its highlighted code blocks:
 *   ```svg   -> a sanitised inline sketch (DOMPurify SVG profile, shown via <img>, click to zoom)
 *   ```chart -> {"chart": {...}} JSON drawn as a chart card
 * The rehype step runs after Streamdown's sanitiser and only swaps <pre><code class="language-svg|chart">
 * for <oa-svg>/<oa-chart> elements that carry the raw text; the components below draw them.
 */
const VISUAL_FENCES: Record<string, string> = { svg: "oa-svg", chart: "oa-chart" };

function textOf(node: ElementContent | RootContent): string {
  if (node.type === "text") return node.value;
  if ("children" in node) return (node.children as ElementContent[]).map(textOf).join("");
  return "";
}

function fenceLanguage(pre: Element): string | null {
  const code = pre.children.find((child): child is Element => child.type === "element" && child.tagName === "code");
  const classes = code?.properties?.className;
  const list = Array.isArray(classes) ? classes.map(String) : typeof classes === "string" ? classes.split(" ") : [];
  const language = list.find((name) => name.startsWith("language-"))?.slice("language-".length);
  return language && VISUAL_FENCES[language] ? language : null;
}

/** Knowledge base page paths as the agent writes them, e.g. "03-Operations/Runbook - Restore.md". */
const KB_PATH = /\b\d{2}-[A-Za-z][\w-]*(?:\/[^/\n*`|<>\]\[()]+?)+\.md\b/g;

function kbLink(path: string, children: ElementContent[]): Element {
  const href = kiwiPageUrl(path);
  if (!href) return { type: "element", tagName: "span", properties: { className: ["oa-kb-link"] }, children };
  return {
    type: "element", tagName: "a",
    properties: { href, target: "_blank", rel: "noreferrer", className: ["oa-kb-link"], title: "Open in KiwiFS" },
    children,
  };
}

/** Split text nodes so KB page paths become links to the KiwiFS web UI (never inside links or code blocks). */
function linkifyKbPaths(parent: Root | Element) {
  const next: (RootContent | ElementContent)[] = [];
  for (const child of parent.children) {
    if (child.type === "element" && child.tagName === "code" && parent.type === "element" && parent.tagName !== "pre") {
      const text = textOf(child);
      if (new RegExp(`^${KB_PATH.source}$`).test(text.trim())) { next.push(kbLink(text.trim(), [child])); continue; }
    }
    if (child.type !== "text") { next.push(child); continue; }
    let last = 0;
    for (const match of child.value.matchAll(KB_PATH)) {
      if (match.index! > last) next.push({ type: "text", value: child.value.slice(last, match.index) });
      next.push(kbLink(match[0], [{ type: "text", value: match[0] }]));
      last = match.index! + match[0].length;
    }
    if (last === 0) next.push(child);
    else if (last < child.value.length) next.push({ type: "text", value: child.value.slice(last) });
  }
  parent.children = next as typeof parent.children;
}

export function rehypeOpsVisuals() {
  return (tree: Root) => {
    const visit = (parent: Root | Element) => {
      if (parent.type === "element" && (parent.tagName === "a" || parent.tagName === "pre")) return;
      linkifyKbPaths(parent);
      parent.children.forEach((child, index) => {
        if (child.type !== "element") return;
        if (child.tagName === "pre") {
          const language = fenceLanguage(child);
          if (language) {
            parent.children[index] = {
              type: "element",
              tagName: VISUAL_FENCES[language],
              properties: {},
              children: [{ type: "text", value: textOf(child) }],
            };
            return;
          }
        }
        visit(child);
      });
    };
    visit(tree);
  };
}

const REHYPE_PLUGINS = [...Object.values(defaultRehypePlugins), rehypeOpsVisuals];

function childText(children: ReactNode): string {
  if (typeof children === "string") return children;
  if (Array.isArray(children)) return children.map(childText).join("");
  return "";
}

const COMPONENTS = {
  img: ZoomImage,
  "oa-svg": ({ children }: { children?: ReactNode }) => <SvgSketch code={childText(children)} />,
  "oa-chart": ({ children }: { children?: ReactNode }) => <ChartFence code={childText(children)} />,
};

const MERMAID = {
  config: { theme: "dark" as const, securityLevel: "strict" as const, fontFamily: "Plus Jakarta Sans, sans-serif" },
};

export function AnswerMarkdown(
  props: ComponentProps<typeof CopilotChatAssistantMessage.MarkdownRenderer>,
) {
  const host = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const markdown = host.current?.firstElementChild;
    if (markdown instanceof HTMLElement) return observeAnswerBlocks(markdown);
  }, []);
  return (
    <div ref={host} className="answer-markdown">
      <CopilotChatAssistantMessage.MarkdownRenderer
        {...props}
        rehypePlugins={REHYPE_PLUGINS}
        // Streamdown's component map is keyed by tag name; the custom tags come from rehypeOpsVisuals.
        components={COMPONENTS as unknown as NonNullable<typeof props.components>}
        mermaid={MERMAID}
      />
    </div>
  );
}
