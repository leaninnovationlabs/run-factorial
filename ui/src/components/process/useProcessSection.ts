import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useCan } from "../../api/organizationQueries";
import {
  keys,
  useChangePermits,
  useImportProcesses,
  useProcessVersionAgents,
  useProcessVersionDetail,
  useSetDefaultProcess,
  useSyncProcessVersions,
} from "../../api/queries";
import type { EditorDraftPayload } from "../../api/types/assistant";
import type { ReadinessItem } from "../../api/types/config";
import type { ConfigAdoption, ProjectDetail } from "../../api/types/projects";
import { useFocusMode } from "../shell/focusMode";
import { prefersReducedMotion, useDismissible } from "../ui";
import { branchState } from "./BranchNotice";
import type { GalleryChoice, GalleryMode } from "./ConfigGallery";
import { hasPendingEdits } from "./pendingEdits";
import { permitting } from "./runtimePermit";
import { useEditorDraft, useFileHandoff } from "./useEditorDraft";

/** Every hook and piece of state `ProcessSection` holds, in the order it calls them. */
export function useProcessSection({
  project,
  branch,
  notConnected,
  unreachable,
  onFullPage,
}: {
  project: ProjectDetail;
  branch?: ReadinessItem;
  notConnected: boolean;
  unreachable?: ReadinessItem;
  onFullPage?: (on: boolean) => void;
}) {
  /** Which lane the section is showing. A project has several, so the graph and the editor have
   *  to agree about which one they are for. Null means the project default when there is one. */
  const [chosenProcess, setProcess] = useState<string | null>(null);
  /**
   * A draft that survived a previous visit does not reopen the editor by itself — an editor that
   * takes over the page on arrival is a different thing from a pane that was still where you left
   * it.
   */
  const [editing, setEditing] = useState(false);
  /**
   * The process the editor was opened on; null is one not written yet. Held while the editor is
   * open and never read from the live project: a commit from the editor can retire that process
   * or add one that sorts before it, and an editor that followed the section's own pick would
   * show one process's text under another's name and save its drafts under the wrong key.
   */
  const [editingKey, setEditingKey] = useState<string | null>(null);
  const canManage = useCan("projects:manage");
  const setDefault = useSetDefaultProcess(project.id);
  const [selectedNode, selectNode] = useState<string | null>(null);

  const lane =
    project.processes.find((entry) => entry.process_key === chosenProcess) ??
    project.processes.find((entry) => entry.is_default) ??
    project.processes[0];
  const processKey = lane?.process_key ?? null;
  // The row's ID, not its commit: the routes and the cache key on it, and it is shorter.
  const shown = lane?.latest;
  const detail = useProcessVersionDetail(project.id, shown?.id);
  const agents = useProcessVersionAgents(project.id, shown?.id, true);
  const graphContent = detail.data?.content ?? null;

  const [gallery, setGallery] = useState<GalleryMode | null>(null);
  /** The editor is open on a lane that does not exist yet: a gallery pick (`text`), or the draft
   *  one left behind (no `text`). */
  const [opening, setOpening] = useState<{ text?: string; title?: string } | null>(null);
  /** A skill's or MCP server's file a chip asked the editor to open on. */
  const [fileToOpen, setFileToOpen] = useState<string | null>(null);
  /** The assistant's draft the editor opens on (`useEditorDraft`); `taken` counts them, so a draft
   *  taken while the editor is open starts it afresh. */
  const [handed, setHanded] = useState<{ draft: EditorDraftPayload; taken: number } | null>(null);
  const handoff = useEditorDraft(project);
  const replacing = handoff.draft !== null && hasPendingEdits(project.id, handoff.lane);

  function takeDraft() {
    const { draft, lane } = handoff;
    if (!draft) return;
    if (lane === null) {
      setOpening({});
    } else {
      setProcess(lane);
      setOpening(null);
    }
    setFileToOpen(null);
    setHanded((previous) => ({ draft, taken: (previous?.taken ?? 0) + 1 }));
    setEditingKey(lane);
    setEditing(true);
    handoff.done();
  }
  // biome-ignore lint/correctness/useExhaustiveDependencies: a draft arriving is the event
  useEffect(() => {
    if (canManage && !notConnected && handoff.draft && !replacing) takeDraft();
  }, [handoff.draft, canManage]);

  function closeEditor() {
    setEditing(false);
    setOpening(null);
    setFileToOpen(null);
    setLineToOpen((previous) => ({ line: null, opened: previous.opened }));
    setHanded(null);
  }

  useEffect(() => {
    onFullPage?.(editing);
  }, [editing, onFullPage]);
  useFocusMode(editing);
  // A page left with the editor open must not stay without its header.
  useEffect(() => () => onFullPage?.(false), [onFullPage]);

  const importer = useImportProcesses(project.id);
  const sync = useSyncProcessVersions(project.id);
  const [reviewing, setReviewing] = useState(false);
  const [history, setHistory] = useState(false);
  const [adoption, setAdoption] = useState<ConfigAdoption | null>(null);
  const [syncShown, dismissSync] = useDismissible(sync.data);
  const [adoptionShown, dismissAdoption] = useDismissible(adoption?.sync);
  useEffect(() => {
    if (sync.isPending) setAdoption(null);
  }, [sync.isPending]);
  const queryClient = useQueryClient();
  const reported = branchState(branch);
  // An import that just landed outranks a probe read before it: the branch exists, and the row is
  // catching up. Once the row moves, the import's word is no longer needed.
  const state = reported === "missing" && importer.isSuccess ? "checking" : reported;
  const canReview = state === "unknown-head";
  const review = canManage && canReview ? () => setReviewing(true) : undefined;
  useEffect(() => {
    if (reported !== "missing" && importer.isSuccess) importer.reset();
  }, [reported, importer]);
  // The builder commits to the branch, so with none, or one it will not build on, an editor would
  // only end in a refused commit: the notice says how to fix the branch, and Edit waits for it.
  const editBlocked = notConnected
    ? unreachable
      ? "Fix the GitHub connection first"
      : "Connect GitHub first"
    : state === "missing"
      ? "Create the branch first"
      : state === "unknown-head"
        ? "Adopt the head first"
        : undefined;
  /** A config file a reply linked to (`?file=`), with its line. `opened` counts them, so a link
   *  followed while the editor is open starts it afresh on that file. */
  const fileHandoff = useFileHandoff();
  const [lineToOpen, setLineToOpen] = useState<{ line: number | null; opened: number }>({
    line: null,
    opened: 0,
  });
  const fileEditable = !notConnected && !(canManage && editBlocked);
  // Drafts key on the lane, so another lane's edits survive; still, the editor leaves them for
  // this one, and the person should know before it does.
  const unsavedElsewhere =
    canManage && fileHandoff.file !== null
      ? [null, ...project.processes.map((entry) => entry.process_key)].find(
          (key) => key !== processKey && hasPendingEdits(project.id, key),
        )
      : undefined;

  function takeFile() {
    const { file, line } = fileHandoff;
    if (!file) return;
    setOpening(null);
    setHanded(null);
    setFileToOpen(file);
    setLineToOpen((previous) => ({ line, opened: previous.opened + 1 }));
    setEditingKey(processKey);
    setEditing(true);
    fileHandoff.done();
  }
  // biome-ignore lint/correctness/useExhaustiveDependencies: a file arriving is the event
  useEffect(() => {
    if (fileHandoff.file && fileEditable && unsavedElsewhere === undefined) takeFile();
  }, [fileHandoff.file, fileHandoff.line, fileEditable]);

  // Nothing to show and nothing to edit onto: the gallery is the section until a branch exists.
  const forced = canManage && state === "missing" && project.processes.length === 0;
  const mode: GalleryMode | null = forced ? "branch-missing" : gallery;
  const permits = useChangePermits(project.id);

  /** A gallery opened or closed starts clean: an earlier attempt's failure is not this one's. */
  function showGallery(next: GalleryMode | null) {
    importer.reset();
    permits.reset();
    setGallery(next);
  }

  // The section can grow, shrink or move while the editor replaces it — a gallery becomes a lane,
  // a commit syncs a new version — so on the way back its top is put where a reader looks, unless
  // it is already there.
  const root = useRef<HTMLDivElement>(null);
  const wasEditing = useRef(false);
  useEffect(() => {
    if (editing) {
      wasEditing.current = true;
      return;
    }
    if (!wasEditing.current) return;
    wasEditing.current = false;
    // The ledger's wrapper, not this body: it carries the section's title and scroll margin.
    const anchor = root.current?.closest<HTMLElement>("[id^='readiness-']") ?? root.current;
    if (!anchor) return;
    const { top } = anchor.getBoundingClientRect();
    if (top < 0 || top > window.innerHeight / 3) {
      anchor.scrollIntoView({
        block: "start",
        behavior: prefersReducedMotion() ? "auto" : "smooth",
      });
    }
  }, [editing]);

  /** Imports what the gallery picked, committed as it stands: every lane of a template under the
   *  name it takes by default and on the runtime picked. A lane opens in the editor afterwards
   *  for anything to change. */
  async function importChoice(choice: GalleryChoice) {
    const processes = choice.lanes;
    permits.reset();
    try {
      await importer.mutateAsync({ seed: mode === "branch-missing", processes });
    } catch {
      // The failure is drawn from `importer.error`. Most likely the branch appeared meanwhile, or
      // some lanes landed before one failed: re-read it, so the section shows what is there.
      setGallery(null);
      await queryClient.invalidateQueries({ queryKey: keys.projectReadiness(project.id) });
      return;
    }
    // Only once every lane landed: a failed import must not leave a permit behind. A refusal here
    // is drawn from `permits.error`, and the lanes stay.
    if (choice.permit.length > 0) {
      await permits.mutateAsync(permitting(choice.permit)).catch(() => {});
    }
    setGallery(null);
    const [first] = processes;
    if (first) setProcess(first.name);
  }

  // A failure stays on this mutation until the next press of Sync config. Commit and sync is a
  // different request, so an import's parse error was still on screen after the branch moved.
  // The sentence belongs to the snapshot that was showing when the request failed. Tracked here
  // rather than in `SyncMessages`, which the editor unmounts while it takes over the page.
  const syncFailure = useRef<{ error: unknown; sha: string | undefined } | null>(null);
  const recorded = syncFailure.current?.error ?? null;
  if (sync.error !== recorded) {
    syncFailure.current = sync.error ? { error: sync.error, sha: shown?.source_commit_sha } : null;
  }
  const syncError = syncFailure.current?.sha === shown?.source_commit_sha ? sync.error : null;

  const hasLane = shown !== undefined;
  const pendingNew = canManage && hasPendingEdits(project.id, null);

  return {
    handoff,
    editing,
    handed,
    lineToOpen,
    editingKey,
    opening,
    fileToOpen,
    canManage,
    closeEditor,
    mode,
    importer,
    permits,
    importChoice,
    forced,
    showGallery,
    processKey,
    editBlocked,
    setProcess,
    selectNode,
    graphContent,
    agents,
    selectedNode,
    setFileToOpen,
    setEditingKey,
    setEditing,
    shown,
    lane,
    setDefault,
    history,
    setHistory,
    reviewing,
    setReviewing,
    sync,
    setAdoption,
    fileHandoff,
    fileEditable,
    unsavedElsewhere,
    takeFile,
    replacing,
    takeDraft,
    root,
    review,
    hasLane,
    pendingNew,
    setOpening,
    state,
    adoption,
    syncShown,
    dismissSync,
    adoptionShown,
    dismissAdoption,
    syncError,
  };
}
