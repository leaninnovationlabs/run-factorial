import { renderToString } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { StatTile } from "./StatTile";

const tile = (html: string) => html.match(/<div data-stat="true"[^>]*>/)?.[0] ?? "";
const figure = (html: string) => html.match(/<span data-stat-value="true"[^>]*>[^<]*/)?.[0] ?? "";

describe("StatTile", () => {
  it("is a surface of its own, with the figure at headline size", () => {
    const html = renderToString(<StatTile label="Spend" value="$66.17" caption="17 tickets" />);
    expect(tile(html)).toContain("border");
    expect(tile(html)).toContain("bg-surface");
    expect(figure(html)).toContain("text-metric-md");
    expect(html).toContain("17 tickets");
  });

  it("has no surface when compact, for a tile that sits inside a card", () => {
    const html = renderToString(
      <StatTile spacing="compact" label="Spend" value="$66.17" caption="17 tickets" />,
    );
    expect(tile(html)).not.toContain("border");
    expect(tile(html)).not.toContain("bg-surface");
    expect(tile(html)).not.toContain("px-4");
    expect(figure(html)).toContain("text-metric-sm");
    expect(figure(html)).not.toContain("text-metric-md");
    expect(html).toContain("Spend");
    expect(html).toContain("17 tickets");
  });

  it("writes a dash for no value, never a zero", () => {
    expect(figure(renderToString(<StatTile label="Spend" value={null} />))).toMatch(/>-$/);
    expect(
      figure(renderToString(<StatTile spacing="compact" label="Spend" value={null} />)),
    ).toMatch(/>-$/);
  });

  it("holds the figure's place, and the caption's line, while it loads", () => {
    const html = renderToString(
      <StatTile spacing="compact" label="Spend" value="$66.17" caption="17 tickets" isLoading />,
    );
    expect(html).not.toContain("$66.17");
    expect(html).not.toContain("17 tickets");
    expect(html).toContain("animate-pulse");
    expect(html).toContain("data-stat-caption");
  });
});
