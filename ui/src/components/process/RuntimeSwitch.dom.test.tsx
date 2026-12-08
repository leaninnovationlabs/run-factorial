// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "../../api/client";
import type { ConfigCommitResult } from "../../api/types/config";
import type { Runtime } from "../../api/types/runtimes";
import { byText, choose, click, type Mounted, mount, settle } from "../../testDom";
import { RuntimeSwitch } from "./RuntimeSwitch";

let view: Mounted | null = null;
afterEach(async () => {
  await view?.unmount();
  view = null;
  vi.restoreAllMocks();
});

const HEAD = "a".repeat(40);
const PATH = ".factorial/processes/process-p.yaml";

async function switchTo(result: Partial<ConfigCommitResult>) {
  vi.spyOn(api, "listRuntimes").mockResolvedValue([{ slug: "fresh", name: "fresh" } as Runtime]);
  vi.spyOn(api, "readConfigBranchFile").mockResolvedValue({
    path: PATH,
    content: "kind: Process\nruntime: gone\n",
    head_sha: HEAD,
    blob_sha: "b".repeat(40),
  });
  const commit = vi
    .spyOn(api, "commitConfig")
    .mockResolvedValue({ sync_error: null, ...result } as ConfigCommitResult);
  const onSwitched = vi.fn();
  view = await mount(
    <QueryClientProvider client={new QueryClient()}>
      <RuntimeSwitch
        projectId={1}
        processKey="p"
        path={PATH}
        missingSlug="gone"
        onSwitched={onSwitched}
      />
    </QueryClientProvider>,
  );
  await settle();
  await choose(view.container.querySelector("select"), "fresh");
  await click(byText(view.container, "button", "Switch runtime"));
  await settle();
  return { commit, onSwitched };
}

describe("RuntimeSwitch", () => {
  it("commits against the head the file was read at", async () => {
    const { commit } = await switchTo({});
    expect(commit).toHaveBeenCalledWith(
      1,
      "kind: Process\nruntime: fresh\n",
      [],
      [],
      undefined,
      undefined,
      HEAD,
    );
  });

  it("shows the commit's sync error by the row", async () => {
    const { onSwitched } = await switchTo({ sync_error: "The sync could not reach GitHub." });
    expect(view?.container.textContent).toContain("The sync could not reach GitHub.");
    expect(onSwitched).toHaveBeenCalledOnce();
  });
});
