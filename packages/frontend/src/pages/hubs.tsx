/**
 * The merged rail lines (nav-focus): Models + Collections and Feedback +
 * Suggested fixes. Each is a `TabbedHub` over the existing pages; the old URLs
 * redirect here (App.tsx). Connections (Tools & MCP + Credentials) was split
 * back into two rail lines: Credentials is set up on its own, not found under
 * a tab.
 */

import { TabbedHub } from '../components/TabbedHub';
import { FeedbackPage } from './FeedbackPage';
import { ModelCollectionsPage } from './models/ModelCollectionsPage';
import { ModelsPage } from './models/ModelsPage';
import { ProposalsPage } from './ProposalsPage';

export function ModelsHubPage() {
  return (
    <TabbedHub
      label="Models view"
      tabs={[
        { value: 'models', label: 'Models', render: () => <ModelsPage /> },
        { value: 'collections', label: 'Collections', render: () => <ModelCollectionsPage /> },
      ]}
    />
  );
}

export function FeedbackHubPage() {
  return (
    <TabbedHub
      label="Feedback view"
      tabs={[
        { value: 'feedback', label: 'Feedback', render: () => <FeedbackPage /> },
        { value: 'fixes', label: 'Suggested fixes', render: () => <ProposalsPage /> },
      ]}
    />
  );
}
