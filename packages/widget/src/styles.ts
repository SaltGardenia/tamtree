// All widget CSS, scoped under `.tamtree-widget` and injected once into the
// host page. Kept as a string (not an external stylesheet) so the runtime
// makes zero external requests beyond the API (P8.1). Theming flows through the
// `--tt-accent` custom property set from the widget config; the chat, composer,
// and the bubble/window/fullscreen/inline display modes land in P8.2.
//
// Motion (Phase 1 polish) is plain CSS transitions/keyframes — no JS animation
// dependency, consistent with the caret blink and typing-dot bounce that were
// here already. Everything new lives under the `prefers-reduced-motion:
// no-preference` block near the bottom, so a visitor who asked for less motion
// gets today's instant, non-animated shell rather than a degraded one. The
// `--tt-*` motion tokens are the shared vocabulary later components (choice
// buttons, banners, step indicator) reuse instead of inventing their own timing.

export const WIDGET_STYLES = `
.tamtree-widget {
  --tt-accent: #1f6f43;
  --tt-fg: #1a1a1a;
  --tt-bg: #ffffff;
  --tt-muted: #6b6b6b;
  --tt-user-bg: var(--tt-accent);
  --tt-agent-bg: #f1f1f0;
  --tt-hairline: #e7e7e5;
  --tt-badge: #d93a3f;
  --tt-press: 0.1s ease;
  --tt-hover: 0.15s ease;
  --tt-enter: 160ms cubic-bezier(0.16, 1, 0.3, 1);
  --tt-exit: 140ms ease-in;
  position: fixed;
  bottom: 20px;
  z-index: 2147483000;
  font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
  font-size: 14px;
  line-height: 1.5;
  color: var(--tt-fg);
}
.tamtree-widget.tt-right { right: 20px; }
.tamtree-widget.tt-left { left: 20px; }
.tamtree-widget.tt-mode-inline { position: static; }
.tamtree-widget * { box-sizing: border-box; }

.tamtree-widget .tt-launcher {
  position: relative;
  width: 56px;
  height: 56px;
  border-radius: 50%;
  border: none;
  cursor: pointer;
  background: var(--tt-accent);
  color: #fff;
  box-shadow: 0 6px 20px rgba(0, 0, 0, 0.25);
  display: flex;
  align-items: center;
  justify-content: center;
}
.tamtree-widget .tt-launcher svg { width: 26px; height: 26px; }

/* Unread badge. The --tt-bg ring keeps it legible on any configured accent. */
.tamtree-widget .tt-unread {
  position: absolute;
  top: -1px;
  right: -1px;
  min-width: 20px;
  height: 20px;
  padding: 0 5px;
  border-radius: 999px;
  border: 2px solid var(--tt-bg);
  background: var(--tt-badge);
  color: #fff;
  font-size: 11px;
  font-weight: 700;
  line-height: 16px;
  text-align: center;
}

.tamtree-widget .tt-panel {
  position: absolute;
  bottom: 72px;
  width: 360px;
  max-width: calc(100vw - 40px);
  height: 520px;
  max-height: calc(100vh - 120px);
  background: var(--tt-bg);
  border-radius: 14px;
  box-shadow: 0 12px 40px rgba(0, 0, 0, 0.28);
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
/* Grow from the launcher corner, not the panel centre. */
.tamtree-widget.tt-right .tt-panel { right: 0; transform-origin: 100% 100%; }
.tamtree-widget.tt-left .tt-panel { left: 0; transform-origin: 0 100%; }

/* Display modes (P8.2). */
.tamtree-widget .tt-panel.tt-window { width: 420px; height: 640px; }
.tamtree-widget .tt-panel.tt-fullscreen {
  position: fixed;
  inset: 0;
  width: 100vw;
  height: 100vh;
  max-width: 100vw;
  max-height: 100vh;
  border-radius: 0;
}
.tamtree-widget .tt-panel.tt-inline {
  position: static;
  width: 100%;
  height: 100%;
  min-height: 420px;
  box-shadow: none;
  border: 1px solid var(--tt-hairline);
}

/* Expand toggle (shipped by default on every widget): forces a fullscreen
   overlay on top of whichever mode is configured, including inline. Placed
   after the mode rules above so it wins on equal specificity. */
.tamtree-widget .tt-panel.tt-expanded {
  position: fixed;
  inset: 0;
  width: 100vw;
  height: 100vh;
  max-width: 100vw;
  max-height: 100vh;
  border-radius: 0;
}

.tamtree-widget .tt-header {
  background: var(--tt-accent);
  color: #fff;
  padding: 14px 16px;
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex: none;
}
.tamtree-widget .tt-title { font-weight: 600; }
.tamtree-widget .tt-header-actions { display: flex; align-items: center; gap: 2px; flex: none; }
.tamtree-widget .tt-newchat,
.tamtree-widget .tt-expand,
.tamtree-widget .tt-close {
  background: transparent;
  border: none;
  color: #fff;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  width: 30px;
  height: 30px;
  border-radius: 8px;
  padding: 0;
}
.tamtree-widget .tt-newchat:hover,
.tamtree-widget .tt-expand:hover,
.tamtree-widget .tt-close:hover { background: rgba(255, 255, 255, 0.15); }
.tamtree-widget .tt-newchat svg,
.tamtree-widget .tt-expand svg { width: 17px; height: 17px; }
.tamtree-widget .tt-close { font-size: 20px; line-height: 1; }
.tamtree-widget .tt-body {
  flex: 1;
  padding: 16px;
  overflow-y: auto;
}
.tamtree-widget .tt-greeting { color: var(--tt-muted); }

/* Transcript. */
.tamtree-widget .tt-messages { display: flex; flex-direction: column; gap: 10px; }
.tamtree-widget .tt-msg {
  max-width: 85%;
  padding: 8px 12px;
  border-radius: 14px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.tamtree-widget .tt-msg-user {
  align-self: flex-end;
  background: var(--tt-user-bg);
  color: #fff;
  border-bottom-right-radius: 4px;
}
/* Chat midturn message B6: sent while the assistant was still answering. */
.tamtree-widget .tt-msg-queued { opacity: 0.7; }
.tamtree-widget .tt-queued {
  display: block;
  margin-top: 2px;
  font-size: 11px;
  font-weight: 600;
  letter-spacing: 0.05em;
  text-transform: uppercase;
  opacity: 0.85;
}
.tamtree-widget .tt-msg-assistant {
  align-self: flex-start;
  background: var(--tt-agent-bg);
  color: var(--tt-fg);
  border-bottom-left-radius: 4px;
}
.tamtree-widget .tt-msg-assistant.tt-streaming::after {
  content: "▍";
  margin-left: 1px;
  animation: tt-blink 1s steps(2, start) infinite;
}
@keyframes tt-blink { to { visibility: hidden; } }
.tamtree-widget .tt-cite { font: inherit; font-size: 0.75em; line-height: 0; vertical-align: super; cursor: pointer; opacity: 0.8; background: none; border: 0; padding: 0; color: inherit; text-decoration: underline dotted; }
.tamtree-widget .tt-cite-pop { font-size: 12px; padding: 8px 10px; border: 1px solid rgba(127,127,127,0.35); border-radius: 8px; display: flex; flex-direction: column; gap: 2px; }
.tamtree-widget .tt-cite-pop a { color: inherit; }
.tamtree-widget .tt-cite-close { align-self: flex-end; font: inherit; font-size: 11px; background: none; border: 0; padding: 0; cursor: pointer; opacity: 0.7; color: inherit; text-decoration: underline; }
.tamtree-widget .tt-cited { display: flex; flex-direction: column; gap: 4px; align-self: flex-start; max-width: 100%; }
.tamtree-widget .tt-sources { font-size: 12px; opacity: 0.85; padding: 0 4px; }
.tamtree-widget .tt-sources summary { cursor: pointer; }
.tamtree-widget .tt-sources ol { margin: 4px 0 0; padding-left: 20px; }
.tamtree-widget .tt-sources a { color: inherit; }
.tamtree-widget .tt-source-snippet { margin: 2px 0 6px; opacity: 0.8; }
.tamtree-widget .tt-msg p { margin: 0 0 8px; }
.tamtree-widget .tt-msg p:last-child { margin-bottom: 0; }
.tamtree-widget .tt-msg ul,
.tamtree-widget .tt-msg ol { margin: 0 0 8px; padding-left: 20px; }
.tamtree-widget .tt-msg code {
  background: rgba(0, 0, 0, 0.06);
  padding: 1px 4px;
  border-radius: 4px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12.5px;
}
.tamtree-widget .tt-msg pre {
  background: rgba(0, 0, 0, 0.06);
  padding: 10px 12px;
  border-radius: 8px;
  overflow-x: auto;
  margin: 0 0 8px;
}
.tamtree-widget .tt-msg pre code { background: none; padding: 0; }
.tamtree-widget .tt-msg a { color: var(--tt-accent); }

.tamtree-widget .tt-typing { display: flex; gap: 4px; padding: 10px 4px; }
.tamtree-widget .tt-typing span {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--tt-muted);
  opacity: 0.5;
  animation: tt-bounce 1.2s infinite ease-in-out;
}
.tamtree-widget .tt-typing span:nth-child(2) { animation-delay: 0.15s; }
.tamtree-widget .tt-typing span:nth-child(3) { animation-delay: 0.3s; }
@keyframes tt-bounce { 0%, 60%, 100% { transform: translateY(0); } 30% { transform: translateY(-4px); } }

/* T3.1: the 'grounded'-tier step indicator, in place of the typing dots. One
   pulsing dot from the same tt-bounce family (not a new pattern) plus a
   label that crossfades on change via tt-msg-in + a remount key, not JS. */
.tamtree-widget .tt-step { display: flex; align-items: center; gap: 7px; padding: 10px 4px; color: var(--tt-muted); font-size: 13px; }
.tamtree-widget .tt-step-dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--tt-accent);
  opacity: 0.5;
  animation: tt-bounce 1.2s infinite ease-in-out;
}

.tamtree-widget .tt-error { color: #b3261e; margin: 8px 0 0; }

/* T3.2: the guardrail notice, 'grounded' tier only. Same low-emphasis card
   as tt-notice (the approval banner) — this is information, not an alarm. */
.tamtree-widget .tt-guardrail-notice {
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--tt-hairline);
  background: var(--tt-agent-bg);
  color: var(--tt-muted);
  font-size: 12.5px;
}

/* Human-in-the-loop (§6.8). Choice buttons answer an \`input\` interrupt; the
   notice explains an \`approval\` wait and offers the visitor's own stop. */
.tamtree-widget .tt-choices {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
}
.tamtree-widget .tt-choice {
  border: 1px solid var(--tt-accent);
  border-radius: 999px;
  background: transparent;
  color: var(--tt-accent);
  font: inherit;
  font-size: 13px;
  padding: 6px 14px;
  cursor: pointer;
}
.tamtree-widget .tt-choice:hover { background: var(--tt-accent); color: #fff; }
.tamtree-widget .tt-chosen {
  margin-top: 10px;
  align-self: flex-start;
  display: inline-block;
  padding: 5px 12px;
  border-radius: 999px;
  background: var(--tt-agent-bg);
  color: var(--tt-muted);
  font-size: 12.5px;
}
.tamtree-widget .tt-notice {
  margin-top: 10px;
  padding: 10px 12px;
  border-radius: 10px;
  border: 1px solid var(--tt-hairline);
  background: var(--tt-agent-bg);
  color: var(--tt-fg);
  font-size: 13px;
}
.tamtree-widget .tt-notice-text { display: block; }
/* Low-emphasis on purpose: "available", not "alarm" — a destructive-red
   button would read as though something had gone wrong, when nothing has. */
.tamtree-widget .tt-cancel {
  margin-top: 6px;
  border: none;
  background: none;
  padding: 0;
  font: inherit;
  font-size: 12.5px;
  color: var(--tt-muted);
  text-decoration: underline;
  cursor: pointer;
}
.tamtree-widget .tt-cancel:hover:not(:disabled) { color: var(--tt-fg); }
.tamtree-widget .tt-cancel:disabled { opacity: 0.6; cursor: default; }

/* Composer. */
.tamtree-widget .tt-composer {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 12px;
  border-top: 1px solid var(--tt-hairline);
  flex: none;
}
.tamtree-widget .tt-composer-row { display: flex; align-items: flex-end; gap: 8px; }
.tamtree-widget .tt-file-input { display: none; }
.tamtree-widget .tt-attach {
  flex: none;
  width: 38px;
  height: 38px;
  border: 1px solid var(--tt-hairline);
  border-radius: 10px;
  background: var(--tt-bg);
  color: var(--tt-muted);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
}
.tamtree-widget .tt-attach:hover:not(:disabled) {
  background: rgba(0, 0, 0, 0.04);
  color: var(--tt-fg);
}
.tamtree-widget .tt-attach:disabled { opacity: 0.45; cursor: default; }
.tamtree-widget .tt-attach svg { width: 18px; height: 18px; }
/* Attachment chips (composer pending list + sent user turns). */
.tamtree-widget .tt-attachments,
.tamtree-widget .tt-msg-files { display: flex; flex-wrap: wrap; gap: 6px; }
.tamtree-widget .tt-msg-files { margin-top: 6px; }
.tamtree-widget .tt-file-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  max-width: 100%;
  padding: 3px 8px;
  border-radius: 999px;
  background: rgba(0, 0, 0, 0.06);
  color: var(--tt-fg);
  font-size: 12px;
  overflow-wrap: anywhere;
}
.tamtree-widget .tt-msg-user .tt-file-chip { background: rgba(255, 255, 255, 0.22); color: #fff; }
.tamtree-widget .tt-file-chip svg { width: 12px; height: 12px; flex: none; }
.tamtree-widget .tt-file-remove {
  border: none;
  background: none;
  color: inherit;
  cursor: pointer;
  font-size: 15px;
  line-height: 1;
  padding: 0 0 0 2px;
}
.tamtree-widget .tt-file-error { color: #b3261e; font-size: 12px; align-self: center; }
.tamtree-widget .tt-input {
  flex: 1;
  resize: none;
  border: 1px solid var(--tt-hairline);
  border-radius: 10px;
  padding: 8px 10px;
  font: inherit;
  color: var(--tt-fg);
  background: var(--tt-bg);
  max-height: 120px;
}
.tamtree-widget .tt-input:focus { outline: 2px solid var(--tt-accent); outline-offset: -1px; }
.tamtree-widget .tt-send {
  flex: none;
  width: 38px;
  height: 38px;
  border: none;
  border-radius: 10px;
  background: var(--tt-accent);
  color: #fff;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
}
.tamtree-widget .tt-send:hover:not(:disabled) { filter: brightness(1.1); }
.tamtree-widget .tt-send:disabled { opacity: 0.45; cursor: default; }
.tamtree-widget .tt-send svg { width: 18px; height: 18px; }

/* Motion. Gated as a whole, so prefers-reduced-motion: reduce gets the plain,
   instant shell rather than a half-animated one. */
@media (prefers-reduced-motion: no-preference) {
  .tamtree-widget .tt-panel { animation: tt-panel-in var(--tt-enter) both; }
  .tamtree-widget .tt-panel.tt-closing { animation: tt-panel-out var(--tt-exit) both; }
  .tamtree-widget .tt-msg,
  .tamtree-widget .tt-choices,
  .tamtree-widget .tt-chosen,
  .tamtree-widget .tt-notice,
  .tamtree-widget .tt-guardrail-notice,
  .tamtree-widget .tt-step-label { animation: tt-msg-in 150ms ease-out both; }
  .tamtree-widget .tt-launcher::after {
    content: "";
    position: absolute;
    inset: 0;
    border-radius: 50%;
    border: 2px solid var(--tt-accent);
    pointer-events: none;
    /* Base is invisible: once the two rings finish the launcher settles back
       to a plain circle instead of keeping a solid ring around it. */
    opacity: 0;
    animation: tt-pulse 2.2s ease-out 2;
  }
  .tamtree-widget .tt-unread { animation: tt-msg-in 200ms ease-out both; }
  .tamtree-widget .tt-body { scroll-behavior: smooth; }
  .tamtree-widget .tt-launcher,
  .tamtree-widget .tt-newchat,
  .tamtree-widget .tt-expand,
  .tamtree-widget .tt-close,
  .tamtree-widget .tt-attach,
  .tamtree-widget .tt-send,
  .tamtree-widget .tt-file-remove {
    transition: transform var(--tt-press), background var(--tt-hover),
      color var(--tt-hover), filter var(--tt-hover), opacity var(--tt-hover);
  }
  .tamtree-widget .tt-launcher:hover { transform: scale(1.05); }
  .tamtree-widget .tt-launcher:active,
  .tamtree-widget .tt-newchat:active:not(:disabled),
  .tamtree-widget .tt-expand:active:not(:disabled),
  .tamtree-widget .tt-close:active,
  .tamtree-widget .tt-attach:active:not(:disabled),
  .tamtree-widget .tt-send:active:not(:disabled) { transform: scale(0.96); }
}

@keyframes tt-panel-in {
  from { opacity: 0; transform: translateY(8px) scale(0.96); }
  to { opacity: 1; transform: none; }
}
@keyframes tt-panel-out {
  from { opacity: 1; transform: none; }
  to { opacity: 0; transform: translateY(8px) scale(0.96); }
}
@keyframes tt-msg-in {
  from { opacity: 0; transform: translateY(4px); }
  to { opacity: 1; transform: none; }
}
@keyframes tt-pulse {
  from { opacity: 0.5; transform: scale(1); }
  to { opacity: 0; transform: scale(1.45); }
}

@media (prefers-color-scheme: dark) {
  .tamtree-widget {
    --tt-fg: #f4f4f2;
    --tt-bg: #1e1e1e;
    --tt-muted: #a0a0a0;
    --tt-agent-bg: #2b2b2b;
    --tt-hairline: #3a3a3a;
  }
  .tamtree-widget .tt-msg code,
  .tamtree-widget .tt-msg pre,
  .tamtree-widget .tt-file-chip { background: rgba(255, 255, 255, 0.08); }
}
`;
