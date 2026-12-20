import { useRef } from 'react';
import {
  ArrowUpRight,
  CircleHelp,
  Download,
  FlaskConical,
  History,
  LayoutDashboard,
  Maximize2,
  Minimize2,
  Moon,
  MoreHorizontal,
  Settings,
  Share2,
  Sun,
  Upload,
} from 'lucide-react';
import { useNavigate } from 'react-router';

import { Button, Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger, Tooltip } from '../../components/ui';
import { DOCS_BASE } from '../../lib/docs';
import { useTheme } from '../../lib/ui/theme';
import type { OverflowAddition } from '../canvas/toolbar-layout';
import { resetEditorLayout } from '../editor-prefs';

/** What the editor toolbar hands its ⋯ menu. */
export interface EditorOverflowMenuProps {
  /** The toolbar's own actions this mode folds into the menu. */
  overflowAdds: readonly OverflowAddition[];
  lockedOut: boolean;
  publishDisabled: boolean;
  onPublish: () => void;
  onOpenTests: () => void;
  onOpenHistory: () => void;
  /** The flow's own test suite, for "Manage tests". */
  suiteId: string | null;
  onOpenSettings: () => void;
  onPublishTemplate: () => void;
  onExport: () => void;
  focusMode: boolean;
  onToggleFocusMode: () => void;
}

/** The editor toolbar's ⋯ menu. History, Settings and the app header's
 *  theme/Help all land here. Every one of them opens a dialog or a new tab,
 *  none is reached more than a few times a session, and between them they
 *  were four permanent slots in an eleven-slot bar. */
export function EditorOverflowMenu({
  overflowAdds,
  lockedOut,
  publishDisabled,
  onPublish,
  onOpenTests,
  onOpenHistory,
  suiteId,
  onOpenSettings,
  onPublishTemplate,
  onExport,
  focusMode,
  onToggleFocusMode,
}: EditorOverflowMenuProps) {
  const navigate = useNavigate();
  const { theme, toggle: toggleTheme } = useTheme();
  const ThemeIcon = theme === 'dark' ? Sun : Moon;
  /* Set while ⋯ closes on Tests…: the menu hands focus back to ⋯ as it goes,
     and the tests popover reads that as focus leaving it and shuts. */
  const openingTests = useRef(false);
  return (
      <Menu>
        <Tooltip content={'More actions'}>
          <MenuTrigger asChild>
            <Button variant="ghost" size="sm" aria-label="More actions" className="px-1.5">
              <MoreHorizontal className="h-4 w-4" aria-hidden />
            </Button>
          </MenuTrigger>
        </Tooltip>
        <MenuContent
          onCloseAutoFocus={(event) => {
            if (!openingTests.current) return;
            openingTests.current = false;
            event.preventDefault();
          }}
        >
          {/* What this mode moved out of the bar. Version history
              is otherwise the live chip's, where the versions are. */}
          {overflowAdds.includes('tests') && (
            <MenuItem
              icon={<FlaskConical className="h-4 w-4" />}
              disabled={lockedOut}
              onSelect={() => {
                openingTests.current = true;
                onOpenTests();
              }}
            >
              Tests…
            </MenuItem>
          )}
          {overflowAdds.includes('publish') && (
            <MenuItem
              icon={<Upload className="h-4 w-4" />}
              disabled={publishDisabled}
              onSelect={onPublish}
            >
              Publish…
            </MenuItem>
          )}
          {overflowAdds.includes('version-history') && (
            <MenuItem icon={<History className="h-4 w-4" />} onSelect={onOpenHistory}>
              Version history…
            </MenuItem>
          )}
          {overflowAdds.includes('manage-tests') && suiteId && (
            <MenuItem
              icon={<ArrowUpRight className="h-4 w-4" />}
              onSelect={() => navigate(`/evals/${suiteId}`)}
            >
              Manage tests
            </MenuItem>
          )}
          {overflowAdds.length > 0 && <MenuSeparator />}
          <MenuItem
            icon={<Settings className="h-4 w-4" />}
            onSelect={onOpenSettings}
          >
            Workflow settings
          </MenuItem>
          {/* The catalog's own entry point. In the overflow
              rather than the bar for the same reason as the rest of it —
              you publish a workflow as a template once, not once a
              session. */}
          <MenuItem
            icon={<Share2 className="h-4 w-4" />}
            onSelect={onPublishTemplate}
          >
            Publish as template
          </MenuItem>
          {/* Moving a tested workflow to another
              workspace (local → production) starts here, where the author
              already is, rather than only from the Flows list. */}
          <MenuItem
            icon={<Download className="h-4 w-4" />}
            onSelect={onExport}
          >
            Export…
          </MenuItem>
          <MenuSeparator />
          {/* Both were in the app-shell header that was removed. They are global,
              not editor actions, which is exactly why they belong in the
              overflow rather than back in the bar. */}
          <MenuItem icon={<ThemeIcon className="h-4 w-4" />} onSelect={() => toggleTheme()}>
            {theme === 'dark' ? 'Light theme' : 'Dark theme'}
          </MenuItem>
          <MenuItem
            icon={<CircleHelp className="h-4 w-4" />}
            onSelect={() => window.open(DOCS_BASE, '_blank', 'noreferrer')}
          >
            Help &amp; docs
          </MenuItem>
          <MenuSeparator />
          {/* Focus mode is the default, so this item is mostly the way
              *back* — and the only discoverable one, since ⌘. is a keystroke
              nobody has been taught. It stays in both renderings for that
              reason. */}
          <MenuItem
            icon={
              focusMode ? (
                <Minimize2 className="h-4 w-4" />
              ) : (
                <Maximize2 className="h-4 w-4" />
              )
            }
            onSelect={onToggleFocusMode}
          >
            <span className="flex-1">{focusMode ? 'Show the toolbar' : 'Focus mode'}</span>
            <kbd className="rounded-sm border border-line-2 px-1 font-mono text-xs text-ink-3">
              ⌘.
            </kbd>
          </MenuItem>
          {/* Beneath focus mode, because both are "put the editor back
              the way I can work in it" — and in the overflow rather than the
              bar, because you press it on the day a dock ends up somewhere
              you cannot drag it back from, and not otherwise.

              Focus mode is pointedly *not* one of the things it resets: that
              default is on, so a reset would hide the toolbar this item
              lives on, and a control that removes itself when pressed is not
              a way back from anything (`editor-prefs.ts`). */}
          <MenuItem
            icon={<LayoutDashboard className="h-4 w-4" />}
            onSelect={() => resetEditorLayout()}
          >
            Reset layout
          </MenuItem>
        </MenuContent>
      </Menu>
  );
}
