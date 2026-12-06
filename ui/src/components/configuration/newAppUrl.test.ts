import { describe, expect, it } from "vitest";
import { newAppUrl } from "./GitSourceFields";

describe("newAppUrl", () => {
  it("fills the permissions, webhook and events, and leaves Metadata to GitHub", () => {
    const url = new URL(
      newAppUrl(
        [
          { scope: "contents", access: "write" },
          { scope: "checks", access: "read" },
          { scope: "metadata", access: "read" },
        ],
        "https://example.com/factorial/webhooks/github/7",
        "https://github.com",
        "https://example.com",
      ),
    );
    expect(url.origin + url.pathname).toBe("https://github.com/settings/apps/new");
    expect(url.searchParams.get("contents")).toBe("write");
    expect(url.searchParams.get("checks")).toBe("read");
    expect(url.searchParams.has("metadata")).toBe(false);
    expect(url.searchParams.get("webhook_url")).toBe(
      "https://example.com/factorial/webhooks/github/7",
    );
    expect(url.searchParams.getAll("events[]")).toContain("pull_request_review");
  });

  it("turns the webhook off when the project has no webhook URL yet", () => {
    const url = new URL(newAppUrl([], undefined, "https://github.com", "https://example.com"));
    expect(url.searchParams.get("webhook_active")).toBe("false");
    expect(url.searchParams.has("events[]")).toBe(false);
  });

  it("opens the registration form on a GitHub Enterprise Server", () => {
    const url = new URL(newAppUrl([], undefined, "https://ghe.example.com", "https://example.com"));
    expect(url.origin + url.pathname).toBe("https://ghe.example.com/settings/apps/new");
  });

  it("leaves the webhook off when the stored URL names the current App's ID", () => {
    const url = new URL(
      newAppUrl(
        [],
        "https://example.com/factorial/webhooks/github/apps/123",
        "https://github.com",
        "https://example.com",
      ),
    );
    expect(url.searchParams.has("webhook_url")).toBe(false);
    expect(url.searchParams.get("webhook_active")).toBe("false");
  });
});
