/** The nav's width: what a drag may make it, and how a saved width is read back. */

import { PAGE_MIN } from "../assistant/frames";

export const NAV_MIN = 180;
export const NAV_MAX = 320;
export const NAV_DEFAULT = 224;
export const NAV_RAIL = 56;
/** A drag that ends under this width collapses the nav to its rail. */
const NAV_SNAP = 120;

export const NAV_WIDTH_KEY = "sf-ui:nav-width";

/** The nav's width for a drag to `raw`, kept clear of the column and the page's minimum. */
export function resolveNavDrag(
  raw: number,
  windowWidth: number,
  dockWidth: number,
): { width: number; rail: boolean } {
  if (raw < NAV_SNAP) return { width: NAV_RAIL, rail: true };
  const high = Math.min(NAV_MAX, windowWidth - dockWidth - PAGE_MIN);
  return { width: Math.round(Math.max(NAV_MIN, Math.min(high, raw))), rail: false };
}

export function parseNavWidth(stored: string | null): number {
  const read = stored === null || stored.trim() === "" ? Number.NaN : Number(stored);
  if (!Number.isFinite(read)) return NAV_DEFAULT;
  return Math.round(Math.max(NAV_MIN, Math.min(NAV_MAX, read)));
}
