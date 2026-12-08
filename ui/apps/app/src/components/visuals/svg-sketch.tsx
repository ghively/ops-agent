"use client";

import DOMPurify from "dompurify";
import { useMemo } from "react";
import { Zoomable } from "./zoom";

type Box = [number, number, number, number];

/**
 * Sanitise a model-drawn SVG: DOMPurify's SVG profile (no scripts, no event handlers), plus no
 * foreignObject/style/animation tags and no links except in-document "#id" references. The result is
 * then shown through an <img> data URL, so even a sanitiser miss cannot run script, load anything
 * external or restyle the page. The output is re-serialised as XML (SVG namespace, no HTML entities) and
 * always carries a viewBox plus absolute width/height (see fitSvg), so the <img> has an intrinsic size.
 */
export function sanitizeSvg(raw: string): string | null {
  if (typeof window === "undefined") return null;
  const start = raw.indexOf("<svg");
  const end = raw.lastIndexOf("</svg>");
  if (start < 0 || end < start) return null;
  const purifier = DOMPurify(window);
  purifier.addHook("uponSanitizeAttribute", (_node, data) => {
    const name = data.attrName.toLowerCase();
    if ((name === "href" || name === "xlink:href") && !data.attrValue.trim().startsWith("#")) data.keepAttr = false;
    if (name === "style" && /url\s*\(|@import|expression/i.test(data.attrValue)) data.keepAttr = false;
  });
  const clean = purifier.sanitize(raw.slice(start, end + 6), {
    USE_PROFILES: { svg: true, svgFilters: true },
    FORBID_TAGS: ["foreignObject", "script", "style", "a", "animate", "set", "animateMotion", "animateTransform", "image", "use"],
    FORBID_ATTR: ["onload", "onclick", "onerror", "onmouseover"],
  });
  if (!clean || !clean.includes("<svg")) return null;
  // Inert parse (DOMParser documents never run script or load resources), then size and re-serialise as XML.
  const svg = new window.DOMParser().parseFromString(clean, "text/html").querySelector("svg");
  if (!svg) return null;
  fitSvg(svg);
  return new window.XMLSerializer().serializeToString(svg);
}

/** An absolute length (unitless or px) or null for %, em, auto, missing. */
function absLength(value: string | null): number | null {
  const m = /^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?)\s*(px)?\s*$/i.exec(value ?? "");
  const n = m ? parseFloat(m[1]) : NaN;
  return Number.isFinite(n) && n > 0 ? n : null;
}

function parseViewBox(value: string | null): Box | null {
  const parts = (value ?? "").trim().split(/[\s,]+/).map(Number);
  if (parts.length !== 4 || parts.some((n) => !Number.isFinite(n)) || parts[2] <= 0 || parts[3] <= 0) return null;
  return parts as Box;
}

const NUM = /[-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?/gi;
const nums = (s: string | null) => (s ?? "").match(NUM)?.map(Number) ?? [];
const ARGS: Record<string, number> = { M: 2, L: 2, T: 2, H: 1, V: 1, C: 6, S: 4, Q: 4, A: 7 };

/** Absolute points a path's d string visits (control points included; good enough for a bounding box). */
function pathPoints(d: string): [number, number][] {
  const out: [number, number][] = [];
  let x = 0, y = 0, sx = 0, sy = 0;
  for (const [, cmd, args] of d.matchAll(/([MmLlHhVvCcSsQqTtAaZz])([^MmLlHhVvCcSsQqTtAaZz]*)/g)) {
    const C = cmd.toUpperCase();
    if (C === "Z") { x = sx; y = sy; continue; }
    const rel = cmd !== C;
    const a = nums(args);
    const step = ARGS[C] ?? 2;
    for (let i = 0; i + step <= a.length; i += step) {
      const g = a.slice(i, i + step);
      const bx = rel ? x : 0, by = rel ? y : 0;
      if (C === "H") x = bx + g[0];
      else if (C === "V") y = by + g[0];
      else if (C === "A") { x = bx + g[5]; y = by + g[6]; }
      else {
        for (let j = 0; j + 2 < g.length; j += 2) out.push([bx + g[j], by + g[j + 1]]);
        x = bx + g[g.length - 2]; y = by + g[g.length - 1];
      }
      out.push([x, y]);
      if (C === "M" && i === 0) { sx = x; sy = y; }
    }
  }
  return out;
}

/** Sum of translate() offsets on the element and its ancestors below the root (other transforms ignored). */
function offset(el: Element, root: Element): [number, number] {
  let dx = 0, dy = 0;
  for (let node: Element | null = el; node && node !== root; node = node.parentElement) {
    for (const [, args] of (node.getAttribute("transform") ?? "").matchAll(/translate\s*\(([^)]*)\)/g)) {
      const [tx = 0, ty = 0] = nums(args);
      dx += tx; dy += ty;
    }
  }
  return [dx, dy];
}

/**
 * Bounding box of the drawing, read from element geometry. No layout is needed, so it works in jsdom and
 * never mounts untrusted markup into the live page (getBBox would). Null when nothing measurable is found.
 */
export function geometryBox(root: Element): Box | null {
  const xs: number[] = [], ys: number[] = [];
  for (const el of Array.from(root.querySelectorAll("*"))) {
    const n = (k: string) => parseFloat(el.getAttribute(k) ?? "");
    const has = (k: string) => Number.isFinite(n(k));
    const [dx, dy] = offset(el, root);
    const add = (x: number, y: number, pad = 0) => {
      if (!Number.isFinite(x) || !Number.isFinite(y)) return;
      xs.push(x + dx - pad, x + dx + pad);
      ys.push(y + dy - pad, y + dy + pad);
    };
    const stroke = Math.max(0, n("stroke-width") || 0) / 2;
    switch (el.tagName.toLowerCase()) {
      case "rect":
        add(n("x") || 0, n("y") || 0, stroke);
        if (has("width") && has("height")) add((n("x") || 0) + n("width"), (n("y") || 0) + n("height"), stroke);
        break;
      case "circle":
        add(n("cx") || 0, n("cy") || 0, (n("r") || 0) + stroke);
        break;
      case "ellipse": {
        const cx = n("cx") || 0, cy = n("cy") || 0, rx = n("rx") || 0, ry = n("ry") || 0;
        add(cx - rx, cy - ry, stroke);
        add(cx + rx, cy + ry, stroke);
        break;
      }
      case "line":
        add(n("x1") || 0, n("y1") || 0, stroke);
        add(n("x2") || 0, n("y2") || 0, stroke);
        break;
      case "polyline":
      case "polygon": {
        const p = nums(el.getAttribute("points"));
        for (let i = 0; i + 1 < p.length; i += 2) add(p[i], p[i + 1], stroke);
        break;
      }
      case "path":
        for (const [x, y] of pathPoints(el.getAttribute("d") ?? "")) add(x, y, stroke);
        break;
      case "text":
      case "tspan": {
        if (!has("x") && !has("y")) break;
        const size = n("font-size") || 14;
        const x = n("x") || 0, y = n("y") || 0;
        const width = (el.textContent ?? "").length * size * 0.6;
        const anchor = el.getAttribute("text-anchor");
        const left = anchor === "middle" ? x - width / 2 : anchor === "end" ? x - width : x;
        add(left, y - size);
        add(left + width, y + size * 0.3);
        break;
      }
    }
  }
  if (!xs.length) return null;
  const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
  const w = maxX - minX, h = maxY - minY;
  if (!(w > 0) || !(h > 0)) return null;
  const pad = Math.max(4, Math.max(w, h) * 0.03);
  const r = (v: number) => Math.round(v * 100) / 100;
  return [r(minX - pad), r(minY - pad), r(w + 2 * pad), r(h + 2 * pad)];
}

/**
 * Give the <svg> a viewBox (kept if valid; else from absolute width/height; else from its geometry) and
 * absolute width/height matching it. Without an intrinsic width an <img> of the SVG collapses to a thin
 * empty strip inside the shrink-to-fit sketch frame (viewBox-only or percentage-sized sketches).
 */
export function fitSvg(svg: Element): void {
  let w = absLength(svg.getAttribute("width"));
  let h = absLength(svg.getAttribute("height"));
  const box: Box =
    parseViewBox(svg.getAttribute("viewBox")) ?? (w && h ? [0, 0, w, h] : geometryBox(svg) ?? [0, 0, 300, 150]);
  svg.setAttribute("viewBox", box.join(" "));
  const ratio = box[3] / box[2];
  if (w && !h) h = w * ratio;
  else if (h && !w) w = h / ratio;
  else if (!w || !h) { w = box[2]; h = box[3]; }
  svg.setAttribute("width", String(Math.round(w * 100) / 100));
  svg.setAttribute("height", String(Math.round(h * 100) / 100));
  if (!svg.hasAttribute("preserveAspectRatio")) svg.setAttribute("preserveAspectRatio", "xMidYMid meet");
}

export function svgDataUrl(svg: string): string {
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}

/** A ```svg fence from the model, drawn inline after sanitising, with click-to-zoom. */
export function SvgSketch({ code }: { code: string }) {
  const svg = useMemo(() => sanitizeSvg(code), [code]);
  if (!code.includes("</svg>")) return <div className="oa-visual oa-visual--pending">Drawing…</div>;
  if (!svg) return <div className="oa-visual oa-visual--error">This sketch could not be drawn safely.</div>;
  const src = svgDataUrl(svg);
  return (
    <figure className="oa-visual oa-visual--svg" data-testid="oa-svg">
      <Zoomable label="Sketch">
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={src} alt="Sketch drawn by the agent" />
      </Zoomable>
    </figure>
  );
}
