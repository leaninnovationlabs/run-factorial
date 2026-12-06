// @vitest-environment happy-dom
import { afterEach, describe, expect, it } from "vitest";
import { byText, click, type Mounted, mount } from "../testDom";
import { LayoutToggle, useLayout } from "./LayoutToggle";

const KEY = "sf-ui:test-layout";

let view: Mounted | null = null;
afterEach(async () => {
  await view?.unmount();
  view = null;
  window.localStorage.clear();
});

function Page() {
  const [layout, setLayout] = useLayout(KEY);
  return (
    <>
      <LayoutToggle value={layout} onChange={setLayout} />
      <output>{layout}</output>
    </>
  );
}

const shown = (root: HTMLElement) => root.querySelector("output")?.textContent;
const pressed = (root: HTMLElement) =>
  root.querySelector('[role="group"][aria-label="Layout"] [aria-pressed="true"]')?.textContent;

describe("the layout toggle", () => {
  it("draws cards until the reader chooses otherwise", async () => {
    view = await mount(<Page />);
    expect(shown(view.container)).toBe("cards");
    expect(pressed(view.container)).toBe("Cards");
  });

  it("keeps the reader's choice in the browser, so the next visit opens on it", async () => {
    view = await mount(<Page />);
    await click(byText(view.container, "button", "List"));
    expect(shown(view.container)).toBe("list");
    expect(window.localStorage.getItem(KEY)).toBe("list");
    await view.unmount();
    view = await mount(<Page />);
    expect(shown(view.container)).toBe("list");
    expect(pressed(view.container)).toBe("List");
  });

  it("opens on cards when what was stored is not a layout", async () => {
    window.localStorage.setItem(KEY, "table");
    view = await mount(<Page />);
    expect(shown(view.container)).toBe("cards");
  });
});
