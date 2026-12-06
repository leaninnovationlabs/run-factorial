// @vitest-environment happy-dom
import { afterEach, describe, expect, it } from "vitest";
import { type Mounted, mount } from "../../testDom";
import { DiffBlock } from "./DiffBlock";

let view: Mounted | null = null;
afterEach(async () => {
  await view?.unmount();
  view = null;
});

const DIFF = "--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n-old\n+new\n ctx";

describe("DiffBlock", () => {
  it("tints added, removed and hunk rows as GitHub does, keeping the prefixes in the text", async () => {
    view = await mount(<DiffBlock label="Change" text={DIFF} />);
    const pre = document.querySelector("figure > pre") as HTMLElement;
    expect(pre).not.toBeNull();
    const row = (kind: string) => pre.querySelector(`[data-diff="${kind}"]`) as HTMLElement;
    expect(row("add").className).toContain("bg-diff-added");
    expect(row("del").className).toContain("bg-diff-removed");
    expect(row("hunk").className).toContain("bg-diff-hunk");
    expect(row("hunk").className).toContain("text-subtle");
    expect(row("add").textContent?.startsWith("+")).toBe(true);
    expect(row("del").textContent?.startsWith("-")).toBe(true);
    expect(pre.querySelector("[data-diff] span")).toBeNull();
    expect(pre.querySelectorAll("[data-diff]").length).toBe(6);
    expect(pre.textContent).toBe(DIFF);
  });

  it("keeps each line break inside its line, so no blank line shows between block rows", async () => {
    view = await mount(<DiffBlock label="Change" text={DIFF} />);
    const wrapper = document.querySelector("pre > span") as HTMLElement;
    const loose = [...wrapper.childNodes].filter((node) => node.nodeType === Node.TEXT_NODE);
    expect(loose).toEqual([]);
    const rows = [...document.querySelectorAll("[data-diff]")];
    expect(rows.map((row) => row.textContent?.endsWith("\n"))).toEqual([
      true,
      true,
      true,
      true,
      true,
      false,
    ]);
  });

  it("falls back to a plain code block for text that is not a diff", async () => {
    view = await mount(<DiffBlock label="Note" text="lanes: 2" />);
    expect(document.querySelector("[data-diff]")).toBeNull();
    expect(document.querySelector("pre")?.textContent).toBe("lanes: 2");
  });

  it("offers a copy button unless told not to", async () => {
    view = await mount(<DiffBlock label="Change" text={DIFF} />);
    expect(document.querySelector("button")).not.toBeNull();
    await view.unmount();
    view = await mount(<DiffBlock label="Change" text={DIFF} isCopyable={false} />);
    expect(document.querySelector("button")).toBeNull();
  });
});
