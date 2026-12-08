// @vitest-environment happy-dom
/** The proposal's edit form, drawn in its card: the fields the server offers, and a save it checks. */

import { act } from "react";
import { afterEach, describe, expect, test, vi } from "vitest";
import { api } from "../../../api/client";
import { ApiError } from "../../../api/http";
import type { EditableProposal } from "../../../api/types/assistant";
import { byText, click, type Mounted, press, settle, type } from "../../../testDom";
import { pushLayer } from "../../ui/layers";
import { mountInAssistant } from "../testFakes";
import { ProposalEditForm } from "./ProposalEditForm";

let view: Mounted | null = null;

afterEach(async () => {
  await view?.unmount();
  view = null;
  vi.restoreAllMocks();
});

const CREATE: EditableProposal = {
  proposal_id: 5,
  tool: "factorial_ticket_create",
  fields: [
    {
      key: "title",
      label: "Title",
      kind: "line",
      value: "Retry the webhook",
      path: null,
      nullable: false,
      max_length: 256,
    },
    {
      key: "body",
      label: "Body",
      kind: "text",
      value: "It fails at night.",
      path: null,
      nullable: false,
      max_length: 60000,
    },
    {
      key: "assignee",
      label: "Assignee",
      kind: "line",
      value: "ada",
      path: null,
      nullable: true,
      max_length: null,
    },
  ],
};

const COMMIT: EditableProposal = {
  proposal_id: 6,
  tool: "factorial_config_commit",
  fields: [
    {
      key: "content",
      label: "Process",
      kind: "code",
      value: "name: standard\n",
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

async function render(editable: EditableProposal, onDone = vi.fn(), onSaved = vi.fn()) {
  vi.spyOn(api, "getEditableProposal").mockResolvedValue(editable);
  const mounted = await mountInAssistant(
    <ProposalEditForm
      proposalId={editable.proposal_id}
      heading={{ current: null }}
      expiry={<span>Expires soon</span>}
      onDone={onDone}
      onSaved={onSaved}
    />,
  );
  view = mounted.view;
  await settle();
  return { root: mounted.view.container, onDone, onSaved };
}

function input(root: ParentNode, label: string) {
  const named = [...root.querySelectorAll("label")].find(
    (element) => element.textContent?.trim() === label,
  );
  const control = named ? document.getElementById(named.htmlFor) : null;
  return control instanceof HTMLInputElement || control instanceof HTMLTextAreaElement
    ? control
    : null;
}

describe("ProposalEditForm", () => {
  test("each kind of field draws in its own control", async () => {
    const { root } = await render(COMMIT);
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    const code = root.querySelector<HTMLTextAreaElement>("textarea[data-code-editor]");
    expect(code?.getAttribute("aria-label")).toBe(".factorial/processes/process-standard.yaml");
    expect(code?.value).toBe("name: standard\n");
    expect(input(root, "Commit message")).toBeInstanceOf(HTMLInputElement);
    await view?.unmount();

    const created = await render(CREATE);
    const body = input(created.root, "Body");
    expect(body).toBeInstanceOf(HTMLTextAreaElement);
    expect(body?.hasAttribute("data-code-editor")).toBe(false);
    expect(input(created.root, "Title")).toBeInstanceOf(HTMLInputElement);
  });

  test("the first field takes the focus once the fields load", async () => {
    const { root } = await render(COMMIT);
    expect(document.activeElement).toBe(root.querySelector("textarea[data-code-editor]"));
    await view?.unmount();

    const created = await render(CREATE);
    expect(document.activeElement).toBe(input(created.root, "Title"));
  });

  test("Save stays unavailable until a field changes, then sends only what changed", async () => {
    const edit = vi.spyOn(api, "editProposal").mockResolvedValue({
      proposal_id: 5,
      status: "pending",
      card_item_id: 40,
      result: null,
    });
    const { root } = await render(CREATE);
    const save = byText(root, "button", "Save changes");
    expect(save?.getAttribute("aria-disabled")).toBe("true");
    await click(save);
    expect(edit).not.toHaveBeenCalled();

    await type(input(root, "Title"), "Retry the webhook at night");
    await type(input(root, "Assignee"), "");
    expect(byText(root, "button", "Save changes")?.getAttribute("aria-disabled")).toBeNull();
    await click(byText(root, "button", "Save changes"));
    await settle();
    expect(edit).toHaveBeenCalledExactlyOnceWith(5, {
      title: "Retry the webhook at night",
      assignee: null,
    });
  });

  test("a refused save says why in the form and keeps what was typed", async () => {
    vi.spyOn(api, "editProposal").mockRejectedValue(
      new ApiError(
        409,
        "The factorial branch moved since this card was drawn. Ask the assistant to draft it again.",
        "proposal_moved",
      ),
    );
    const { root, onDone } = await render(COMMIT);
    await type(input(root, "Commit message"), "Three lanes");
    await click(byText(root, "button", "Save changes"));
    await settle();
    expect(root.querySelector('[role="alert"]')?.textContent).toContain(
      "The factorial branch moved since this card was drawn.",
    );
    expect(onDone).not.toHaveBeenCalled();
    expect(input(root, "Commit message")?.value).toBe("Three lanes");
  });

  test("a refusal clears once the person types again", async () => {
    vi.spyOn(api, "editProposal").mockRejectedValue(
      new ApiError(400, "Commit message is longer than 200 characters.", "invalid"),
    );
    const { root } = await render(COMMIT);
    await type(input(root, "Commit message"), "Three lanes");
    await click(byText(root, "button", "Save changes"));
    await settle();
    const alert = () => root.querySelector('[role="alert"]');
    expect(alert()?.textContent).toContain("longer than 200 characters");
    await type(input(root, "Commit message"), "Four lanes");
    expect(alert()).toBeNull();
  });

  test("a saved edit is done", async () => {
    vi.spyOn(api, "editProposal").mockResolvedValue({
      proposal_id: 5,
      status: "pending",
      card_item_id: 40,
      result: null,
    });
    const { root, onDone, onSaved } = await render(CREATE);
    await type(input(root, "Body"), "It fails at noon.");
    await click(byText(root, "button", "Save changes"));
    await settle();
    expect(onSaved).toHaveBeenCalledOnce();
    expect(onDone).not.toHaveBeenCalled();
  });

  test("Cancel is done without a request", async () => {
    const edit = vi.spyOn(api, "editProposal");
    const { root, onDone } = await render(CREATE);
    await type(input(root, "Title"), "Something else");
    await click(byText(root, "button", "Cancel"));
    expect(onDone).toHaveBeenCalledOnce();
    expect(edit).not.toHaveBeenCalled();
  });

  test("Cancel does nothing while a save is on its way", async () => {
    vi.spyOn(api, "editProposal").mockReturnValue(new Promise(() => {}));
    const { root, onDone } = await render(CREATE);
    await type(input(root, "Title"), "Something else");
    await click(byText(root, "button", "Save changes"));
    await settle();
    const cancel = byText(root, "button", "Cancel");
    expect(cancel?.getAttribute("aria-disabled")).toBe("true");
    await click(cancel);
    expect(onDone).not.toHaveBeenCalled();
  });

  test("the fields take no typing while a save is on its way, and the save still ends editing", async () => {
    let answer: (value: Awaited<ReturnType<typeof api.editProposal>>) => void = () => {};
    vi.spyOn(api, "editProposal").mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const { root, onSaved } = await render(COMMIT);
    await type(input(root, "Commit message"), "Three lanes");
    await click(byText(root, "button", "Save changes"));
    await settle();
    const code = root.querySelector<HTMLTextAreaElement>("textarea[data-code-editor]");
    expect(code?.readOnly).toBe(true);
    expect(input(root, "Commit message")?.readOnly).toBe(true);
    await type(input(root, "Commit message"), "Four lanes");
    expect(input(root, "Commit message")?.value).toBe("Three lanes");
    await act(async () => {
      answer({ proposal_id: 6, status: "pending", card_item_id: 40, result: null });
    });
    await settle();
    expect(onSaved).toHaveBeenCalledOnce();
  });

  test("Escape while a save is on its way is spent and leaves the editor open", async () => {
    vi.spyOn(api, "editProposal").mockReturnValue(new Promise(() => {}));
    const { root, onDone } = await render(CREATE);
    await type(input(root, "Title"), "Something else");
    await click(byText(root, "button", "Save changes"));
    await settle();
    const spent = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    await act(async () => {
      input(root, "Title")?.dispatchEvent(spent);
    });
    expect(spent.defaultPrevented).toBe(true);
    expect(onDone).not.toHaveBeenCalled();
  });

  test("Escape with nothing changed ends editing", async () => {
    const { root, onDone } = await render(CREATE);
    await press("Escape", input(root, "Title") ?? document);
    expect(onDone).toHaveBeenCalledOnce();
  });

  test("Escape with a change keeps the editor and what was typed", async () => {
    const { root, onDone } = await render(CREATE);
    await type(input(root, "Title"), "Something else");
    await press("Escape", input(root, "Title") ?? document);
    expect(onDone).not.toHaveBeenCalled();
    expect(input(root, "Title")?.value).toBe("Something else");
  });

  test("Escape in the editor is spent there, so the frame around it stays open", async () => {
    const { root } = await render(CREATE);
    const spent = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    await act(async () => {
      input(root, "Title")?.dispatchEvent(spent);
    });
    expect(spent.defaultPrevented).toBe(true);

    // The frame is a layer, which leaves an Escape a control inside it has spent.
    const frameEscape = vi.fn();
    const close = pushLayer(document.createElement("div"), frameEscape);
    try {
      await press("Escape", input(root, "Title") ?? document);
      await type(input(root, "Title"), "Something else");
      await press("Escape", input(root, "Title") ?? document);
      expect(frameEscape).not.toHaveBeenCalled();
    } finally {
      close();
    }
  });

  test("a file's path breaks only after a slash, and reads the same", async () => {
    const { root } = await render(COMMIT);
    const path = ".factorial/processes/process-standard.yaml";
    const label = [...root.querySelectorAll("p")].find((p) => p.textContent === path);
    expect(label).toBeDefined();
    const drawn = (node: Node): string =>
      node.nodeName === "WBR"
        ? "|"
        : node.nodeType === 3
          ? (node.textContent ?? "")
          : [...node.childNodes].map(drawn).join("");
    expect(label && drawn(label)).toBe(".factorial/|processes/|process-standard.yaml");
    expect(label?.className).not.toContain("break-all");
  });
});
