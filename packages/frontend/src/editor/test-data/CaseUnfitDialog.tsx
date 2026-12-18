/**
 * A picked test case that no longer fits the
 * workflow says so at once, with what is wrong, rather than failing on Run.
 * It is fixed on the Evals page, like every other change to a case (evals-only
 * test data) — so the way out is a link there, not an in-place fix.
 */
import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router';

import { CaseIssuesNotice } from '../../components/evals/CaseIssuesNotice';
import { Button, Modal } from '../../components/ui';
import type { FlowCase } from '../../lib/api/evals';

/** Where a case is edited: its suite on the Evals page, opened on the case. */
export const caseEditHref = (testCase: FlowCase) => `/evals/${testCase.suite_id}?case=${testCase.id}`;

export function CaseUnfitDialog({ testCase, onClose }: { testCase: FlowCase; onClose: () => void }) {
  const navigate = useNavigate();
  return createPortal(
    <Modal
      isOpen
      onClose={onClose}
      title={`“${testCase.name || 'Test case'}” doesn’t fit the workflow`}
      description="Fix it on the Evals page before testing with it: Run won’t start with this test case until then."
      footer={
        <div className="flex items-center justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Close
          </Button>
          <Button onClick={() => navigate(caseEditHref(testCase))}>Fix in Evals</Button>
        </div>
      }
    >
      <CaseIssuesNotice issues={testCase.issues ?? []} />
    </Modal>,
    document.body,
  );
}
