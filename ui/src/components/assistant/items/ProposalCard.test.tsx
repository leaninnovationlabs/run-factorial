// @vitest-environment happy-dom
/** An approval card: what the model asks to do, and the person's Approve or Decline. */

import { act, useState } from "react";
import { afterEach, describe, expect, test, vi } from "vitest";
import { api } from "../../../api/client";
import { ApiError } from "../../../api/http";
import type { EditableProposal, ProposalPayload } from "../../../api/types/assistant";
import { byText, click, type Mounted, press, settle, type } from "../../../testDom";
import { pushLayer } from "../../ui/layers";
import { ASSISTANT_PATH } from "../AssistantProvider";
import { chatItem, mountInAssistant, stubChatApi } from "../testFakes";
import { ProposalCard } from "./ProposalCard";

let view: Mounted | null = null;

afterEach(async () => {
  await view?.unmount();
  view = null;
  vi.restoreAllMocks();
});

const RETRY: ProposalPayload = {
  proposal_id: 5,
  tool: "factorial_ticket_retry",
  title: "Retry a failed run now",
  preview: {
    ticket: "acme/api#212",
    ticket_id: 212,
    title: "Retry the webhook",
    step: "build",
    status: "blocked",
  },
  status: "pending",
  expires_at: "2026-10-13T10:00:00Z",
  decided_by: null,
  decided_at: null,
  result: null,
};

const COMMIT: ProposalPayload = {
  ...RETRY,
  tool: "factorial_config_commit",
  title: "Commit config",
  preview: {
    project: "api",
    message: "Two lanes",
    would_write: [{ path: ".factorial/processes/process-standard.yaml", origin: "process" }],
    diff: "--- a/.factorial/processes/process-standard.yaml\n+++ b/.factorial/processes/process-standard.yaml\n@@ -1 +1 @@\n-lanes: 1\n+lanes: 2\n",
  },
};

const EDITABLE_COMMIT: EditableProposal = {
  proposal_id: 5,
  tool: "factorial_config_commit",
  fields: [
    {
      key: "content",
      label: "Process",
      kind: "code",
      value: "lanes: 2\n",
      path: ".factorial/processes/process-standard.yaml",
      nullable: false,
      max_length: null,
    },
    {
      key: "message",
      label: "Commit message",
      kind: "line",
      value: "Two lanes",
      path: null,
      nullable: false,
      max_length: null,
    },
  ],
};

async function render(payload: ProposalPayload) {
  const mounted = await mountInAssistant(<ProposalCard payload={payload} />);
  view = mounted.view;
  return mounted.view.container;
}

/** A pending config commit with its editor open and its fields loaded. */
async function renderEditing() {
  vi.spyOn(api, "getEditableProposal").mockResolvedValue(EDITABLE_COMMIT);
  const root = await render(COMMIT);
  await click(byText(root, "button", "Edit"));
  await settle();
  return root;
}

/** A pending config commit the test can redraw, as the stream does, with its editor fields stubbed. */
async function renderRedrawn() {
  let redraw: (payload: ProposalPayload) => void = () => {};
  function Redrawn() {
    const [payload, setPayload] = useState(COMMIT);
    redraw = setPayload;
    return <ProposalCard payload={payload} />;
  }
  vi.spyOn(api, "getEditableProposal").mockResolvedValue(EDITABLE_COMMIT);
  const mounted = await mountInAssistant(<Redrawn />);
  view = mounted.view;
  return { root: mounted.view.container, redraw: (payload: ProposalPayload) => redraw(payload) };
}

const CARD = 'section[aria-label^="Proposal:"]';

function buttons(root: ParentNode) {
  return [...root.querySelectorAll(`${CARD} button`)].map((b) => b.textContent?.trim());
}

function field(root: ParentNode, label: string) {
  const named = [...root.querySelectorAll<HTMLLabelElement>(`${CARD} label`)].find(
    (element) => element.textContent?.trim() === label,
  );
  const control = named ? document.getElementById(named.htmlFor) : null;
  return control instanceof HTMLInputElement || control instanceof HTMLTextAreaElement
    ? control
    : null;
}

describe("ProposalCard", () => {
  test("ProposalCard Approve posts once and shows succeeded or the refusal reason", async () => {
    const approve = vi.spyOn(api, "approveProposal").mockResolvedValueOnce({
      proposal_id: 5,
      status: "refused",
      card_item_id: 40,
      result: {
        error:
          "acme/api#212 is running, so factorial_ticket_retry is not possible now\nValid: factorial_ticket_interrupt",
      },
    });
    let root = await render(RETRY);
    expect(root.textContent).toContain("Retry a failed run now");
    expect(root.textContent).toContain("acme/api#212");
    const button = byText(root, "button", "Approve");
    await act(async () => {
      button?.click();
      button?.click();
    });
    await settle();
    expect(approve).toHaveBeenCalledExactlyOnceWith(5);
    expect(root.textContent).toContain("Refused");
    expect(root.textContent).toContain(
      "acme/api#212 is running, so factorial_ticket_retry is not possible now",
    );
    expect(byText(root, "button", "Approve")).toBeNull();
    await view?.unmount();

    approve.mockResolvedValueOnce({
      proposal_id: 5,
      status: "succeeded",
      card_item_id: 40,
      result: { ref: "acme/api#212", landed: true, ticket_status: "running" },
    });
    root = await render(RETRY);
    await click(byText(root, "button", "Approve"));
    await settle();
    expect(root.textContent).toContain("Succeeded");
    expect(root.textContent).not.toContain("Refused");
  });

  test("ProposalCard for a config commit shows the commit message, the files and the diff", async () => {
    const root = await render({
      ...RETRY,
      tool: "factorial_config_commit",
      title: "Commit config",
      preview: {
        project: "api",
        message: "Run two lanes",
        base_sha: "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0",
        would_write: [
          { path: ".factorial/processes/process-standard.yaml", origin: "process" },
          { path: ".factorial/mcp/linear.yaml", origin: "edit" },
        ],
        diff: "--- a/.factorial/processes/process-standard.yaml\n+++ b/.factorial/processes/process-standard.yaml\n@@ -1 +1 @@\n-lanes: 1\n+lanes: 2\n",
      },
    });
    expect(root.textContent).toContain(".factorial/processes/process-standard.yaml");
    expect(root.textContent).toContain(".factorial/mcp/linear.yaml");
    const facts = [...root.querySelectorAll("dt")].map((dt) => [
      dt.textContent,
      dt.nextElementSibling?.textContent,
    ]);
    expect(facts).toEqual([
      ["Project", "api"],
      ["Commit message", "Run two lanes"],
    ]);
    const diff = root.querySelector("pre");
    expect(diff?.textContent).toContain("-lanes: 1");
    expect(diff?.textContent).toContain("+lanes: 2");
    expect(root.querySelector('[data-diff="del"]')?.textContent?.trimEnd()).toBe("-lanes: 1");
    expect(root.querySelector('[data-diff="add"]')?.textContent?.trimEnd()).toBe("+lanes: 2");
  });

  test("Decline posts and the card says so", async () => {
    const decline = vi.spyOn(api, "declineProposal").mockResolvedValue({
      proposal_id: 5,
      status: "declined",
      card_item_id: 40,
      result: null,
    });
    const root = await render(RETRY);
    await click(byText(root, "button", "Decline"));
    await settle();
    expect(decline).toHaveBeenCalledExactlyOnceWith(5);
    expect(root.textContent).toContain("Declined");
    expect(byText(root, "button", "Approve")).toBeNull();
  });

  test("a press that never reached the API can be pressed again", async () => {
    const approve = vi
      .spyOn(api, "approveProposal")
      .mockRejectedValueOnce(new ApiError(0, "cannot reach the API"))
      .mockResolvedValueOnce({ proposal_id: 5, status: "succeeded", card_item_id: 40, result: {} });
    const root = await render(RETRY);
    await click(byText(root, "button", "Approve"));
    await settle();
    expect(root.querySelector('[role="alert"]')?.textContent).toContain("cannot reach the API");
    await click(byText(root, "button", "Approve"));
    await settle();
    expect(approve).toHaveBeenCalledTimes(2);
    expect(root.textContent).toContain("Succeeded");
  });

  test("a decided proposal offers no buttons, and a late Approve says why it was refused", async () => {
    let root = await render({ ...RETRY, status: "expired" });
    expect(root.textContent).toContain("Expired");
    expect(byText(root, "button", "Approve")).toBeNull();
    await view?.unmount();

    vi.spyOn(api, "approveProposal").mockRejectedValue(
      new ApiError(410, "proposal P5 expired; ask the assistant to propose it again", "expired"),
    );
    root = await render(RETRY);
    await click(byText(root, "button", "Approve"));
    await settle();
    expect(root.querySelector('[role="alert"]')?.textContent).toContain(
      "ask the assistant to propose it again",
    );
  });

  test("a pending ticket, resume or config proposal offers Edit between Approve and Decline", async () => {
    for (const tool of [
      "factorial_ticket_create",
      "factorial_ticket_resume",
      "factorial_config_commit",
    ]) {
      const root = await render({ ...RETRY, tool });
      const labels = [...root.querySelectorAll("section button")].map((b) => b.textContent?.trim());
      expect(labels).toEqual(["Approve", "Edit", "Decline"]);
      await view?.unmount();
    }

    let root = await render({ ...RETRY, tool: "factorial_ticket_restart" });
    expect(byText(root, "button", "Edit")).toBeNull();
    await view?.unmount();
    root = await render({ ...RETRY, tool: "factorial_ticket_create", status: "succeeded" });
    expect(byText(root, "button", "Edit")).toBeNull();
  });

  test("Edit stays hidden once Approve is pressed, through its answer", async () => {
    let answer: (value: Awaited<ReturnType<typeof api.approveProposal>>) => void = () => {};
    vi.spyOn(api, "approveProposal").mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const root = await render({ ...RETRY, tool: "factorial_ticket_create" });
    await click(byText(root, "button", "Approve"));
    expect(byText(root, "button", "Edit")).toBeNull();
    await act(async () => {
      answer({ proposal_id: 5, status: "approved", card_item_id: 40, result: null });
    });
    await settle();
    expect(root.textContent).toContain("Approved");
    expect(byText(root, "button", "Edit")).toBeNull();
  });

  test("Edit turns the card into its editor in place, and Cancel turns it back", async () => {
    const edit = vi.spyOn(api, "editProposal");
    const root = await renderEditing();
    expect(api.getEditableProposal).toHaveBeenCalledWith(5);
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    const card = root.querySelector("section");
    expect(card?.querySelector("h3")?.textContent).toBe("Commit config");
    expect(card?.textContent).toContain("Waiting for you");
    const code = card?.querySelector("textarea[data-code-editor]");
    expect(code?.getAttribute("aria-label")).toBe(".factorial/processes/process-standard.yaml");
    expect(field(root, "Commit message")).toBeInstanceOf(HTMLInputElement);
    expect(card?.querySelector("dl")).toBeNull();
    expect(card?.querySelector("[data-diff]")).toBeNull();
    expect(card?.textContent).not.toContain("Files it writes");
    expect(buttons(root)).toEqual(["Save changes", "Cancel"]);
    expect(byText(root, "button", "Save changes")?.parentElement?.textContent).toContain("Expires");
    expect(document.activeElement).toBe(code);

    await type(field(root, "Commit message"), "Three lanes");
    await click(byText(root, "button", "Cancel"));
    expect(edit).not.toHaveBeenCalled();
    expect(buttons(root)).toEqual(["Approve", "Edit", "Decline"]);
    expect(root.querySelector("[data-diff]")).not.toBeNull();
    expect(document.activeElement).toBe(byText(root, "button", "Edit"));

    await click(byText(root, "button", "Edit"));
    await settle();
    expect(field(root, "Commit message")?.value).toBe("Two lanes");
  });

  test("a saved edit holds the card's buttons until the stream redraws it with the new text", async () => {
    const edit = vi.spyOn(api, "editProposal").mockResolvedValue({
      proposal_id: 5,
      status: "pending",
      card_item_id: 40,
      result: null,
    });
    const { root, redraw } = await renderRedrawn();
    await click(byText(root, "button", "Edit"));
    await settle();
    await type(field(root, "Commit message"), "Three lanes");
    await click(byText(root, "button", "Save changes"));
    await settle();
    expect(edit).toHaveBeenCalledExactlyOnceWith(5, { message: "Three lanes" });
    expect(root.querySelector("textarea[data-code-editor]")).toBeNull();
    expect(buttons(root)).toEqual([]);
    expect(root.querySelector('section [role="status"]')?.textContent).toBe("Saving…");
    expect(document.activeElement).toBe(root.querySelector("section h3"));

    await act(async () => redraw({ ...COMMIT, preview: { ...COMMIT.preview } }));
    expect(buttons(root)).toEqual([]);

    await act(async () =>
      redraw({ ...COMMIT, preview: { ...COMMIT.preview, message: "Three lanes" } }),
    );
    expect(buttons(root)).toEqual(["Approve", "Edit", "Decline"]);
    expect(root.querySelector('section [role="status"]')).toBeNull();
  });

  test("a saved edit the stream has not redrawn reads the conversation again, its buttons still away", async () => {
    const card = chatItem(30, 30, "proposal", { ...COMMIT });
    const redrawn = chatItem(30, 31, "proposal", {
      ...COMMIT,
      preview: { ...COMMIT.preview, message: "Three lanes" },
    });
    stubChatApi({ items: [card] });
    vi.mocked(api.getAssistantItems)
      .mockResolvedValueOnce({ items: [card], turn: null })
      .mockResolvedValueOnce({ items: [card], turn: null })
      .mockResolvedValue({ items: [redrawn], turn: null });
    vi.spyOn(api, "getEditableProposal").mockResolvedValue(EDITABLE_COMMIT);
    vi.spyOn(api, "editProposal").mockResolvedValue({
      proposal_id: 5,
      status: "pending",
      card_item_id: 30,
      result: null,
    });
    const mounted = await mountInAssistant(null, { at: ASSISTANT_PATH });
    view = mounted.view;
    const root = mounted.view.container;
    for (let tries = 0; tries < 30 && !byText(root, "button", "Edit"); tries += 1) await settle();
    await click(byText(root, "button", "Edit"));
    await settle();
    await type(field(root, "Commit message"), "Three lanes");
    expect(api.getAssistantItems).toHaveBeenCalledTimes(1);
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "setInterval", "clearInterval"] });
    try {
      await click(byText(root, "button", "Save changes"));
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(buttons(root)).toEqual([]);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(15_000);
      });
      expect(api.getAssistantItems).toHaveBeenCalledTimes(2);
      expect(buttons(root)).toEqual([]);
      expect(root.textContent).not.toContain("Three lanes");

      await act(async () => {
        await vi.advanceTimersByTimeAsync(15_000);
      });
      expect(api.getAssistantItems).toHaveBeenCalledTimes(3);
      expect(root.textContent).toContain("Three lanes");
      expect(buttons(root)).toEqual(["Approve", "Edit", "Decline"]);
      expect(root.querySelector(`${CARD} [role="status"]`)).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  test("an editor still loading, or failed to load, keeps the focus in the card and ends on Escape", async () => {
    for (const answer of [
      () => new Promise<EditableProposal>(() => {}),
      () => Promise.reject(new ApiError(500, "the API failed")),
    ]) {
      vi.spyOn(api, "getEditableProposal").mockImplementation(answer);
      const root = await render(COMMIT);
      await click(byText(root, "button", "Edit"));
      await settle();
      expect(buttons(root)).toContain("Cancel");
      const heading = root.querySelector<HTMLElement>(`${CARD} h3`);
      expect(document.activeElement).toBe(heading);

      const frameEscape = vi.fn();
      const close = pushLayer(document.createElement("div"), frameEscape);
      try {
        await press("Escape", heading ?? document);
        expect(frameEscape).not.toHaveBeenCalled();
      } finally {
        close();
      }
      expect(buttons(root)).toEqual(["Approve", "Edit", "Decline"]);
      await view?.unmount();
      vi.restoreAllMocks();
    }
  });

  test("a failed Approve's error does not come back once the editor is left", async () => {
    vi.spyOn(api, "approveProposal").mockRejectedValue(new ApiError(0, "cannot reach the API"));
    vi.spyOn(api, "getEditableProposal").mockResolvedValue(EDITABLE_COMMIT);
    const root = await render(COMMIT);
    await click(byText(root, "button", "Approve"));
    await settle();
    expect(root.querySelector(`${CARD} [role="alert"]`)?.textContent).toContain(
      "cannot reach the API",
    );
    await click(byText(root, "button", "Edit"));
    await settle();
    await click(byText(root, "button", "Cancel"));
    expect(buttons(root)).toEqual(["Approve", "Edit", "Decline"]);
    expect(root.querySelector(`${CARD} [role="alert"]`)).toBeNull();
  });

  test("Edit reopened after a save waits for the stored text, not the text from before it", async () => {
    vi.spyOn(api, "editProposal").mockResolvedValue({
      proposal_id: 5,
      status: "pending",
      card_item_id: 40,
      result: null,
    });
    const { root, redraw } = await renderRedrawn();
    let stored: (value: EditableProposal) => void = () => {};
    vi.mocked(api.getEditableProposal)
      .mockResolvedValueOnce(EDITABLE_COMMIT)
      .mockReturnValue(
        new Promise((resolve) => {
          stored = resolve;
        }),
      );
    await click(byText(root, "button", "Edit"));
    await settle();
    await type(field(root, "Commit message"), "Three lanes");
    await click(byText(root, "button", "Save changes"));
    await settle();
    await act(async () =>
      redraw({ ...COMMIT, preview: { ...COMMIT.preview, message: "Three lanes" } }),
    );

    await click(byText(root, "button", "Edit"));
    await settle();
    expect(field(root, "Commit message")).toBeNull();
    await act(async () => {
      stored({
        ...EDITABLE_COMMIT,
        fields: EDITABLE_COMMIT.fields.map((one) =>
          one.key === "message" ? { ...one, value: "Three lanes" } : one,
        ),
      });
    });
    await settle();
    expect(field(root, "Commit message")?.value).toBe("Three lanes");
  });

  test("a refused save says why inside the card and keeps the editor open", async () => {
    for (const [status, message] of [
      [409, "The factorial branch moved since this card was drawn."],
      [422, "Commit message is longer than 200 characters."],
    ] as const) {
      vi.spyOn(api, "editProposal").mockRejectedValue(new ApiError(status, message, "refused"));
      const root = await renderEditing();
      await type(field(root, "Commit message"), "Three lanes");
      await click(byText(root, "button", "Save changes"));
      await settle();
      expect(root.querySelector('section [role="alert"]')?.textContent).toContain(message);
      expect(buttons(root)).toEqual(["Save changes", "Cancel"]);
      await type(field(root, "Commit message"), "Four lanes");
      expect(root.querySelector('[role="alert"]')).toBeNull();
      await view?.unmount();
      vi.restoreAllMocks();
    }
  });

  test("a card redrawn as decided while it is being edited leaves the editor", async () => {
    const { root, redraw } = await renderRedrawn();
    await click(byText(root, "button", "Edit"));
    await settle();
    expect(field(root, "Commit message")).not.toBeNull();
    await act(async () => redraw({ ...COMMIT, status: "expired" }));
    expect(root.textContent).toContain("Expired");
    expect(root.querySelector("textarea[data-code-editor]")).toBeNull();
    expect(buttons(root)).toEqual([]);
    expect(root.querySelector("[data-diff]")).not.toBeNull();
    expect(document.activeElement).toBe(root.querySelector("section h3"));
  });

  test("an edited proposal says so, and says who when it was the viewer", async () => {
    const edited = {
      ...RETRY,
      tool: "factorial_ticket_create",
      preview: {
        ...RETRY.preview,
        edited: { by: "ada@example.com", at: "2026-10-13T09:00:00Z", fields: ["title"] },
      },
    };
    vi.spyOn(api, "authMe").mockResolvedValue({ email: "ada@example.com" });
    let root = await render(edited);
    await settle();
    expect(root.textContent).toContain("Edited by you");
    await view?.unmount();

    vi.spyOn(api, "authMe").mockResolvedValue({ email: "bo@example.com" });
    root = await render(edited);
    await settle();
    expect(root.textContent).toContain("Edited");
    expect(root.textContent).not.toContain("Edited by you");
    await view?.unmount();

    root = await render({ ...RETRY, tool: "factorial_ticket_create" });
    expect(root.textContent).not.toContain("Edited");
  });

  test("a restart proposal on GitLab closes merge requests", async () => {
    const root = await render({
      ...RETRY,
      tool: "factorial_ticket_restart",
      title: "Restart a ticket on its lane's current process",
      preview: {
        ...RETRY.preview,
        pull_name: "merge request",
        close_prs: [
          {
            number: 5,
            url: "https://gitlab.example/g/app/-/merge_requests/5",
            head: "a",
            base: "b",
          },
        ],
      },
    });
    expect(root.textContent).toContain("Merge requests it closes");
  });

  test("a restart proposal shows the snapshot it moves to and what it removes", async () => {
    const root = await render({
      ...RETRY,
      tool: "factorial_ticket_restart",
      title: "Restart a ticket on its lane's current process",
      preview: {
        ...RETRY.preview,
        status: "running",
        process: "a1b2c3d → f0e1d2c",
        live_run: { step: "build", attempt: 2, kind: "agent" },
        parked_run: null,
        close_prs: [
          {
            number: 241,
            url: "https://github.com/acme/api/pull/241",
            head: "impl/212-hook",
            base: "spec/212-hook",
          },
        ],
        delete_branches: ["impl/212-hook", "spec/212-hook"],
        merged_outside: [
          {
            number: 230,
            url: "https://github.com/acme/api/pull/230",
            head: "spec/212-hook",
            base: "main",
          },
        ],
      },
    });
    expect(root.textContent).toContain("a1b2c3d → f0e1d2c");
    expect(root.textContent).toContain("build attempt 2");
    expect(root.textContent).toContain("Pull requests it closes");
    expect(root.querySelector('a[href="https://github.com/acme/api/pull/241"]')?.textContent).toBe(
      "#241",
    );
    const items = [...root.querySelectorAll("li")].map((li) => li.textContent);
    expect(items).toEqual(expect.arrayContaining(["impl/212-hook", "spec/212-hook"]));
    expect(root.textContent).toContain("Already merged");
    expect(root.querySelector('a[href="https://github.com/acme/api/pull/230"]')?.textContent).toBe(
      "#230",
    );
  });
});
