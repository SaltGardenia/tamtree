import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router';

import { listKnowledgeBases } from '../../lib/api/knowledge';

/** "Indexes into <knowledge base>" — or "Searches" — above a
 *  KB-bound step's fields, with a link into the base.
 *
 *  Resolved from the same list the `kb_id` dropdown is fed by, so the two can
 *  never disagree, and rendered as a link because the next question after
 *  "which one?" is always "what is in it?".
 *
 *  Three states, all of them said plainly rather than left blank: no knowledge
 *  base chosen, one chosen that the list does not contain (deleted, or an
 *  expression this panel cannot resolve), and the ordinary case. A silent gap
 *  would read as "still loading" for as long as the author kept looking — which
 *  is exactly why the canvas card, read at a glance rather than configured,
 *  makes the opposite choice and shows nothing until it knows. */
export function KnowledgeTargetNotice({ nodeType, kbId }: { nodeType: string; kbId: string | null }) {
  const bases = useQuery({ queryKey: ['knowledge-bases'], queryFn: listKnowledgeBases });
  const name = bases.data?.items.find((kb) => kb.id === kbId)?.name;
  const writes = nodeType === 'tamtree.knowledge_upsert';

  return (
    <p className="rounded-btn bg-surface-2 px-3 py-2 text-sm text-ink-2">
      {!kbId ? (
        writes
          ? 'Choose a knowledge base — it decides how the text is split and which embedding model is used.'
          : 'Choose a knowledge base to search.'
      ) : name ? (
        <>
          {writes ? 'Indexes into' : 'Searches'}{' '}
          <Link to={`/knowledge/${kbId}`} className="font-semibold text-brand-ink hover:underline">
            {name}
          </Link>
          .
        </>
      ) : bases.isPending ? (
        `${writes ? 'Indexes into' : 'Searches'} the knowledge base below.`
      ) : (
        'This knowledge base is no longer in your workspace — choose another one.'
      )}
    </p>
  );
}
