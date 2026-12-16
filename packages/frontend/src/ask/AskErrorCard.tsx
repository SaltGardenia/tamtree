import { TriangleAlert } from 'lucide-react';
import { Link, useInRouterContext } from 'react-router';

import { Button } from '../components/ui';
import type { AskErrorAdvice } from './errors';

/** A failed turn Ask knows the cause of: what happened, the page that fixes
 *  it, and Retry. The provider's own sentence stays under 'Details'. */
export function AskErrorCard({
  advice,
  message,
  retrying,
  onRetry,
}: {
  advice: AskErrorAdvice;
  message: string;
  retrying: boolean;
  onRetry: () => void;
}) {
  const inRouter = useInRouterContext();
  const action = advice.action;
  const linkClass =
    'inline-flex items-center rounded-btn border border-line-2 px-3 py-1 text-sm font-medium text-ink hover:bg-hover';
  return (
    <div
      role="alert"
      className="mt-2.5 rounded-md bg-danger-soft px-4 py-3 text-sm text-danger-ink"
    >
      <p className="flex items-center gap-2 font-semibold">
        <TriangleAlert className="size-4 shrink-0" aria-hidden />
        {advice.title}
      </p>
      <p className="mt-1">{advice.cause}</p>
      <div className="mt-2.5 flex flex-wrap items-center gap-2">
        {action &&
          (inRouter ? (
            <Link to={action.to} className={linkClass}>
              {action.label}
            </Link>
          ) : (
            <a href={action.to} className={linkClass}>
              {action.label}
            </a>
          ))}
        <Button
          variant="secondary"
          size="sm"
          disabled={retrying}
          onClick={onRetry}
        >
          {retrying ? 'Retrying…' : 'Retry'}
        </Button>
      </div>
      {message && (
        <details className="mt-2 text-xs">
          <summary className="cursor-pointer">Details</summary>
          <p className="mt-1 break-words">{message}</p>
        </details>
      )}
    </div>
  );
}
