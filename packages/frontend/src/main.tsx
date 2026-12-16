// First, before `App` is loaded: the extension composed into this build
// registers its screens here, and none is composed unless the build names one.
import './ext/installed';

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router';

import { App } from './App';
import { ToastProvider } from './components/ui';
import { initTheme } from './lib/ui/theme';
import './index.css';

initTheme();

const queryClient = new QueryClient();

const rootEl = document.getElementById('root');
if (rootEl) {
  createRoot(rootEl).render(
    <StrictMode>
      <QueryClientProvider client={queryClient}>
        <ToastProvider>
          <BrowserRouter>
            <App />
          </BrowserRouter>
        </ToastProvider>
      </QueryClientProvider>
    </StrictMode>,
  );
}
