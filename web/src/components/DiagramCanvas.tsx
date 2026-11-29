import { useEffect, useMemo, useRef } from "react";

import type { Layer } from "@/api/diagram";
import { sanitizeSvg, svgSize } from "@/lib/svg";
import { cn } from "@/lib/utils";

interface DiagramCanvasProps {
  /** The SVG text from the preview endpoint. */
  svg: string;
  /** 1 is the drawing's natural size. Omitted: the drawing fills the width it is given. */
  zoom?: number;
  /** Nodes outside this layer are dimmed. */
  layer?: Layer | "all";
  selected?: string | null;
  /** Called with a node id when a node is clicked or activated by keyboard; null for the background. */
  onSelect?: (id: string | null) => void;
  className?: string;
  label?: string;
}

/**
 * The server-drawn SVG, sanitized and inlined so each node (`data-node-id`, `data-layer`) can be
 * selected and filtered. Nodes become focusable buttons for keyboard users. Read-only: nothing
 * here edits the drawing.
 */
export function DiagramCanvas({
  svg,
  zoom,
  layer = "all",
  selected = null,
  onSelect,
  className,
  label = "Architecture diagram",
}: DiagramCanvasProps) {
  const root = useRef<HTMLDivElement | null>(null);
  const html = useMemo(() => sanitizeSvg(svg), [svg]);
  const size = useMemo(() => svgSize(svg), [svg]);

  // Make every node reachable and named, once per drawing.
  useEffect(() => {
    root.current?.querySelectorAll("[data-node-id]").forEach((node) => {
      node.setAttribute("tabindex", "0");
      node.setAttribute("role", "button");
      const name = node.querySelector("title")?.textContent ?? node.getAttribute("data-node-id");
      node.setAttribute("aria-label", name ?? "Component");
      (node as SVGElement).style.cursor = "pointer";
    });
  }, [html]);

  // Dim other layers; mark the selected node.
  useEffect(() => {
    root.current?.querySelectorAll("[data-node-id]").forEach((node) => {
      const out = layer !== "all" && node.getAttribute("data-layer") !== layer;
      node.setAttribute("opacity", out ? "0.2" : "1");
      const isSelected = node.getAttribute("data-node-id") === selected;
      node.setAttribute("aria-pressed", String(isSelected));
      node.querySelector("rect")?.setAttribute("stroke", isSelected ? "#0f766e" : "none");
      node.querySelector("rect")?.setAttribute("stroke-width", isSelected ? "4" : "0");
    });
  }, [html, layer, selected]);

  const pick = (target: EventTarget | null): string | null =>
    (target as Element | null)?.closest?.("[data-node-id]")?.getAttribute("data-node-id") ?? null;

  return (
    <div
      ref={root}
      role="group"
      aria-label={label}
      className={cn("overflow-auto rounded-lg border bg-white", className)}
      onClick={(e) => onSelect?.(pick(e.target))}
      onKeyDown={(e) => {
        if (e.key !== "Enter" && e.key !== " ") return;
        const id = pick(e.target);
        if (id === null) return;
        e.preventDefault();
        onSelect?.(id);
      }}
    >
      <div
        // The width scales the whole drawing: the SVG fills it and keeps its aspect ratio.
        style={size && zoom !== undefined ? { width: size.width * zoom } : undefined}
        className="[&>svg]:h-auto [&>svg]:w-full"
        dangerouslySetInnerHTML={{ __html: html }}
      />
    </div>
  );
}
