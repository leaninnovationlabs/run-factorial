import { describe, expect, it } from "vitest";
import { ticketKey } from "./details";

describe("ticketKey", () => {
  it("reads a ticket key that is not a number", () => {
    expect(ticketKey("REF-12")).toBe("REF-12");
    expect(ticketKey(12)).toBe("12");
    expect(ticketKey(" 12 ")).toBe("12");
    expect(ticketKey("a b")).toBeNull();
    expect(ticketKey("")).toBeNull();
    expect(ticketKey("x".repeat(65))).toBeNull();
    expect(ticketKey(null)).toBeNull();
  });
});
