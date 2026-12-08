/**
 * The one place that talks to the orchestrator: the transport every endpoint in `client.ts` uses.
 *
 * Three things it is careful about:
 *
 * - **A 401 is a distinct condition, not just another error.** It means the session has lapsed,
 *   so the app has to sign the reader in again.
 *   `ApiError.unauthorized` is what the auth layer keys on.
 * - **`detail` is where the useful message lives.** FastAPI puts the operator-facing reason
 *   there — which blocker prevented activation, which line of `process.yaml` failed to parse —
 *   and dropping it in favour of the status code makes every failure look the same.
 * - **Except when the API never answered, or failed without saying why.** Status 0, a 500 (the
 *   API's catch-all answers an unhandled exception with "internal server error") and any other
 *   5xx whose body carries no `detail` (a proxy's own page) read as one plain sentence
 *   (`UNREACHABLE`, `SERVER_FAILED`), and what the browser or the server said goes on
 *   `ApiError.detail`, which the error boxes keep behind Details for an operator. A 503 or 502 the
 *   API wrote a `detail` for is a refusal like any other: "this project has no GitHub connection" is
 *   the next step, not noise.
 */

import { APP_PREFIX } from "../prefix";

/** The API's origin (empty: this one), trailing slash trimmed so `${base}/api/...` never
 *  produces a double slash. */
function resolveApiOrigin(): string {
  const configured = (import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000").replace(
    /\/+$/,
    "",
  );
  if (typeof window === "undefined") return configured;
  try {
    const api = new URL(configured);
    const pageHost = window.location.hostname;
    const loopback = new Set(["localhost", "127.0.0.1"]);
    // ALB/HTTPS: /api and /auth are on this origin. Keep :8000 only for local loopback.
    if (loopback.has(api.hostname) && !loopback.has(pageHost)) {
      return window.location.origin;
    }
  } catch {
    return configured;
  }
  return configured;
}

/** The API's origin and the app's prefix. */
const BASE_URL = `${resolveApiOrigin()}${APP_PREFIX}`;

/** An API path as an absolute URL, for what the browser loads itself: a framed page has no
 *  `request` to carry the base. */
export function apiUrl(path: string): string {
  return `${BASE_URL}${path}`;
}

/** What a reader is told when the API did not answer at all. */
export const UNREACHABLE = "Couldn't reach Factorial. Check your connection and try again.";
/** What a reader is told for a 5xx: the server's own words are for an operator, under Details. */
export const SERVER_FAILED = "Factorial couldn't complete the request. Try again.";

export class ApiError extends Error {
  readonly status: number;
  /** The closed word a refusal names beside its `detail` where the API gives one: the assistant's
   *  `turn_live`, `not_configured`, `daily_budget`. */
  readonly code: string | null;
  /** The next step a refusal names beside its `detail`, where the API gives one. */
  readonly hint: string | null;
  /** The technical text behind a plain message: why the browser could not reach the API, or what
   *  the server said with its 5xx. Null where the message is the server's own. */
  readonly detail: string | null;
  /** Each runtime slug a sync named that does not exist, mapped to the processes naming it,
   *  beside `code: "runtime_missing"`. */
  readonly missingRuntimes: Record<string, string[]> | null;
  /** The config file a refusal is about, where the API names one. */
  readonly path: string | null;

  constructor(
    status: number,
    message: string,
    code: string | null = null,
    {
      hint = null,
      detail = null,
      missingRuntimes = null,
      path = null,
    }: {
      hint?: string | null;
      detail?: string | null;
      missingRuntimes?: Record<string, string[]> | null;
      path?: string | null;
    } = {},
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.hint = hint;
    this.detail = detail;
    this.missingRuntimes = missingRuntimes;
    this.path = path;
  }

  get unauthorized(): boolean {
    return this.status === 401;
  }
}

export function isNotFound(error: unknown): boolean {
  return typeof error === "object" && error !== null && "status" in error && error.status === 404;
}

/**
 * The organization this page acts in (tech-stack decision 68): the `/orgs/<slug>` the URL
 * opened under, set once before the first render (`org.ts`). Fixed for the page's life: moving
 * to another organization is a full load, so no cached answer can be another organization's.
 */
let organization = "default";

export function setOrganization(slug: string): void {
  organization = slug;
}

/** An org-scoped API path: `/api/orgs/<slug>` and `rest`. */
export function orgPath(rest: string): string {
  return `/api/orgs/${encodeURIComponent(organization)}${rest}`;
}

function requestUrl(path: string): string {
  // Same-origin so Vite (`pnpm dev`) can proxy the prefix's /auth; the API serves the image's
  // dashboard, so there it is the API already.
  return path.startsWith("/auth") ? `${APP_PREFIX}${path}` : `${BASE_URL}${path}`;
}

export async function call(path: string, init: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(requestUrl(path), {
      ...init,
      credentials: init.credentials ?? "include",
      headers: {
        ...(init.body ? { "Content-Type": "application/json" } : {}),
        ...init.headers,
      },
    });
  } catch (cause) {
    // A stream the reader closed on purpose is not a fault to explain.
    if (init.signal?.aborted) throw cause;
    // fetch only rejects for network-level failures, and in a browser they are indistinguishable
    // from CORS rejections — which is by far the likelier cause here, so the details say so.
    throw new ApiError(0, UNREACHABLE, null, {
      detail: `Can't reach the API at ${BASE_URL}. Check that it is running and that FACTORIAL_CORS_ORIGINS includes this origin. (${String(cause)})`,
    });
  }
  if (!response.ok) throw await refusal(response);
  return response;
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await call(path, init);
  // A 204 is not the only empty answer: Stop's 202 has no body either.
  const body = await response.text();
  return (body === "" ? undefined : JSON.parse(body)) as T;
}

async function refusal(response: Response): Promise<ApiError> {
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    // Not JSON — the status line is all there is.
  }
  const fields = body as
    | { code?: unknown; hint?: unknown; missing_runtimes?: unknown; path?: unknown }
    | undefined;
  const missingRuntimes = processesBySlug(fields?.missing_runtimes);
  const code = typeof fields?.code === "string" ? fields.code : null;
  const hint = typeof fields?.hint === "string" && fields.hint !== "" ? fields.hint : null;
  const said = errorDetail(response, body);
  if (response.status === 500 || (response.status > 500 && !explained(body))) {
    return new ApiError(response.status, SERVER_FAILED, code, { hint, detail: said });
  }
  const path = typeof fields?.path === "string" && fields.path !== "" ? fields.path : null;
  return new ApiError(response.status, said, code, { hint, missingRuntimes, path });
}

function processesBySlug(value: unknown): Record<string, string[]> | null {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return null;
  const entries = Object.entries(value);
  const valid = entries.every(
    ([, keys]) => Array.isArray(keys) && keys.every((key) => typeof key === "string"),
  );
  return valid ? Object.fromEntries(entries as [string, string[]][]) : null;
}

function explained(body: unknown): boolean {
  const detail = (body as { detail?: unknown } | undefined)?.detail;
  return typeof detail === "string" && detail.trim() !== "";
}

function errorDetail(response: Response, body: unknown): string {
  if (typeof body === "object" && body !== null) {
    const detail = (body as { detail?: unknown }).detail;
    if (typeof detail === "string") return detail;
    // 422s from FastAPI's own validation are a list of per-field objects.
    if (Array.isArray(detail)) {
      return detail
        .map((item) => {
          const { loc, msg } = item as { loc?: unknown[]; msg?: string };
          const where = Array.isArray(loc) ? loc.slice(1).join(".") : "";
          const said = where ? `${where}: ${msg}` : (msg ?? JSON.stringify(item));
          return /[.!?]$/.test(said) ? said : `${said}.`;
        })
        .join(" ");
    }
    if (detail !== undefined) return JSON.stringify(detail);
  }
  return `${response.status} ${response.statusText}`;
}

/** A write. The body, when there is one, goes as JSON. */
export function send<T>(
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
): Promise<T> {
  return request<T>(path, body === undefined ? { method } : { method, body: JSON.stringify(body) });
}

export function query(params: Record<string, string | number | boolean | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== false) search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}
