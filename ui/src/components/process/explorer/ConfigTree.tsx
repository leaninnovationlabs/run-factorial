/**
 * The `.factorial/` explorer: the left pane of the config drawer, purely presentational.
 * `expanded`, the selection sets and the open path all arrive as props and every change goes out
 * through a callback, which is what makes this renderable with `renderToString` — folding is
 * exercised by rendering twice with different props, never by a click.
 *
 * It draws two overlapping populations at once, and the badges are how they stay distinguishable:
 * a file the branch HAS is edited in place and drawn as modified, a file the commit WOULD
 * WRITE is tickable, and a manifest about to become a comments-only stub is called out before the
 * commit exists. That last one is decided IN here rather than handed down:
 * `.factorial/agents/<name>/agent.yaml` unticked is exactly the file `config/scaffold/assemble.py`
 * replaces with its stub template — never derived from a variant's `offered`/`default_on`, which
 * says what the catalog COULD write, not what this selection will.
 *
 * A file staged for deletion stays in the tree, struck through, with the way to put it back: a
 * row that vanished would leave nothing to restore until the commit had already been made.
 *
 * The retired `agents` readiness row lived as one paragraph of prose about every agent at once.
 * Its verdict is now `ConfigFile.warning`, drawn on the manifest it is about.
 *
 * A file the checks found problems in carries a mark for them, and so does every folder above it,
 * so a folded folder still says where to look. A name's ink stays the commit's: a problem is a
 * mark beside the name, as an unusable manifest's is, and never a colour that could read as
 * "deleted".
 */

import {
  Button,
  Checkbox,
  cx,
  DropdownMenu,
  Icon,
  IconButton,
  InlineMessage,
  type MenuEntry,
  ServerText,
  Tooltip,
} from "../../ui";
import type { Problem } from "../problems";
import { repoLockReason } from "./repoEdits";
import {
  buildTree,
  type ChangeKind,
  changeOf,
  EMPTY,
  type ExplorerFile,
  isSelectable,
  pathsUnder,
  selectableUnder,
  type TreeNode,
  tickOf,
} from "./tree";

export interface ConfigTreeProps {
  files: ExplorerFile[];
  expanded: Set<string>;
  selected: Set<string>;
  edited: Set<string>;
  stale: Set<string>;
  /** Repo files the commit would rewrite. Empty in the read-only drawer, where no
   *  commit is coming and every row is just what the commit holds. */
  modified?: Set<string>;
  /** Files the commit creates that no tick governs: a new lane's own process file. */
  created?: Set<string>;
  /** Folders made in the editor that hold no file yet. */
  folders?: string[];
  /** Files staged for deletion: the next commit removes them. */
  deleted?: Set<string>;
  /** Files a Delete may take (`deletablePaths`). */
  deletable?: Set<string>;
  /** The path whose body the right pane is showing. */
  openPath: string | null;
  /** Absent in the read-only drawer, where nothing is tickable and no commit is coming. */
  onToggle?: (paths: string[], on: boolean) => void;
  onExpand: (path: string, open: boolean) => void;
  onOpen: (path: string) => void;
  /** Absent in the read-only drawer. */
  onDelete?: (paths: string[]) => void;
  onRestore?: (paths: string[]) => void;
  /** The entries of a folder row's menu; a folder with none draws no menu. */
  menuFor?: (node: TreeNode) => MenuEntry[];
  /** A right-click on a folder row that has a menu, with the pointer's place in the window. */
  onContextMenu?: (node: TreeNode, at: { x: number; y: number }) => void;
  /** What the checks found in each file, by path (`problemsByFile`). */
  problems?: ReadonlyMap<string, Problem[]>;
}

function isAgentManifest(file: ExplorerFile): boolean {
  return /\/agents\/[^/]+\/agent\.yaml$/.test(file.path);
}

function fileIcon(name: string, change: ChangeKind | null) {
  return (
    <Icon
      glyph={name.endsWith(".md") ? "file-markdown" : "file-yaml"}
      className={change ? CHANGE_INK[change] : "text-icon-subtle"}
    />
  );
}

export function ConfigTree({
  files,
  expanded,
  selected,
  edited,
  stale,
  modified = EMPTY,
  created = EMPTY,
  folders = [],
  deleted = EMPTY,
  deletable = EMPTY,
  openPath,
  onToggle,
  onExpand,
  onOpen,
  onDelete,
  onRestore,
  menuFor,
  onContextMenu,
  problems = NO_PROBLEMS,
}: ConfigTreeProps) {
  const roots = buildTree(files, folders);
  // With nothing to tick, no row reserves a checkbox slot: an empty slot reads as a gap.
  const checkSlot = Boolean(onToggle) && roots.some((node) => selectableUnder(node).length > 0);
  return (
    <div className="text-body">
      <ul>
        {roots.map((node) => (
          <TreeRow
            key={node.path}
            node={node}
            depth={0}
            expanded={expanded}
            selected={selected}
            edited={edited}
            stale={stale}
            modified={modified}
            created={created}
            deleted={deleted}
            deletable={deletable}
            openPath={openPath}
            onToggle={onToggle}
            checkSlot={checkSlot}
            onExpand={onExpand}
            onOpen={onOpen}
            onDelete={onDelete}
            onRestore={onRestore}
            menuFor={menuFor}
            onContextMenu={onContextMenu}
            problems={problems}
          />
        ))}
      </ul>
    </div>
  );
}

/** One level of nesting. Every row starts its depth's indent with a chevron-wide slot, so a file
 *  lines up with the folders beside it. */
const INDENT = 16;

const NO_PROBLEMS: ReadonlyMap<string, Problem[]> = new Map();

const plural = (n: number, noun: string) => `${n} ${noun}${n === 1 ? "" : "s"}`;

/** "1 error, 2 warnings": what a set of problems comes to. */
function tally(found: Problem[]): string {
  const errors = found.filter((problem) => problem.tone === "error").length;
  const warnings = found.length - errors;
  return [errors && plural(errors, "error"), warnings && plural(warnings, "warning")]
    .filter(Boolean)
    .join(", ");
}

/** A file's problems, as a mark beside its name: the worst of them, with how many there are in
 *  its role's ink, and the problems themselves, by line, when it is pressed. */
function FileProblems({ name, found }: { name: string; found: Problem[] }) {
  if (found.length === 0) return null;
  const errors = found.filter((problem) => problem.tone === "error").length;
  return (
    <InlineMessage
      appearance={errors > 0 ? "error" : "warning"}
      iconLabel={`${name}: ${tally(found)}`}
      count={errors > 0 ? errors : found.length}
      title={tally(found)}
    >
      <ul className="space-y-2">
        {found.map((problem) => (
          <li key={problem.key} className="text-body-sm">
            <span className="block text-subtle">
              {problem.line === null ? "No line" : `Line ${problem.line}`}
            </span>
            <ServerText text={problem.message} />
          </li>
        ))}
      </ul>
    </InlineMessage>
  );
}

/** A folder's mark: its files' worst problem, and which of its files have them. An icon alone,
 *  because a folder row already carries its tick count and its menu. */
function FolderProblems({
  name,
  byFile,
}: {
  name: string;
  byFile: [path: string, found: Problem[]][];
}) {
  const all = byFile.flatMap(([, found]) => found);
  if (all.length === 0) return null;
  return (
    <InlineMessage
      appearance={all.some((problem) => problem.tone === "error") ? "error" : "warning"}
      iconLabel={`Validation issues in ${name}: ${tally(all)}`}
      title={tally(all)}
    >
      <ul className="space-y-1">
        {byFile.map(([path, found]) => (
          <li key={path} className="text-body-sm">
            <span className="font-medium">{path.slice(path.lastIndexOf("/") + 1)}</span>{" "}
            <span className="text-subtle">{tally(found)}</span>
          </li>
        ))}
      </ul>
    </InlineMessage>
  );
}

/** What the commit will do to a row, in ink: success creates, information changes
 *  something already there, danger removes — the outcomes worth telling apart at a glance before
 *  pressing the button. None is warning: the warning ink is for the unusable-manifest and drift
 *  marks, which are problems to fix, and a file the operator deliberately changed is not one. */
const CHANGE_INK: Record<ChangeKind, string> = {
  added: "text-success",
  modified: "text-information",
  deleted: "text-danger",
};

/** The row the right pane is showing: the finesse selected ground, a bar, and medium weight —
 *  never the ground alone. */
const OPEN_ROW =
  "bg-selected before:absolute before:inset-y-1 before:left-0 before:w-0.5 before:rounded-full before:bg-neutral-bold before:content-['']";

interface RowProps {
  node: TreeNode;
  checkSlot: boolean;
  depth: number;
  expanded: Set<string>;
  selected: Set<string>;
  edited: Set<string>;
  stale: Set<string>;
  modified: Set<string>;
  created: Set<string>;
  deleted: Set<string>;
  deletable: Set<string>;
  openPath: string | null;
  onToggle?: (paths: string[], on: boolean) => void;
  onExpand: (path: string, open: boolean) => void;
  onOpen: (path: string) => void;
  onDelete?: (paths: string[]) => void;
  onRestore?: (paths: string[]) => void;
  menuFor?: (node: TreeNode) => MenuEntry[];
  onContextMenu?: (node: TreeNode, at: { x: number; y: number }) => void;
  problems: ReadonlyMap<string, Problem[]>;
}

function TreeRow(props: RowProps) {
  return props.node.kind === "dir" ? <DirRow {...props} /> : <FileRow {...props} />;
}

function DirRow(props: RowProps) {
  const { node, depth, expanded, selected, modified, created, deleted, onToggle, onExpand } = props;
  const isOpen = expanded.has(node.path);
  const tick = tickOf(node, selected);
  const selectable = selectableUnder(node);
  const selectedCount = selectable.filter((path) => selected.has(path)).length;
  const change = changeOf(node, selected, modified, created, deleted);
  const entries = props.menuFor?.(node) ?? [];
  const { onContextMenu } = props;
  return (
    <li>
      {/* biome-ignore lint/a11y/noStaticElementInteractions: the right-click opens the menu the row's own button opens */}
      <div
        style={{ paddingLeft: depth * INDENT }}
        className="flex items-center gap-1.5 rounded-sm py-0.5 pr-1 hover:bg-neutral-subtle-hovered"
        onContextMenu={
          onContextMenu && entries.length > 0
            ? (event) => {
                event.preventDefault();
                onContextMenu(node, { x: event.clientX, y: event.clientY });
              }
            : undefined
        }
      >
        <span className="flex size-6 shrink-0 items-center justify-center">
          <IconButton
            icon={isOpen ? "chevron-down" : "chevron-right"}
            label={isOpen ? `Collapse ${node.name}` : `Expand ${node.name}`}
            aria-expanded={isOpen}
            spacing="compact"
            onClick={() => onExpand(node.path, !isOpen)}
          />
        </span>
        {/* While the tree selects, every row reserves the checkbox's width, so a child's icon
            sits one INDENT right of its parent's. */}
        {onToggle && selectable.length > 0 ? (
          <Checkbox
            label={`Include every file in ${node.name}`}
            labelHidden
            isChecked={tick === "on"}
            isIndeterminate={tick === "partial"}
            onChange={() => onToggle(selectable, tick !== "on")}
          />
        ) : (
          props.checkSlot && <span className="w-3.5 shrink-0" />
        )}
        <Icon
          glyph={isOpen ? "folder-open" : "folder"}
          className={change ? CHANGE_INK[change] : "text-icon-subtle"}
        />
        {/* The whole name over one the panel cuts short. A keyboard reaches it on the chevron
            before it, whose own name carries the folder's. */}
        <Tooltip content={node.name} position="bottom-start" onlyIfTruncated>
          <span
            // The file name Button's own border and padding, so both names start level.
            className={cx(
              "truncate border border-transparent px-2 font-medium",
              change === "deleted" && "line-through",
              change ? CHANGE_INK[change] : "text-default",
            )}
          >
            {node.name}
          </span>
        </Tooltip>
        <span className="ml-auto flex shrink-0 items-center gap-1.5">
          <FolderProblems
            name={node.name}
            byFile={pathsUnder(node).flatMap((path): [string, Problem[]][] => {
              const found = props.problems.get(path);
              return found ? [[path, found]] : [];
            })}
          />
          {selectable.length > 0 && (
            <span className="text-body-sm text-subtlest tabular-nums">
              {selectedCount}/{selectable.length}
            </span>
          )}
          {entries.length > 0 && (
            <DropdownMenu
              trigger={{
                label: `Actions for ${node.name}`,
                icon: "more",
                iconOnly: true,
                appearance: "ghost",
                spacing: "compact",
              }}
              items={entries}
            />
          )}
        </span>
      </div>
      {isOpen && (
        <ul>
          {node.children.map((child) => (
            <TreeRow {...props} key={child.path} node={child} depth={depth + 1} />
          ))}
        </ul>
      )}
    </li>
  );
}

function FileRow(props: RowProps) {
  const { node, depth, selected, edited, stale, modified, created, openPath, onToggle, onOpen } =
    props;
  const { deleted, deletable, onDelete, onRestore } = props;
  const file = node.file;
  if (!file) return null;
  const isDeleted = deleted.has(node.path);
  const selectable = isSelectable(file);
  const inRepo = Boolean(file.repo) || Boolean(file.proposal?.present_in_repo);
  // The editor edits a repo file in place unless the pin and the head disagree on it.
  const locked = !onToggle || (file.repo !== undefined && repoLockReason(file.repo) !== undefined);
  const isSelected = selected.has(node.path);
  const isStub = selectable && isAgentManifest(file) && !isSelected;
  const warning = file.repo?.warning ?? null;
  const drift = file.repo?.drift;
  const change = changeOf(node, selected, modified, created, deleted);
  return (
    <li>
      <div
        style={{ paddingLeft: depth * INDENT }}
        className={cx(
          "relative flex items-center gap-1.5 rounded-sm py-0.5 pr-1 hover:bg-neutral-subtle-hovered",
          openPath === node.path && OPEN_ROW,
          // A shadow, not a border, so the mark takes no width from the indent.
          isStub && "shadow-[inset_2px_0_0_var(--ds-border-bold)]",
        )}
      >
        <span className="size-6 shrink-0" />
        {onToggle &&
          (selectable ? (
            <Checkbox
              label={`Include ${node.name}`}
              labelHidden
              isChecked={isSelected}
              onChange={() => onToggle([node.path], !isSelected)}
            />
          ) : (
            props.checkSlot && <span className="w-3.5 shrink-0" />
          ))}
        {fileIcon(node.name, change)}
        {/* A button never shrinks on its own, so the name's box does: a long name truncates
            before the row's badges and its Delete are pushed out of a narrow explorer. */}
        <span className="flex min-w-0 shrink">
          <Tooltip content={node.name} position="bottom-start" onlyIfTruncated>
            <Button
              spacing="compact"
              aria-current={openPath === node.path ? "true" : undefined}
              onClick={() => onOpen(node.path)}
              className="min-w-0 justify-start"
            >
              <span
                className={cx(
                  "truncate",
                  openPath === node.path && "font-medium",
                  isDeleted && "line-through",
                  change ? CHANGE_INK[change] : inRepo && !warning ? "text-subtle" : "text-default",
                )}
              >
                {node.name}
              </span>
            </Button>
          </Tooltip>
        </span>
        <FileProblems name={node.name} found={props.problems.get(node.path) ?? []} />
        {warning && (
          <InlineMessage appearance="warning" iconLabel={`Unusable: ${node.name}`} title="Unusable">
            {warning}
          </InlineMessage>
        )}
        {edited.has(node.path) && (
          <span className="shrink-0 text-body-sm text-subtlest">Edited</span>
        )}
        {stale.has(node.path) && (
          <Button appearance="warning" spacing="compact" onClick={() => onOpen(node.path)}>
            Review
          </Button>
        )}
        {isStub && <span className="shrink-0 text-body-sm text-subtlest">Empty template</span>}
        {drift && drift !== "same" && drift !== "unknown" && (
          <InlineMessage
            appearance="warning"
            iconLabel={`${node.name}: ${DRIFT_LABELS[drift]}`}
            secondaryText={DRIFT_LABELS[drift]}
          >
            {DRIFT_HINTS[drift]}
          </InlineMessage>
        )}
        {isDeleted ? (
          <span className="shrink-0 text-body-sm text-subtlest">Deleted</span>
        ) : (
          inRepo &&
          !file.proposal && (
            <span className="flex shrink-0 items-center gap-1 text-body-sm text-subtlest">
              {locked && <Icon glyph="lock" size="small" />} In repo
            </span>
          )
        )}
        {isDeleted && onRestore ? (
          <IconButton
            icon="undo"
            label={`Restore ${node.name}`}
            spacing="compact"
            className="ml-auto"
            onClick={() => onRestore([node.path])}
          />
        ) : (
          onDelete &&
          deletable.has(node.path) && (
            <IconButton
              icon="trash"
              label={`Delete ${node.name}`}
              spacing="compact"
              className="ml-auto"
              onClick={() => onDelete([node.path])}
            />
          )
        )}
      </div>
    </li>
  );
}

/** Only the three that are worth a mark. `same` is the expected case and says nothing; `unknown`
 *  means the head could not be read, which is a fact about GitHub rather than about this file. */
const DRIFT_LABELS: Record<string, string> = {
  differs: "Changed on branch",
  added: "Not in this version",
  removed: "Deleted on branch",
};

const DRIFT_HINTS: Record<string, string> = {
  differs: "The factorial branch has a different version of this file. Sync config to pick it up.",
  added: "Added to the repository since this version was synced. Sync config to pick it up.",
  removed: "Deleted from the repository since this version was synced. This version still uses it.",
};
