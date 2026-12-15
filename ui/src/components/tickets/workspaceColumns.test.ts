import { describe, expect, it } from "vitest";
import { columnsFor } from "./workspaceColumns";

describe("columnsFor", () => {
  it("hides the panel when the dock leaves the centre too little room, and shows it when forced", () => {
    const base = {
      windowWidth: 1440,
      navWidth: 240,
      dockWidth: 400,
      stepsWidth: 290,
      panelWidth: 320,
      panelWanted: true,
    };
    expect(columnsFor({ ...base, panelForced: false }).panelShown).toBe(false);
    expect(columnsFor({ ...base, panelForced: true }).panelShown).toBe(true);
    expect(columnsFor({ ...base, windowWidth: 900, panelForced: false }).stacked).toBe(true);
  });
});
