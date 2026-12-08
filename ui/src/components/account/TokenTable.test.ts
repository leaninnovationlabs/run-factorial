import { describe, expect, it } from "vitest";
import type { McpTokenRow } from "../../api/types/requests";
import { visibleTokens } from "./TokenTable";

const row = (id: number, state: McpTokenRow["state"]) => ({ id, state }) as unknown as McpTokenRow;
const TOKENS = [row(1, "active"), row(2, "revoked"), row(3, "expired"), row(4, "rotated")];

describe("visibleTokens", () => {
  it("hides every inactive state by default", () => {
    const { rows, hidden } = visibleTokens(TOKENS, false, new Set());
    expect(rows.map((t) => t.id)).toEqual([1]);
    expect(hidden).toBe(3);
  });

  it("keeps a token revoked during this visit", () => {
    const { rows, hidden } = visibleTokens(TOKENS, false, new Set([2]));
    expect(rows.map((t) => t.id)).toEqual([1, 2]);
    expect(hidden).toBe(2);
  });

  it("shows everything when Show inactive is on", () => {
    expect(visibleTokens(TOKENS, true, new Set()).rows).toHaveLength(4);
  });
});
