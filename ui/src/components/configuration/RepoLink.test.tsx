// @vitest-environment happy-dom
/**
 * A project's repository as a link: its name in full where there is room, and its host's mark
 * where there is not, so a reader still knows where the link goes.
 */

import { afterEach, describe, expect, it } from "vitest";
import { type ForgeHost, forgeHost } from "../../forge";
import { type Mounted, mount } from "../../testDom";
import { RepoLink } from "./RepoLink";

let view: Mounted | null = null;
afterEach(async () => {
  await view?.unmount();
  view = null;
});

async function link(props: { forge?: ForgeHost; size?: "sm" | "md" }) {
  view = await mount(<RepoLink repo="acme/shop" forge={forgeHost(null, {})} {...props} />);
  const anchor = view.container.querySelector("a");
  if (!anchor) throw new Error("no link");
  return anchor;
}

const glyph = (anchor: HTMLElement) =>
  anchor.querySelector("[data-glyph]")?.getAttribute("data-glyph");

describe("RepoLink", () => {
  it("writes the repository's name where there is room", async () => {
    const anchor = await link({});
    expect(anchor.href).toBe("https://github.com/acme/shop");
    expect(anchor.textContent).toContain("acme/shop");
  });

  it("draws GitHub's mark for a small link to GitHub, named for the repository", async () => {
    const anchor = await link({ size: "sm" });
    expect(anchor.href).toBe("https://github.com/acme/shop");
    expect(anchor.getAttribute("aria-label")).toBe("acme/shop on GitHub");
    expect(anchor.textContent).toBe("");
    expect(glyph(anchor)).toBe("forge-github");
  });

  it("draws GitLab's mark for a small link to GitLab, a self-hosted one included", async () => {
    const anchor = await link({
      size: "sm",
      forge: { kind: "gitlab", origin: "https://git.example.com", name: "GitLab" },
    });
    expect(anchor.href).toBe("https://git.example.com/acme/shop");
    expect(anchor.getAttribute("aria-label")).toBe("acme/shop on GitLab");
    expect(glyph(anchor)).toBe("forge-gitlab");
  });

  it("falls back to the plain outward link for a host it has no mark for", async () => {
    const anchor = await link({
      size: "sm",
      forge: { kind: "gitea", origin: "https://code.example.com", name: "Gitea" },
    });
    expect(anchor.getAttribute("aria-label")).toBe("acme/shop on Gitea");
    expect(glyph(anchor)).toBe("link-external");
  });
});
