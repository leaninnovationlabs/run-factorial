import { orgPath, request } from "./http";
import type {
  McpTokenIndex,
  McpTokenMinted,
  McpTokenMintIn,
  McpToolCatalog,
  Version,
} from "./types/requests";

export const mcpApi = {
  // --- MCP access: the tokens an MCP client signs in with, and the tools they reach ---------------
  //
  // Each sends the cookie as well as any bearer, through `request` because `send` cannot: the API
  // mints as the Google session when there is one, so a person owns the row, not the shared token.

  listMcpTokens: () => request<McpTokenIndex>(orgPath("/mcp/tokens"), { credentials: "include" }),

  mintMcpToken: (body: McpTokenMintIn) =>
    request<McpTokenMinted>(orgPath("/mcp/tokens"), {
      method: "POST",
      body: JSON.stringify(body),
      credentials: "include",
    }),

  revokeMcpToken: (id: number) =>
    request<void>(`/api/mcp/tokens/${id}/revoke`, { method: "POST", credentials: "include" }),

  getVersion: () => request<Version>("/api/version", { credentials: "include" }),

  listMcpTools: () => request<McpToolCatalog>("/api/mcp/tools", { credentials: "include" }),
};
