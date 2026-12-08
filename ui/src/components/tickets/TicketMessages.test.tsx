// @vitest-environment happy-dom
/** The waiting-gate message's actions: the pull request, the preview, and Request changes, or
 *  Close and exit once the pull request closed without a merge; and which messages a scope draws. */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TicketDetail } from "../../api/types/tickets";
import { click, GITHUB_FORGE, GITHUB_TRACKER, type Mounted, mount, settle } from "../../testDom";
import { TicketMessages } from "./TicketMessages";

let view: Mounted | null = null;

afterEach(async () => {
  await view?.unmount();
  view = null;
});

const TICKET = { id: 7 } as unknown as TicketDetail;

type Props = Parameters<typeof TicketMessages>[0];

async function show(review: Props["review"], extra: Partial<Props> = {}) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  view = await mount(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <TicketMessages
          forge={GITHUB_FORGE}
          tracker={GITHUB_TRACKER}
          ticket={TICKET}
          condition="waiting_gate"
          failing={false}
          gatePr="42"
          repo="acme/app"
          onRequeue={() => {}}
          review={review}
          {...extra}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  await settle();
  return [...document.querySelectorAll<HTMLElement>("a, button")];
}

const named = (controls: HTMLElement[], text: string) =>
  controls.find((control) => control.textContent?.trim() === text);

describe("a ticket waiting for a sandbox", () => {
  const waiting = (wait: Partial<NonNullable<TicketDetail["sandbox_wait"]>> | null) =>
    show(null, {
      ticket: {
        id: 7,
        sandbox_wait:
          wait === null
            ? null
            : {
                scope: "organization",
                limit: 2,
                running: 2,
                runtime: "codex-e2b",
                runtime_id: 5,
                ...wait,
              },
      } as unknown as TicketDetail,
      condition: null,
    });
  const message = () => document.querySelector("section");
  const link = () => message()?.querySelector("a");

  it("says the organization's limit and links the runtime", async () => {
    await waiting({});
    expect(message()?.textContent).toContain(
      "Waiting for a sandbox. The Factorial Managed Key runs 2 at a time.",
    );
    expect(message()?.getAttribute("data-appearance")).toBe("information");
    expect(link()?.textContent).toBe("Open the runtime");
    expect(link()?.getAttribute("href")).toBe("/runtimes/codex-e2b");
  });

  it("says the week's hours are used, when work starts again, and where to read more", async () => {
    await waiting({ scope: "compute", limit: 20, resets_at: "2026-11-30T00:00:00+00:00" });
    expect(message()?.textContent).toContain(
      "Waiting for compute time. This organization used its 20 hours for the week. Work starts again on Monday, 00:00 UTC.",
    );
    expect(link()?.textContent).toBe("See usage");
    expect(link()?.getAttribute("href")).toBe("/usage");
    await view?.unmount();
    await waiting({ scope: "compute", limit: 1, resets_at: "2026-11-30T00:00:00+00:00" });
    expect(message()?.textContent).toContain("used its 1 hour for the week.");
    await view?.unmount();
    await waiting({ scope: "compute", limit: 20 });
    expect(message()?.textContent).toContain("used its 20 hours for the week.");
    expect(message()?.textContent).not.toContain("Work starts again");
  });

  it("says the month's Claude credit is used, or that the key is not offered", async () => {
    await waiting({ scope: "credit", limit: 20, resets_at: "2026-12-01T00:00:00+00:00" });
    expect(message()?.textContent).toContain(
      "Waiting for model credit: this month's $20 model credit on the Factorial Managed Key is used. It starts by itself on Tuesday, 2026-12-01 00:00 UTC.",
    );
    expect(message()?.textContent).not.toContain("sandbox");
    await view?.unmount();
    await waiting({ scope: "credit", limit: 0, running: 0 });
    expect(message()?.textContent).toContain(
      "The Factorial Managed Key isn't available on this deployment. Use your own Model Provider key on the runtime.",
    );
  });

  it("says the pool is full", async () => {
    await waiting({ scope: "pool", limit: 40 });
    expect(message()?.textContent).toContain(
      "Waiting for a sandbox. The Factorial Managed Key is at its limit for all organizations.",
    );
  });

  it("says work waits for a trial or subscription, whatever the key", async () => {
    await waiting({ scope: "billing", limit: 0, running: 0 });
    expect(message()?.textContent).toContain(
      "Waiting for a subscription. This organization has no active trial or subscription. An owner can subscribe to start new work.",
    );
    expect(message()?.getAttribute("data-appearance")).toBe("warning");
    expect(link()?.textContent).toBe("See usage");
  });

  it("warns that a limit of zero needs the organization's own key", async () => {
    await waiting({ limit: 0 });
    expect(message()?.textContent).toContain(
      "The Factorial Managed Key is not available to this organization. Store your own Sandbox Provider key on the runtime.",
    );
    expect(message()?.getAttribute("data-appearance")).toBe("warning");
  });

  it("offers no link once the runtime is gone, and no message when nothing waits", async () => {
    await waiting({ runtime_id: null });
    expect(link()).toBeNull();
    await view?.unmount();
    await waiting(null);
    expect(message()).toBeNull();
  });
});

describe("the waiting-gate message", () => {
  it("offers the preview and Request changes beside the pull request", async () => {
    const onOpenPreview = vi.fn();
    const onRequestChanges = vi.fn();
    const controls = await show({ onOpenPreview, onRequestChanges });

    expect(named(controls, "View pull request")).toBeDefined();
    await click(named(controls, "Open preview") as HTMLElement);
    await click(named(controls, "Request changes") as HTMLElement);

    expect(onOpenPreview).toHaveBeenCalledOnce();
    expect(onRequestChanges).toHaveBeenCalledOnce();
  });

  it("offers no preview for a step without one, and nothing without a review", async () => {
    const without = await show({ onRequestChanges: () => {} });
    expect(named(without, "Open preview")).toBeUndefined();
    expect(named(without, "Request changes")).toBeDefined();
    await view?.unmount();

    const none = await show(null);
    expect(named(none, "Request changes")).toBeUndefined();
  });
});

describe("a gate whose pull request closed without a merge", () => {
  it("says the ticket is held, and offers Close and exit instead of Request changes", async () => {
    const onCloseAndExit = vi.fn();
    const controls = await show(
      { onRequestChanges: () => {}, onRedo: () => {}, redoStep: "plan" },
      { gateClosed: true, onCloseAndExit },
    );
    const message = document.querySelector("section");

    expect(message?.querySelector("h3")?.textContent).toBe("Pull request closed");
    expect(message?.textContent).toContain("Pull request #42 was closed without merging");
    expect(message?.getAttribute("data-appearance")).toBe("warning");
    expect(named(controls, "View pull request")).toBeDefined();
    expect(named(controls, "Redo plan")).toBeDefined();
    expect(named(controls, "Request changes")).toBeUndefined();
    await click(named(controls, "Close and exit") as HTMLElement);
    expect(onCloseAndExit).toHaveBeenCalledOnce();
  });

  it("names a merge request on GitLab", async () => {
    await show(null, {
      gateClosed: true,
      onCloseAndExit: () => {},
      forge: { kind: "gitlab", origin: "https://gitlab.test" },
    });
    expect(document.querySelector("section h3")?.textContent).toBe("Merge request closed");
  });
});

describe("a message's scope", () => {
  it.each([
    ["ticket", "Couldn't check the ticket", "Waiting for a review"],
    ["step", "Waiting for a review", "Couldn't check the ticket"],
  ] as const)("draws only the %s's messages", async (scope, shown, left) => {
    // Both at once: a gate waits on a review while the ticket's latest state can't be read.
    await show({ onRequestChanges: () => {} }, { failing: true, scope });
    expect(document.body.textContent).toContain(shown);
    expect(document.body.textContent).not.toContain(left);
  });
});
