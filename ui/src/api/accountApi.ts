import { APP_PREFIX } from "../prefix";
import { orgPath, request, send } from "./http";
import type {
  Account,
  Invite,
  InviteCreated,
  InvitePreview,
  Member,
  Organization,
  OrganizationDetail,
  Permission,
  Role,
} from "./types/projects";

/** Where the Google sign-in starts — a navigation, not a fetch: the browser must follow
 * the redirect chain to Google and back. `next` is the path the callback returns to; the API
 * accepts only a path on its own origin. */
export type AuthProviders = {
  google: boolean;
  oidc: boolean;
  oidc_label: string;
  /** Every deployment signs people in with a password (design.md §7.19). */
  password?: boolean;
  /** A stranger may create an account here: multi-org is on, or the install is empty and its
   *  first account becomes the owner. An invite's link offers signup whatever this says. */
  signup?: boolean;
  /** Many organizations: anyone signs up, and any account creates organizations. */
  multi_org?: boolean;
  /** The install is empty and its first account must send FACTORIAL_AUTH__BOOTSTRAP_TOKEN. */
  setup_token?: boolean;
  /** The deployment sends email: a password signup verifies its address, and a forgotten
   *  password can be reset (design.md §7.19 items 16 and 17). */
  mail?: boolean;
};

export type AuthMe = {
  email: string;
  verified?: boolean;
  /** Mail is configured and this session's email is not verified: it reaches nothing until the
   *  link in its email is opened. */
  must_verify?: boolean;
};

export function googleLoginUrl(next = "/"): string {
  const back = next !== "/" && next.startsWith("/") ? `?next=${encodeURIComponent(next)}` : "";
  return `${APP_PREFIX}/auth/login${back}`;
}

export function oidcLoginUrl(next = "/"): string {
  const back = next !== "/" && next.startsWith("/") ? `?next=${encodeURIComponent(next)}` : "";
  // Same-origin like a same-host deploy; `pnpm dev` proxies the prefix's /auth.
  return `${APP_PREFIX}/auth/oidc/login${back}`;
}

export const accountApi = {
  listOrganizations: () => request<Organization[]>("/api/orgs"),

  authProviders: () => request<AuthProviders>("/auth/providers"),

  /** With the cookie even across origins: in development the API is another port, and the
   *  terminal connects by the Google session when there is one (decision 57). */
  authMe: () => request<AuthMe>("/auth/me", { credentials: "include" }),

  /** Send the signed-in account a new verification link. */
  sendVerification: () => send<void>("POST", "/auth/email/verification"),

  /** Redeem a verification link: only a session of the account it was sent to can. */
  verifyEmail: (token: string) => send<void>("POST", "/auth/email/verify", { token }),

  /** Answers the same whether the email has an account or not. */
  forgotPassword: (email: string) => send<void>("POST", "/auth/password/forgot", { email }),

  resetPassword: (body: { token: string; password: string }) =>
    send<void>("POST", "/auth/password/reset", body),

  authLogout: () => request<void>("/auth/logout", { method: "POST", credentials: "include" }),

  signUp: (body: {
    email: string;
    name: string;
    password: string;
    invite?: string;
    setup_token?: string;
  }) => send<Account>("POST", "/auth/signup", body),

  passwordSignIn: (body: { email: string; password: string }) =>
    send<Account>("POST", "/auth/password/login", body),

  /** The organization the page is in, with what the reader may do there. */
  getOrganization: () => request<OrganizationDetail>(orgPath("")),

  createOrganization: (body: { name: string; slug: string }) =>
    send<Organization>("POST", "/api/orgs", body),

  listRoles: () => request<Role[]>("/api/roles"),
  listPermissions: () => request<Permission[]>("/api/permissions"),

  listMembers: () => request<Member[]>(orgPath("/members")),

  changeMemberRole: (userId: number, role: string) =>
    send<void>("PATCH", orgPath(`/members/${userId}`), { role }),

  removeMember: (userId: number) => send<void>("DELETE", orgPath(`/members/${userId}`)),

  listInvites: () => request<Invite[]>(orgPath("/invites")),

  createInvite: (body: { email: string; role: string }) =>
    send<InviteCreated>("POST", orgPath("/invites"), body),

  revokeInvite: (id: number) => send<void>("DELETE", orgPath(`/invites/${id}`)),

  previewInvite: (token: string) =>
    request<InvitePreview>(`/api/invites/${encodeURIComponent(token)}`),

  acceptInvite: (token: string) =>
    send<{ organization_slug: string; role: string }>(
      "POST",
      `/api/invites/${encodeURIComponent(token)}/accept`,
    ),
};
