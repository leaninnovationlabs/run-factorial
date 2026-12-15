/** The frames' sizes and the reader's saved choices: kept inside the window, and never trusted. */

import { describe, expect, test } from "vitest";
import {
  clampDock,
  clampMini,
  DEFAULT_FRAME_PREFS,
  dockFits,
  dockMax,
  MINI_MIN,
  parseFramePrefs,
  placeFrame,
  presetOf,
} from "./frames";

const WINDOW = { width: 1024, height: 768 };

describe("the small window's size", () => {
  test("a size larger than the window is brought inside it, less the margin", () => {
    expect(clampMini({ width: 5000, height: 5000 }, WINDOW)).toEqual({ width: 992, height: 736 });
  });

  test("a size under the smallest is the smallest", () => {
    expect(clampMini({ width: 10, height: 10 }, WINDOW)).toEqual(MINI_MIN);
  });

  test("a size that fits is kept", () => {
    expect(clampMini({ width: 448, height: 576 }, WINDOW)).toEqual({ width: 448, height: 576 });
  });

  test("a preset is known by its size, and a dragged size is none of them", () => {
    expect(presetOf({ width: 384, height: 480 })).toBe("medium");
    expect(presetOf({ width: 400, height: 480 })).toBeNull();
  });

  test("the docked width stays between its limits", () => {
    expect(clampDock(100, 1440, 224)).toBe(320);
    expect(clampDock(9000, 1440, 224)).toBe(576);
    expect(clampDock(410.4, 1440, 224)).toBe(410);
  });

  test("the column leaves the page half the window or 640 px, and never drops under its minimum", () => {
    expect(dockMax(1440, 224)).toBe(576);
    expect(dockMax(2000, 224)).toBe(1000);
    expect(dockMax(1100, 224)).toBe(320);
  });

  test("the column fits from 1280 px, if the page keeps its minimum beside it", () => {
    expect(dockFits(1279, 224)).toBe(false);
    expect(dockFits(1280, 224)).toBe(true);
    expect(dockFits(1280, 320)).toBe(true);
  });
});

describe("the reader's saved choices", () => {
  test("nothing saved is the defaults: a medium window, small text", () => {
    expect(parseFramePrefs(null)).toEqual(DEFAULT_FRAME_PREFS);
    expect(DEFAULT_FRAME_PREFS).toEqual({
      mini: { width: 384, height: 480 },
      dock: 400,
      text: "small",
      closed: false,
      chose: null,
    });
  });

  test("junk is the defaults", () => {
    expect(parseFramePrefs("{not json")).toEqual(DEFAULT_FRAME_PREFS);
    expect(parseFramePrefs('"a string"')).toEqual(DEFAULT_FRAME_PREFS);
    expect(parseFramePrefs("null")).toEqual(DEFAULT_FRAME_PREFS);
  });

  test("each choice is checked on its own, so one bad value does not lose the rest", () => {
    // `side` is a choice an earlier build kept: it is read past, not kept.
    const stored = JSON.stringify({
      side: "dock",
      mini: { width: "wide", height: 300 },
      dock: 520,
      text: "huge",
    });
    expect(parseFramePrefs(stored)).toEqual({ ...DEFAULT_FRAME_PREFS, dock: 520 });
  });

  test("a saved size out of range is brought into range", () => {
    const stored = JSON.stringify({ mini: { width: 20, height: 99999 }, dock: 5 });
    expect(parseFramePrefs(stored)).toEqual({
      ...DEFAULT_FRAME_PREFS,
      mini: { width: MINI_MIN.width, height: 99999 },
      dock: 320,
    });
  });

  test("a saved width is held to the window only where the window is known", () => {
    expect(parseFramePrefs(JSON.stringify({ dock: 9000 })).dock).toBe(9000);
  });
});

describe("the reader's frame choices", () => {
  test("closed and chose are read back, and anything else is the default", () => {
    expect(parseFramePrefs(JSON.stringify({ closed: true, chose: "dock" }))).toMatchObject({
      closed: true,
      chose: "dock",
    });
    expect(parseFramePrefs(JSON.stringify({ closed: "yes", chose: "drawer" }))).toMatchObject({
      closed: false,
      chose: null,
    });
  });
});

describe("the frame the conversation is in", () => {
  const at = {
    held: "closed" as const,
    inProject: true,
    canAsk: true,
    closed: false,
    chose: null,
    fits: true,
    phone: false,
    onOwnPage: false,
  };

  test("docks by default in a project where the column fits", () => {
    expect(placeFrame(at)).toBe("dock");
  });

  test("stays closed once the reader closed it, and outside a project", () => {
    expect(placeFrame({ ...at, closed: true })).toBe("closed");
    expect(placeFrame({ ...at, inProject: false })).toBe("closed");
  });

  test("a default dock that cannot fit closes; one chosen or opened floats", () => {
    expect(placeFrame({ ...at, fits: false })).toBe("closed");
    // Opened from the nav after a Close: the reader asked for it, so it must not vanish.
    expect(placeFrame({ ...at, held: "dock", closed: true, fits: false })).toBe("mini");
    expect(placeFrame({ ...at, held: "dock", chose: "dock", fits: false })).toBe("mini");
  });

  test("no dock by default for a reader who may not use the assistant", () => {
    expect(placeFrame({ ...at, canAsk: false })).toBe("closed");
  });

  test("a reader who last chose the window gets the window back in a project", () => {
    expect(placeFrame({ ...at, chose: "mini" })).toBe("mini");
    expect(placeFrame({ ...at, chose: "mini", closed: true })).toBe("closed");
  });

  test("nothing beside the page on a phone or on the assistant's page; the Drawer stays", () => {
    expect(placeFrame({ ...at, phone: true })).toBe("closed");
    expect(placeFrame({ ...at, held: "mini", onOwnPage: true })).toBe("closed");
    expect(placeFrame({ ...at, held: "drawer", phone: true })).toBe("drawer");
  });
});
