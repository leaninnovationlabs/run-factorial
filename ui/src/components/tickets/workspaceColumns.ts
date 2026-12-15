/** How the workspace shares its row out: Steps, the centre, the side panel, then the dock. */

export const STEPS_DEFAULT = 290;
export const STEPS_MIN = 220;
export const PANEL_DEFAULT = 320;
export const PANEL_MIN = 260;
export const CENTRE_MIN = 480;
export const STACK_AT = 900;

export function columnsFor(at: {
  windowWidth: number;
  navWidth: number;
  dockWidth: number;
  panelWanted: boolean;
  /** The toggle pressed while the panel did not fit: it then takes the dock's space (§5.10). */
  panelForced: boolean;
  stepsWidth: number;
  panelWidth: number;
}): {
  stacked: boolean;
  panelShown: boolean;
  /** A forced panel the row has no room for, drawn over the dock's column instead (§5.10). */
  overDock: boolean;
  stepsWidth: number;
  panelWidth: number;
} {
  if (at.windowWidth <= STACK_AT) {
    return {
      stacked: true,
      panelShown: at.panelWanted,
      overDock: false,
      stepsWidth: at.stepsWidth,
      panelWidth: at.panelWidth,
    };
  }
  const room = at.windowWidth - at.navWidth - at.dockWidth;
  const stepsWidth = Math.max(STEPS_MIN, Math.min(at.stepsWidth, room - CENTRE_MIN));
  const panelRoom = room - stepsWidth - CENTRE_MIN;
  const fits = panelRoom >= PANEL_MIN;
  const panelShown = at.panelWanted && (fits || at.panelForced);
  const panelWidth = Math.max(PANEL_MIN, Math.min(at.panelWidth, panelRoom));
  const overDock = panelShown && !fits && at.dockWidth > 0;
  return { stacked: false, panelShown, overDock, stepsWidth, panelWidth };
}
