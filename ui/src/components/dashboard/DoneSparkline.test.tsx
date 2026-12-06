import { renderToString } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { DoneSparkline } from "./DoneSparkline";

const WEEKS = [
  { week_start: "2026-08-31", done: 2 },
  { week_start: "2026-09-07", done: 4 },
  { week_start: "2026-09-14", done: 1 },
];

describe("DoneSparkline", () => {
  it("says every week's count in words, because a bar says none", () => {
    const html = renderToString(<DoneSparkline weeks={WEEKS} />);
    expect(html).toContain('role="img"');
    expect(html).toContain("Done by week: Aug 31 2, Sep 7 4, Sep 14 1");
  });

  it("draws each bar as a share of the busiest week, and fades the week not over yet", () => {
    const html = renderToString(<DoneSparkline weeks={WEEKS} />);
    const bars = [...html.matchAll(/<span style="height:([\d.]+)%[^"]*" class="([^"]*)"/g)];
    expect(bars.map((bar) => bar[1])).toEqual(["50", "100", "25"]);
    expect(bars.map((bar) => (bar[2] ?? "").includes("opacity-disabled"))).toEqual([
      false,
      false,
      true,
    ]);
  });

  it("is a tile's size by default and a row's when asked", () => {
    expect(renderToString(<DoneSparkline weeks={WEEKS} />)).toContain("w-20");
    const row = renderToString(<DoneSparkline weeks={WEEKS} size="row" />);
    expect(row).toContain("w-12");
    expect(row).not.toContain("w-20");
  });

  it("draws nothing for a single week, which is no trend", () => {
    expect(renderToString(<DoneSparkline weeks={WEEKS.slice(0, 1)} />)).toBe("");
  });
});
