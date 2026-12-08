/** Every orchestrator endpoint, as one object the app and its tests spy on. The transport under
 *  them is `http.ts`; the endpoints are grouped by domain in the `*Api.ts` files. */

import { accountApi } from "./accountApi";
import { assistantApi } from "./assistantApi";
import { configApi } from "./configApi";
import { mcpApi } from "./mcpApi";
import { projectApi } from "./projectApi";
import { runtimeApi } from "./runtimeApi";
import { ticketApi } from "./ticketApi";

export const api = {
  ...accountApi,
  ...projectApi,
  ...configApi,
  ...ticketApi,
  ...runtimeApi,
  ...mcpApi,
  ...assistantApi,
};
