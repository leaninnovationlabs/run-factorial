import { describe, expect, it } from "vitest";
import { REASONS } from "./PermissionList";

// The API's `APP_PERMISSIONS` scopes: a new one must come with a reason, or it renders bare.
const APP_SCOPES = ["contents", "pull_requests", "issues", "metadata", "checks"];

describe("PermissionList", () => {
  it("has a reason for every scope the API requests", () => {
    for (const scope of APP_SCOPES) expect(REASONS[scope], scope).toBeTruthy();
  });
});
