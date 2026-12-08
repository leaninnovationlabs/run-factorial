// @vitest-environment happy-dom
/**
 * The Edit / Changes toggle: Changes draws the draft against its original as a diff, and Edit
 * brings the editor back.
 */

import { afterEach, describe, expect, it } from "vitest";
import { click, type Mounted, mount } from "../../../testDom";
import { ConfigFilePane } from "./FilePane";

let view: Mounted | null = null;
afterEach(async () => {
  await view?.unmount();
  view = null;
});

const button = (name: string) =>
  [...document.querySelectorAll("button")].find((b) => b.textContent === name);

describe("ConfigFilePane changes toggle", () => {
  it("draws the draft as added and removed rows", async () => {
    view = await mount(
      <ConfigFilePane
        file={{ path: ".factorial/agents/a/instructions.md" }}
        body={"one\nTWO\n"}
        original={"one\ntwo\n"}
        stale={false}
        onChange={() => {}}
      />,
    );
    expect(document.querySelector("[data-diff]")).toBeNull();
    await click(button("Changes"));
    expect(document.querySelector('[data-diff="del"]')?.textContent).toBe("-two\n");
    expect(document.querySelector('[data-diff="add"]')?.textContent).toBe("+TWO");
    await click(button("Edit"));
    expect(document.querySelector("[data-diff]")).toBeNull();
  });

  it("offers no toggle when nothing changed", async () => {
    view = await mount(
      <ConfigFilePane file={{ path: "x" }} body="same" original="same" stale={false} />,
    );
    expect(button("Changes")).toBeUndefined();
  });
});
