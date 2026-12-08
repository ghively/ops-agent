"use client";

import { useEffect, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { Icon } from "@/components/icons";

/** Click (or Enter) to open the child full screen; Escape or a click closes it. */
export function Zoomable({ label, children, zoomed }: { label: string; children: ReactNode; zoomed?: ReactNode }) {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && setOpen(false);
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);
  return (
    <>
      <button type="button" className="oa-zoomable" onClick={() => setOpen(true)} aria-label={`Zoom: ${label}`} title="Click to zoom">
        {children}
      </button>
      {open && typeof document !== "undefined" && createPortal(
        <div className="oa-lightbox" role="dialog" aria-modal="true" aria-label={label} onClick={() => setOpen(false)}>
          <button type="button" className="oa-lightbox__close" aria-label="Close" onClick={() => setOpen(false)}>
            <Icon name="x" size={18} />
          </button>
          <div className="oa-lightbox__body">{zoomed ?? children}</div>
        </div>,
        document.body,
      )}
    </>
  );
}

/** Markdown images (http(s) or data: PNG/SVG URLs) inline, with click-to-zoom. */
export function ZoomImage({ src, alt }: { src?: string | Blob; alt?: string }) {
  if (typeof src !== "string" || !src) return null;
  const label = alt || "Image";
  return (
    <span className="oa-figure">
      <Zoomable label={label}>
        {/* eslint-disable-next-line @next/next/no-img-element */}
        <img src={src} alt={label} loading="lazy" />
      </Zoomable>
      {alt ? <span className="oa-figure__caption">{alt}</span> : null}
    </span>
  );
}
