import DOMPurify from "dompurify";

/** Attributes the diagram's own script reads; DOMPurify keeps `data-*`, this makes the intent explicit. */
const KEEP = ["data-node-id", "data-layer", "data-type", "data-edge-id", "data-from", "data-to", "data-kind", "data-group-id"];

/**
 * Sanitizes an SVG for inline display: scripts, event handlers, links and foreign content are
 * removed. The diagram comes from our own server, but it is still treated as untrusted markup.
 */
export function sanitizeSvg(svg: string): string {
  return DOMPurify.sanitize(svg, {
    USE_PROFILES: { svg: true },
    ADD_ATTR: KEEP,
    FORBID_TAGS: ["script", "foreignObject", "a", "image", "use", "style"],
    FORBID_ATTR: ["href", "xlink:href", "style"],
  });
}

/** The drawing's natural size from its viewBox, or null when it has none. */
export function svgSize(svg: string): { width: number; height: number } | null {
  const match = /viewBox="\s*[-\d.]+\s+[-\d.]+\s+([\d.]+)\s+([\d.]+)\s*"/.exec(svg);
  if (!match) return null;
  return { width: Number(match[1]), height: Number(match[2]) };
}
