import { useCallback, useEffect } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useSearchParams } from 'react-router';

import type { useToast } from '../../components/ui';
import { getFlowVersion } from '../../lib/api/flows';
import { isDialogOpen } from '../../lib/ui/dialog-stack';

/** What the editor page hands the version view. */
export interface VersionViewInput {
  flowId: string;
  /** A viewed run, which wins over a viewed version. */
  viewing: boolean;
  toast: ReturnType<typeof useToast>['toast'];
}

/** `?version=N`: a published version shown read-only on the canvas, the way
 *  back to the draft (Escape, or a link to a version that does not exist),
 *  and the way in from the history. */
export function useVersionView({ flowId, viewing, toast }: VersionViewInput) {
  const [searchParams, setSearchParams] = useSearchParams();
  const versionParam = Number(searchParams.get('version'));
  const viewedVersionNumber =
    !viewing && Number.isInteger(versionParam) && versionParam > 0 ? versionParam : null;
  const viewedVersion = useQuery({
    queryKey: ['flow-version', flowId, viewedVersionNumber],
    queryFn: () => getFlowVersion(flowId, viewedVersionNumber as number),
    enabled: viewedVersionNumber !== null,
    staleTime: Infinity,
    retry: false,
  });
  const viewingVersion = viewedVersionNumber !== null && !viewedVersion.isError;
  /* Either way, the canvas is not the draft: nothing on it may write the draft. */
  const readOnlyView = viewing || viewingVersion;
  const exitVersionView = useCallback(() => {
    setSearchParams(
      (params) => {
        const next = new URLSearchParams(params);
        next.delete('version');
        return next;
      },
      { replace: true },
    );
  }, [setSearchParams]);
  const openVersionView = useCallback(
    (version: number) => {
      setSearchParams((params) => {
        const next = new URLSearchParams(params);
        next.delete('run');
        next.delete('mode');
        next.set('version', String(version));
        return next;
      });
    },
    [setSearchParams],
  );
  /* A link to a version this flow doesn't have: say so and show the draft. */
  useEffect(() => {
    if (viewedVersion.isError && viewedVersionNumber !== null) {
      toast(`This workflow has no v${viewedVersionNumber} — showing the draft.`, 'error');
      exitVersionView();
    }
  }, [viewedVersion.isError, viewedVersionNumber, toast, exitVersionView]);
  /* Escape returns to the draft — last, after the canvas's own chain (its
     `document` listener runs first and marks what it handled) and never under
     an open dialog. */
  useEffect(() => {
    if (!viewingVersion) return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented || isDialogOpen()) return;
      exitVersionView();
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [viewingVersion, exitVersionView]);

  return { viewedVersionNumber, viewedVersion, viewingVersion, readOnlyView, exitVersionView, openVersionView };
}
