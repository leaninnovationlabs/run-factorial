import { describe, expect, it } from "vitest";
import { project } from "../../pages/project.fixture";
import { egressOffers } from "./PermitsBody";

describe("egressOffers", () => {
  it("offers back a removed default and only the catalog hosts not yet listed", () => {
    const { missingDefaults, catalog } = egressOffers(
      project({
        settings: { egress_allowlist: ["pypi.org", "crates.io"] },
        default_egress: ["pypi.org", "registry.npmjs.org"],
        egress_menu: [
          { label: "Rust crates", hosts: ["crates.io", "static.crates.io", "index.crates.io"] },
        ],
      }),
    );
    expect(missingDefaults).toEqual(["registry.npmjs.org"]);
    expect(catalog.find((e) => e.label === "Rust crates")?.hosts).toEqual([
      "static.crates.io",
      "index.crates.io",
    ]);
  });
});
