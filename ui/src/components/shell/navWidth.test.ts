/** The nav's width rules: a drag snaps to the rail, stays in range, and a saved width is never trusted. */

import { describe, expect, test } from "vitest";
import { NAV_DEFAULT, parseNavWidth, resolveNavDrag } from "./navWidth";

describe("dragging the nav's edge", () => {
  test("under the snap point it is the rail", () => {
    expect(resolveNavDrag(100, 1600, 400)).toEqual({ width: 56, rail: true });
  });

  test("it stops at the widest, and at what leaves the page its minimum beside the column", () => {
    expect(resolveNavDrag(500, 1600, 400)).toEqual({ width: 320, rail: false });
    expect(resolveNavDrag(300, 1200, 400)).toEqual({ width: 180, rail: false });
  });
});

describe("the saved width", () => {
  test("junk is the default", () => {
    expect(parseNavWidth("abc")).toBe(NAV_DEFAULT);
    expect(parseNavWidth(null)).toBe(NAV_DEFAULT);
    expect(parseNavWidth("")).toBe(NAV_DEFAULT);
    expect(parseNavWidth("  ")).toBe(NAV_DEFAULT);
  });

  test("a saved width is brought into range", () => {
    expect(parseNavWidth("250.4")).toBe(250);
    expect(parseNavWidth("10")).toBe(180);
    expect(parseNavWidth("9000")).toBe(320);
  });
});
