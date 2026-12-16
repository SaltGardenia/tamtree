import { useEffect, useMemo, type Dispatch, type SetStateAction } from 'react';
import type { ReactFlowInstance } from '@xyflow/react';

import type { Command } from '../CommandPalette';
import type { CanvasNode } from '../convert';
import { isEditableTarget } from './keyboard';

/** What the canvas hands its command list and shortcuts. */
export interface CanvasCommandsInput {
  isCrew: boolean;
  openAddCatalogue: () => void;
  onTestRun?: () => void;
  runPending?: boolean;
  showMiniMap: boolean;
  setShowMiniMap: Dispatch<SetStateAction<boolean>>;
  dockOpen: boolean;
  toggleDock: () => void;
  focusMode?: boolean;
  onToggleFocusMode?: () => void;
  nodes: CanvasNode[];
  fitView: ReactFlowInstance['fitView'];
  jumpToNode: (nodeId: string) => void;
  catalogueOpen: boolean;
  paletteOpen: boolean;
  setPaletteOpen: Dispatch<SetStateAction<boolean>>;
  frozen: boolean;
  runDrawer: { toggleExpand: () => void };
}

/** The ⌘K palette's commands, plus the document-level shortcuts the canvas
 *  owns while it is mounted: ⌘K (palette), `/` (add a step), ⌘⇧F (expand the
 *  run view). */
export function useCanvasCommands({
  isCrew,
  openAddCatalogue,
  onTestRun,
  runPending,
  showMiniMap,
  setShowMiniMap,
  dockOpen,
  toggleDock,
  focusMode,
  onToggleFocusMode,
  nodes,
  fitView,
  jumpToNode,
  catalogueOpen,
  paletteOpen,
  setPaletteOpen,
  frozen,
  runDrawer,
}: CanvasCommandsInput): Command[] {
  /* What ⌘K can do right now. Built here because only the canvas knows: a crew
     has no test run, a run already in flight can't start another, and the list
     of steps is the graph. `disabledReason` rather than omission wherever the
     command *exists* but can't fire — "why isn't Run here?" has to have an
     answer, and a list that changes length as you work is one you stop
     trusting. */
  const commands = useMemo<Command[]>(() => {
    const actions: Command[] = [
      {
        id: 'add-step',
        group: 'Actions',
        label: isCrew ? 'Add to your crew' : 'Add a step',
        hint: 'browse the library',
        run: () => openAddCatalogue(),
      },
    ];
    if (onTestRun) {
      actions.push({
        id: 'test-run',
        group: 'Actions',
        label: 'Plan run',
        disabledReason: runPending ? 'a run is already in flight' : null,
        run: onTestRun,
      });
    }
    actions.push(
      {
        id: 'fit-view',
        group: 'Actions',
        label: 'Fit the whole workflow on screen',
        run: () => void fitView({ padding: 0.18, maxZoom: 1, duration: 200 }),
      },
      {
        id: 'toggle-minimap',
        group: 'Actions',
        label: showMiniMap ? 'Hide the minimap' : 'Show the minimap',
        run: () => setShowMiniMap((value) => !value),
      },
      {
        id: 'toggle-dock',
        group: 'Actions',
        label: dockOpen ? 'Hide the panel' : 'Show the panel',
        hint: '⌘\\',
        run: toggleDock,
      },
    );
    /* The palette is where a keystroke people have not learned yet is
       discoverable. Absent rather than disabled for a caller with no focus mode
       to toggle — it is not a thing that editor can do. */
    if (onToggleFocusMode) {
      actions.push({
        id: 'toggle-focus',
        group: 'Actions',
        label: focusMode ? 'Show the editor chrome' : 'Focus mode — hide the chrome',
        hint: '⌘.',
        run: onToggleFocusMode,
      });
    }
    const steps: Command[] = nodes.map((node) => ({
      id: `jump-${node.id}`,
      group: 'Steps in this workflow',
      // The id, because that is what the tile's pill says and what expressions
      // reference; the type is the hint, for when you only remember that.
      label: node.data.instance.id,
      hint: node.data.manifest?.display_name ?? node.data.instance.type,
      run: () => jumpToNode(node.id),
    }));
    return [...actions, ...steps];
  }, [
    isCrew,
    openAddCatalogue,
    onTestRun,
    runPending,
    showMiniMap,
    dockOpen,
    toggleDock,
    focusMode,
    onToggleFocusMode,
    nodes,
    fitView,
    jumpToNode,
  ]);

  /* ⌘K is claimed by the editor, and only the editor: this listener exists
     only while the canvas is mounted, so the shortcut cannot leak to any other
     route. Not suppressed inside text inputs — a modified key is not something
     you type, and having to leave a param field before you can reach a command
     is exactly the friction the palette is for. It does stand aside for an
     open dialog, though: stacking a palette on the step picker would be two
     searches at once. */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'k' || !(event.metaKey || event.ctrlKey)) return;
      if (catalogueOpen) return;
      event.preventDefault();
      setPaletteOpen((value) => !value);
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [catalogueOpen]);

  /* `/` opens the add-step dialog with the current selection as context —
     the keyboard's own `+`, and the shortcut every canvas tool has trained
     people to expect. Unmodified, so unlike ⌘K it *must* stand aside for text
     input: a slash typed into a param field is a slash, and `isEditableTarget`
     is the same guard undo/redo uses. It also stands aside for an open dialog,
     including this one — reopening the picker from inside its own search box is
     how you lose what you typed. */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== '/' || event.metaKey || event.ctrlKey || event.altKey) return;
      if (catalogueOpen || paletteOpen) return;
      if (isEditableTarget(event.target)) return;
      if (frozen) return; // soft freeze
      event.preventDefault();
      openAddCatalogue();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [catalogueOpen, paletteOpen, frozen, openAddCatalogue]);

  /* Gives the run view the whole window; (answered 2026-08-17) decides
     which key does it.

     It shipped as a bare `F`, which — like `/` above and unlike ⌘K — stood
     aside for text input, correctly: an `f` typed into a param field is an `f`.
     What the browser pass found is that selecting a step *autofocuses* the
     inspector's first textarea, so the keyboard route to expand was dead in
     exactly the state you most want it: you have clicked the step you are
     debugging, and now the only way to see its run in full is the mouse.

     ⌘⇧F / Ctrl+⇧F survives text input, so the shortcut works where it is needed.
     Autofocus stays — it is what makes the panel typeable straight after a
     click, and losing that to win a keystroke is the wrong trade. `⇧` is in
     there because ⌘F is Find in every browser.

     The keyboard map owns the vocabulary this now joins (⌘E code workspace, ⌘\ Composer
     rail); until it lands, this is the first member of it. */
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'f' && event.key !== 'F') return;
      if (!(event.metaKey || event.ctrlKey) || !event.shiftKey || event.altKey) return;
      if (catalogueOpen || paletteOpen) return;
      event.preventDefault();
      runDrawer.toggleExpand();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [catalogueOpen, paletteOpen, runDrawer]);

  return commands;
}
