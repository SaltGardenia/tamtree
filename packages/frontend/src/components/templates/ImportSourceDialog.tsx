/**
 * Picks a template source to import — a `.zip` file or a URL — before the
 * import wizard opens. Extracted unchanged out of `TemplatesPage.tsx`
 * (templates-page changes) so the page-shell rewrite's own diff stays
 * readable.
 */

import { useRef, useState } from 'react';

import { Button, Field, Input, Modal } from '../ui';
import { fileToBase64, type TemplateSource } from '../../lib/api/templates';

export function ImportSourceDialog({
  onPick,
  onClose,
  title = 'Import a template',
  description = 'From a package file someone shared, or a link to one.',
}: {
  onPick: (source: TemplateSource) => void;
  onClose: () => void;
  title?: string;
  description?: string;
}) {
  const fileInput = useRef<HTMLInputElement>(null);
  const [url, setUrl] = useState('');
  const [readError, setReadError] = useState(false);

  const pickFile = async (file: File) => {
    setReadError(false);
    try {
      onPick({ data_base64: await fileToBase64(file) });
    } catch {
      setReadError(true);
    }
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title={title}
      description={description}
    >
      <div className="space-y-4">
        <div>
          <Button
            type="button"
            variant="secondary"
            onClick={() => fileInput.current?.click()}
          >
            Choose a .zip file…
          </Button>
          <input
            ref={fileInput}
            type="file"
            accept=".zip,application/zip"
            className="hidden"
            aria-label="Template package file"
            onChange={(event) => {
              const file = event.target.files?.[0];
              if (file) void pickFile(file);
            }}
          />
          {readError && (
            <p className="mt-1.5 text-sm text-danger-ink">
              Couldn’t read that file — is it a template zip?
            </p>
          )}
        </div>
        <form
          className="flex items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            if (url.trim()) onPick({ url: url.trim() });
          }}
        >
          <Field className="flex-1" htmlFor="template-url" label="Or import from a URL">
            {(field) => (
              <Input
                {...field}
                placeholder="https://example.com/support-crew-template.zip"
                value={url}
                onChange={(event) => setUrl(event.target.value)}
              />
            )}
          </Field>
          <Button type="submit" variant="ghost" disabled={!url.trim()}>
            Fetch
          </Button>
        </form>
      </div>
    </Modal>
  );
}
