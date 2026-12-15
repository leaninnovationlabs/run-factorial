/**
 * The widths the shell's row is shared out by: the navigation's, the docked assistant's, and the
 * window's. The navigation's limit depends on the column's width and the column's on the
 * navigation's, so each reads the other here instead of from its own props.
 *
 * `navWidth` is the rail's in compact mode, and 0 where the navigation is over the page or away.
 * `dockWidth` is 0 while no column is shown: the column reports its width through
 * `setDockShown`, and `setDockShown(0)` when it leaves.
 */

import { createContext, type ReactNode, useContext, useEffect, useMemo, useState } from "react";
import { usePersistentState } from "../../storage";
import { PANEL_DEFAULT, STEPS_DEFAULT } from "../tickets/workspaceColumns";
import { NAV_DEFAULT, NAV_RAIL, NAV_WIDTH_KEY, parseNavWidth, resolveNavDrag } from "./navWidth";
import type { SideNavMode } from "./SideNav";

export type LayoutWidths = {
  navWidth: number;
  /** The navigation's width as the reader chose it, before the column narrows it: what decides
   *  whether the column fits, so the two widths do not feed each other. */
  navWanted: number;
  dockWidth: number;
  windowWidth: number;
  setDockShown: (width: number | 0) => void;
  /** The width the reader chose for the full navigation, which a narrow window may show less of. */
  setNavChosen: (width: number) => void;
  /** The ticket workspace's Steps column and side panel, as the reader last sized them. */
  stepsWidth: number;
  panelWidth: number;
  setStepsWidth: (width: number) => void;
  setPanelWidth: (width: number) => void;
};

export const STEPS_WIDTH_KEY = "sf-ui:ticket-steps-width";
export const PANEL_WIDTH_KEY = "sf-ui:ticket-panel-width";

const widthOr = (fallback: number) => (stored: string | null) => {
  const width = Number(stored);
  return stored !== null && Number.isFinite(width) && width > 0 ? width : fallback;
};
const parseStepsWidth = widthOr(STEPS_DEFAULT);
const parsePanelWidth = widthOr(PANEL_DEFAULT);

const LayoutContext = createContext<LayoutWidths | null>(null);

const serializeWidth = (width: number) => String(width);

// Server-side rendering has no window; the widest a laptop is drawn at stands in.
const currentWindowWidth = () => (typeof window === "undefined" ? 1440 : window.innerWidth);

export function LayoutWidthsProvider({
  mode,
  children,
}: {
  mode: SideNavMode;
  children: ReactNode;
}) {
  const [chosen, setNavChosen] = usePersistentState(NAV_WIDTH_KEY, parseNavWidth, serializeWidth);
  const [dockWidth, setDockShown] = useState(0);
  const [stepsWidth, setStepsWidth] = usePersistentState(
    STEPS_WIDTH_KEY,
    parseStepsWidth,
    serializeWidth,
  );
  const [panelWidth, setPanelWidth] = usePersistentState(
    PANEL_WIDTH_KEY,
    parsePanelWidth,
    serializeWidth,
  );
  const [windowWidth, setWindowWidth] = useState(currentWindowWidth);
  useEffect(() => {
    const follow = () => setWindowWidth(currentWindowWidth());
    window.addEventListener("resize", follow);
    return () => window.removeEventListener("resize", follow);
  }, []);
  const navWidth =
    mode === "full"
      ? resolveNavDrag(chosen, windowWidth, dockWidth).width
      : mode === "compact"
        ? NAV_RAIL
        : 0;
  const navWanted =
    mode === "full"
      ? resolveNavDrag(chosen, windowWidth, 0).width
      : mode === "compact"
        ? NAV_RAIL
        : 0;
  const value = useMemo(
    () => ({
      navWidth,
      navWanted,
      dockWidth,
      windowWidth,
      setDockShown,
      setNavChosen,
      stepsWidth,
      panelWidth,
      setStepsWidth,
      setPanelWidth,
    }),
    [
      navWidth,
      navWanted,
      dockWidth,
      windowWidth,
      setNavChosen,
      stepsWidth,
      panelWidth,
      setStepsWidth,
      setPanelWidth,
    ],
  );
  return <LayoutContext.Provider value={value}>{children}</LayoutContext.Provider>;
}

const nothing = () => {};

/** Outside a provider — a column or navigation drawn alone — the navigation is at its default. */
export function useLayoutWidths(): LayoutWidths {
  return (
    useContext(LayoutContext) ?? {
      navWidth: NAV_DEFAULT,
      navWanted: NAV_DEFAULT,
      dockWidth: 0,
      windowWidth: currentWindowWidth(),
      setDockShown: nothing,
      setNavChosen: nothing,
      stepsWidth: STEPS_DEFAULT,
      panelWidth: PANEL_DEFAULT,
      setStepsWidth: nothing,
      setPanelWidth: nothing,
    }
  );
}
