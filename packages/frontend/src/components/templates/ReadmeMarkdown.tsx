/**
 * A template package's README, rendered.
 *
 * The safety argument lives in `lib/ui/readme-markdown.ts`, and it is worth
 * restating where the JSX is: this component maps a closed AST onto React
 * elements and **never builds a markup string**. There is no `innerHTML` call
 * to audit, no sanitiser allowlist to keep correct, and no way for input to
 * reach the DOM as anything but text or one of the elements written literally
 * below. A `<script>` in a README is characters in a `<p>`, because nothing
 * here can produce an element the AST has no node for.
 *
 * Links are the one place untrusted input reaches an attribute. `safeHref`
 * has already refused anything that is not http/https/mailto by the time a
 * `link` node exists, and every anchor carries `rel="nofollow noopener"` with
 * `target="_blank"` — the catalog links outward, to authors we do not vouch
 * for.
 */

import { createContext, Fragment, useContext, type ReactNode } from 'react';

import { parseReadme, type BlockNode, type InlineNode } from '../../lib/ui/readme-markdown';
import { cn } from '../../lib/ui/utils';
import { Table, Td, Th, Tr } from '../ui';

/** Headings step down two sizes and stop: a README is a panel, not a page. */
const HEADING_CLASS: Record<number, string> = {
  1: 'mt-5 mb-2 text-base font-semibold text-ink first:mt-0',
  2: 'mt-5 mb-2 text-sm font-semibold text-ink first:mt-0',
  3: 'mt-4 mb-1.5 text-sm font-semibold text-ink-2 first:mt-0',
  4: 'mt-4 mb-1.5 text-sm font-semibold text-ink-2 first:mt-0',
  5: 'mt-4 mb-1.5 text-sm font-semibold text-ink-2 first:mt-0',
  6: 'mt-4 mb-1.5 text-sm font-semibold text-ink-2 first:mt-0',
};

/** How a run of plain text renders; the chat swaps it to mark citations. */
const TextRenderer = createContext<((value: string) => ReactNode) | null>(null);

function Inline({ nodes }: { nodes: InlineNode[] }) {
  const renderText = useContext(TextRenderer);
  return (
    <>
      {nodes.map((node, index) => {
        switch (node.kind) {
          case 'text':
            return <Fragment key={index}>{renderText ? renderText(node.value) : node.value}</Fragment>;
          case 'code':
            return (
              <code
                key={index}
                className="rounded bg-surface-2 px-1 py-0.5 font-mono text-xs text-ink"
              >
                {node.value}
              </code>
            );
          case 'strong':
            return (
              <strong key={index} className="font-semibold text-ink">
                <Inline nodes={node.children} />
              </strong>
            );
          case 'emphasis':
            return (
              <em key={index} className="italic">
                <Inline nodes={node.children} />
              </em>
            );
          case 'link':
            return (
              <a
                key={index}
                href={node.href}
                target="_blank"
                rel="nofollow noopener"
                className="text-ink underline underline-offset-2 hover:text-ink-2"
              >
                <Inline nodes={node.children} />
              </a>
            );
        }
      })}
    </>
  );
}

function Block({ node }: { node: BlockNode }) {
  switch (node.kind) {
    case 'heading': {
      // The AST's level is the author's; the element is chosen from a fixed
      // map so no input can name an arbitrary tag.
      const children = <Inline nodes={node.children} />;
      const className = HEADING_CLASS[node.level];
      if (node.level === 1) return <h1 className={className}>{children}</h1>;
      if (node.level === 2) return <h2 className={className}>{children}</h2>;
      if (node.level === 3) return <h3 className={className}>{children}</h3>;
      if (node.level === 4) return <h4 className={className}>{children}</h4>;
      if (node.level === 5) return <h5 className={className}>{children}</h5>;
      return <h6 className={className}>{children}</h6>;
    }
    case 'paragraph':
      return (
        <p className="my-2 leading-relaxed text-ink-2 first:mt-0">
          <Inline nodes={node.children} />
        </p>
      );
    case 'list': {
      const items = node.items.map((item, index) => (
        <li key={index} className="my-1">
          <Inline nodes={item} />
        </li>
      ));
      return node.ordered ? (
        <ol start={node.start} className="my-2 list-decimal pl-5 text-ink-2 first:mt-0">
          {items}
        </ol>
      ) : (
        <ul className="my-2 list-disc pl-5 text-ink-2 first:mt-0">{items}</ul>
      );
    }
    case 'codeBlock':
      return (
        <pre className="my-3 overflow-x-auto rounded-md bg-surface-2 p-3 first:mt-0">
          <code className="font-mono text-xs text-ink-2">{node.value}</code>
        </pre>
      );
    case 'table':
      // Wide tables scroll inside their own box, never the page. The shared
      // dense table (page conformance's `raw-table`), with the column's
      // markdown alignment and cells that wrap from the top.
      return (
        <div className="my-3 overflow-x-auto first:mt-0">
          <Table dense className="text-ink-2">
            <thead>
              <Tr>
                {node.header.map((cell, index) => (
                  <Th key={index} className={ALIGN_CLASS[node.align[index] ?? 'left']}>
                    <Inline nodes={cell} />
                  </Th>
                ))}
              </Tr>
            </thead>
            <tbody>
              {node.rows.map((row, rowIndex) => (
                <Tr key={rowIndex}>
                  {row.map((cell, index) => (
                    <Td
                      key={index}
                      className={cn('align-top', ALIGN_CLASS[node.align[index] ?? 'left'])}
                    >
                      <Inline nodes={cell} />
                    </Td>
                  ))}
                </Tr>
              ))}
            </tbody>
          </Table>
        </div>
      );
    case 'blockquote':
      return (
        <blockquote className="my-3 border-l-2 border-line pl-3 text-ink-3 first:mt-0">
          {node.children.map((child, index) => (
            <Block key={index} node={child} />
          ))}
        </blockquote>
      );
    case 'rule':
      return <hr className="my-4 border-line" />;
  }
}

const ALIGN_CLASS: Record<'left' | 'center' | 'right', string> = {
  left: 'text-left',
  center: 'text-center',
  right: 'text-right',
};

/**
 * Markdown from any untrusted author, as blocks — the README renderer without
 * its empty-state line. The crew chat renders a model's answer with it, which
 * is untrusted the same way a community README is.
 */
export function Markdown({
  source,
  className,
  renderText,
}: {
  source: string;
  className?: string;
  /** Plain text only: never code, never a link's address. Returns React nodes. */
  renderText?: (value: string) => ReactNode;
}) {
  return (
    <TextRenderer.Provider value={renderText ?? null}>
      <div className={className}>
        {parseReadme(source).map((block, index) => (
          <Block key={index} node={block} />
        ))}
      </div>
    </TextRenderer.Provider>
  );
}

/**
 * `source` is raw README text straight off the package. It is never trusted
 * and never needs to be — see the module note.
 */
export function ReadmeMarkdown({ source }: { source: string }) {
  const blocks = parseReadme(source);

  if (blocks.length === 0) {
    return <p className="text-sm text-ink-3">This package's readme is empty.</p>;
  }

  return (
    <div className="text-sm">
      {blocks.map((block, index) => (
        <Block key={index} node={block} />
      ))}
    </div>
  );
}
