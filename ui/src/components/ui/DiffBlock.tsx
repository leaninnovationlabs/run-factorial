/**
 * DiffBlock: a unified diff in GitHub's colours: added rows green, removed rows red, hunk headers
 * blue. The text keeps its own colour, as on GitHub.
 *
 * Colour is never the only signal: every line keeps its `+` or `-` in the text, so copying gives
 * the diff back unchanged. Text that does not parse as a diff is drawn as a `CodeBlock`.
 */

import { CodeBlock, CopyButton } from "./Code";
import { cx } from "./cx";
import { type DiffLineKind, parseUnifiedDiff } from "./diff";

const ROW: Record<DiffLineKind, string> = {
  file: "text-subtle",
  hunk: "bg-diff-hunk text-subtle",
  meta: "text-subtle",
  ctx: "",
  add: "bg-diff-added",
  del: "bg-diff-removed",
};

export function DiffBlock({
  text,
  label,
  lenient = false,
  isCopyable = true,
  className,
}: {
  text: string;
  label: string;
  lenient?: boolean;
  isCopyable?: boolean;
  className?: string;
}) {
  const lines = parseUnifiedDiff(text, { lenient });
  if (!lines)
    return <CodeBlock text={text} label={label} isCopyable={isCopyable} className={className} />;
  return (
    <figure className={cx("relative min-w-0 rounded-md bg-neutral", className)}>
      <figcaption className="sr-only">{label}</figcaption>
      {isCopyable && (
        <div className="absolute top-1 right-1">
          <CopyButton value={text} name={label} />
        </div>
      )}
      <pre
        // biome-ignore lint/a11y/noNoninteractiveTabindex: a scrolling region has to be reachable by keyboard
        tabIndex={0}
        className={cx(
          "focus-inset overflow-auto py-2 font-mono text-body-sm text-default whitespace-pre",
          isCopyable && "pr-24",
        )}
      >
        <span className="inline-block min-w-full">
          {lines.map((line, index) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: a line IS its position
            <span key={index} data-diff={line.kind} className={cx("block px-3", ROW[line.kind])}>
              {line.text}
              {index < lines.length - 1 && "\n"}
            </span>
          ))}
        </span>
      </pre>
    </figure>
  );
}
