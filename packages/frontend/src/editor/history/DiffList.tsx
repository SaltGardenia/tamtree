/**
 * The plain-language list of a `FlowDiff` — added / removed / changed steps and
 * connections. Shared by both tabs of the version history dialog: published
 * versions and draft history.
 */

import { AGENT_PIN_KEY, type FlowDiff } from './diff';

/** Keys an author never typed, in words. */
const PARAM_WORDS: Record<string, string> = {
  [AGENT_PIN_KEY]: 'agent version',
};

export function DiffList({ diff }: { diff: FlowDiff }) {
  return (
    <ul className="space-y-1 text-sm leading-relaxed">
      {diff.nodesAdded.map((n) => (
        <li key={`+n${n.id}`} className="text-good-ink">
          + Added step “{n.label}”
        </li>
      ))}
      {diff.nodesRemoved.map((n) => (
        <li key={`-n${n.id}`} className="text-danger-ink">
          − Removed step “{n.label}”
        </li>
      ))}
      {diff.nodesChanged.map((n) => {
        const parts: string[] = [];
        if (n.typeChanged) parts.push('type');
        if (n.nameChanged) parts.push('name');
        parts.push(...n.changedParams.map((key) => PARAM_WORDS[key] ?? key));
        if (n.noteChanged) parts.push('note');
        return (
          <li key={`~n${n.id}`} className="text-ink-2">
            ± “{n.label}” — changed: {parts.join(', ')}
          </li>
        );
      })}
      {diff.connectionsAdded.map((c, i) => (
        <li key={`+c${i}`} className="text-good-ink">
          + Connected “{c.fromLabel}” → “{c.toLabel}”
        </li>
      ))}
      {diff.connectionsRemoved.map((c, i) => (
        <li key={`-c${i}`} className="text-danger-ink">
          − Removed link “{c.fromLabel}” → “{c.toLabel}”
        </li>
      ))}
    </ul>
  );
}
