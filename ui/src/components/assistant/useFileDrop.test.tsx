// @vitest-environment happy-dom
import { act, useState } from "react";
import { afterEach, describe, expect, test, vi } from "vitest";
import { type Mounted, mount } from "../../testDom";
import { DropOverlay } from "./DropOverlay";
import { DROP_ZONE_ATTR, useFileDrop, useStrayDropGuard } from "./useFileDrop";

const png = new File([new Uint8Array([1])], "shot.png", { type: "image/png" });
let view: Mounted | null = null;
afterEach(async () => {
  await view?.unmount();
  view = null;
});

function Zone({ enabled, onFiles }: { enabled: boolean; onFiles: (files: File[]) => void }) {
  const [zone, setZone] = useState<HTMLDivElement | null>(null);
  const isOver = useFileDrop(zone, { enabled, onFiles });
  return (
    <div ref={setZone} id="zone">
      {isOver ? "over" : "idle"}
      {isOver && <DropOverlay />}
    </div>
  );
}

function drag(type: string, types: string[] = ["Files"], extra: object = {}) {
  const event = new Event(type, { bubbles: true, cancelable: true });
  const dataTransfer = { types, files: [png], dropEffect: "none" };
  Object.defineProperty(event, "dataTransfer", { value: dataTransfer });
  Object.assign(event, extra);
  return event;
}

async function fire(target: EventTarget, event: Event) {
  await act(async () => {
    target.dispatchEvent(event);
  });
  return event;
}

async function setup(enabled = true) {
  const onFiles = vi.fn();
  view = await mount(<Zone enabled={enabled} onFiles={onFiles} />);
  const zone = view.container.querySelector("#zone") as HTMLElement;
  return { zone, onFiles, text: () => (zone.textContent?.startsWith("over") ? "over" : "idle") };
}

describe("useFileDrop", () => {
  test("marks the zone", async () => {
    const { zone } = await setup();
    expect(zone.hasAttribute(DROP_ZONE_ATTR)).toBe(true);
  });

  test("overlay_sits_on_an_opaque_surface", async () => {
    const { zone } = await setup();
    await fire(zone, drag("dragenter"));
    const overlay = zone.querySelector("[data-assistant-drop-overlay]");
    expect(overlay?.classList.contains("bg-surface-overlay")).toBe(true);
  });

  test("dragenter_with_files_shows_overlay", async () => {
    const { zone, text } = await setup();
    await fire(zone, drag("dragenter"));
    expect(text()).toBe("over");
    const over = await fire(zone, drag("dragover"));
    expect(over.defaultPrevented).toBe(true);
  });

  test("text_drag_is_left_alone", async () => {
    const { zone, text } = await setup();
    const e = await fire(zone, drag("dragenter", ["text/plain"]));
    expect(e.defaultPrevented).toBe(false);
    expect(text()).toBe("idle");
  });

  test("drop_calls_onFiles_and_hides", async () => {
    const { zone, onFiles, text } = await setup();
    await fire(zone, drag("dragenter"));
    const e = await fire(zone, drag("drop"));
    expect(e.defaultPrevented).toBe(true);
    expect(onFiles).toHaveBeenCalledWith([png]);
    expect(text()).toBe("idle");
  });

  test("disabled_drop_is_prevented_but_attaches_nothing", async () => {
    const { zone, onFiles, text } = await setup(false);
    await fire(zone, drag("dragenter"));
    expect(text()).toBe("idle");
    const e = await fire(zone, drag("drop"));
    expect(e.defaultPrevented).toBe(true);
    expect(onFiles).not.toHaveBeenCalled();
  });

  test("a_file_dragged_from_the_page_attaches", async () => {
    const { zone, onFiles, text } = await setup();
    await fire(document, new Event("dragstart", { bubbles: true }));
    await fire(zone, drag("dragenter"));
    expect(text()).toBe("over");
    const e = await fire(zone, drag("drop"));
    expect(e.defaultPrevented).toBe(true);
    expect(onFiles).toHaveBeenCalledWith([png]);
  });

  test("window_dragleave_with_null_relatedTarget_resets", async () => {
    const { zone, text } = await setup();
    await fire(zone, drag("dragenter"));
    await fire(window, drag("dragleave", ["Files"], { relatedTarget: null }));
    expect(text()).toBe("idle");
  });

  test("leave_into_a_child_keeps_overlay", async () => {
    const { zone, text } = await setup();
    await fire(zone, drag("dragenter"));
    const child = zone.querySelector("[data-assistant-drop-overlay]") as Element;
    await fire(child, drag("dragenter"));
    await fire(zone, drag("dragleave", ["Files"], { relatedTarget: child }));
    expect(text()).toBe("over");
  });

  test("window_exit_after_overlay_mount_resets", async () => {
    const { zone, text } = await setup();
    await fire(zone, drag("dragenter"));
    const overlay = zone.querySelector("[data-assistant-drop-overlay]") as Element;
    await fire(overlay, drag("dragenter"));
    await fire(zone, drag("dragleave", ["Files"], { relatedTarget: overlay }));
    expect(text()).toBe("over");
    await fire(overlay, drag("dragleave", ["Files"], { relatedTarget: null }));
    expect(text()).toBe("idle");
  });

  test("leave_to_outside_resets", async () => {
    const { zone, text } = await setup();
    await fire(zone, drag("dragenter"));
    await fire(zone, drag("dragleave", ["Files"], { relatedTarget: document.body }));
    expect(text()).toBe("idle");
  });

  test("counter_keeps_overlay_on_null_related_target", async () => {
    const { zone, text } = await setup();
    await fire(zone, drag("dragenter"));
    const child = zone.querySelector("[data-assistant-drop-overlay]") as Element;
    await fire(child, drag("dragenter"));
    await fire(zone, drag("dragleave", ["Files"], { relatedTarget: null }));
    expect(text()).toBe("over");
    await fire(zone, drag("dragleave", ["Files"], { relatedTarget: null }));
    expect(text()).toBe("idle");
  });

  test("drop_on_overlay_calls_onFiles_once", async () => {
    const { zone, onFiles, text } = await setup();
    await fire(zone, drag("dragenter"));
    const overlay = zone.querySelector("[data-assistant-drop-overlay]") as Element;
    const over = await fire(overlay, drag("dragover"));
    expect(over.defaultPrevented).toBe(true);
    const dropped = await fire(overlay, drag("drop"));
    expect(dropped.defaultPrevented).toBe(true);
    expect(onFiles).toHaveBeenCalledExactlyOnceWith([png]);
    expect(text()).toBe("idle");
  });

  test("a_zone_that_mounts_later_gets_listeners", async () => {
    const onFiles = vi.fn();
    function Later({ shown }: { shown: boolean }) {
      const [zone, setZone] = useState<HTMLDivElement | null>(null);
      const isOver = useFileDrop(zone, { enabled: true, onFiles });
      return shown ? (
        <div ref={setZone} id="later">
          {isOver ? "over" : "idle"}
        </div>
      ) : null;
    }
    view = await mount(<Later shown={false} />);
    await view.rerender(<Later shown />);
    const zone = view.container.querySelector("#later") as HTMLElement;
    expect(zone.hasAttribute(DROP_ZONE_ATTR)).toBe(true);
    await fire(zone, drag("dragenter"));
    expect(zone.textContent).toBe("over");
  });

  test("disabling_mid_drag_hides_overlay", async () => {
    const { zone, text } = await setup();
    await fire(zone, drag("dragenter"));
    await view?.rerender(<Zone enabled={false} onFiles={() => {}} />);
    await fire(zone, drag("dragover"));
    expect(text()).toBe("idle");
  });
});

describe("useStrayDropGuard", () => {
  function Guarded() {
    useStrayDropGuard();
    return (
      <>
        <Zone enabled onFiles={() => {}} />
        <p id="outside">page</p>
      </>
    );
  }

  test("a_file_dropped_outside_any_zone_goes_nowhere", async () => {
    view = await mount(<Guarded />);
    const outside = view.container.querySelector("#outside") as HTMLElement;
    const over = await fire(outside, drag("dragover"));
    expect(over.defaultPrevented).toBe(true);
    expect((over as DragEvent).dataTransfer?.dropEffect).toBe("none");
    const dropped = await fire(outside, drag("drop"));
    expect(dropped.defaultPrevented).toBe(true);
  });

  test("ignores_a_drag_a_zone_already_handled", async () => {
    view = await mount(<Guarded />);
    const outside = view.container.querySelector("#outside") as HTMLElement;
    const handled = drag("dragover");
    outside.addEventListener("dragover", (event) => {
      event.preventDefault();
      const transfer = (event as DragEvent).dataTransfer;
      if (transfer) transfer.dropEffect = "copy";
    });
    await fire(outside, handled);
    expect((handled as DragEvent).dataTransfer?.dropEffect).toBe("copy");
  });

  test("a_file_dropped_on_a_zone_nothing_listens_to_goes_nowhere", async () => {
    view = await mount(<Guarded />);
    const unheard = document.createElement("div");
    unheard.setAttribute(DROP_ZONE_ATTR, "");
    view.container.append(unheard);
    const stray = await fire(unheard, drag("drop"));
    expect(stray.defaultPrevented).toBe(true);
  });

  test("a_file_dropped_on_a_disabled_zone_goes_nowhere", async () => {
    function Disabled() {
      useStrayDropGuard();
      return <Zone enabled={false} onFiles={() => {}} />;
    }
    view = await mount(<Disabled />);
    const zone = view.container.querySelector("#zone") as HTMLElement;
    const over = await fire(zone, drag("dragover"));
    expect((over as DragEvent).dataTransfer?.dropEffect).toBe("none");
    const dropped = await fire(zone, drag("drop"));
    expect(dropped.defaultPrevented).toBe(true);
  });

  test("words_dragged_outside_and_drops_on_a_zone_are_left_to_their_owners", async () => {
    view = await mount(<Guarded />);
    const outside = view.container.querySelector("#outside") as HTMLElement;
    const words = await fire(outside, drag("drop", ["text/plain"]));
    expect(words.defaultPrevented).toBe(false);
    const zone = view.container.querySelector("#zone") as HTMLElement;
    await fire(zone, drag("dragenter"));
    const over = await fire(zone, drag("dragover"));
    expect((over as DragEvent).dataTransfer?.dropEffect).toBe("copy");
  });
});
