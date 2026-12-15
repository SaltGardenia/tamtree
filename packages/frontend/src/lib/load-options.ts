/**
 * The `load_options_method` registry's first real entries.
 *
 * A manifest naming a method the frontend does not know already degrades to an
 * empty select rather than throwing, so this file is purely additive — nothing
 * that existed before it behaves differently.
 *
 * It lives apart from `param-fields.tsx` and mutates the registry at module load
 * because the alternative is a cycle: the loaders need the API clients, and a
 * page that imports a field control would then import itself back through them.
 * Imported once from the app root; importing it twice is harmless (assignment,
 * not append).
 */
import { LOAD_OPTIONS_METHODS } from '../components/fields/param-fields';
import { listApps } from './api/apps';
import { listDigests } from './api/flows';
import { detectorCopy, listGuardrails } from './api/guardrails';
import { isUsable, listKnowledgeBases } from './api/knowledge';

/** `Search Knowledge`'s knowledge-base picker. */
LOAD_OPTIONS_METHODS.knowledge_bases = async () => {
  const { items } = await listKnowledgeBases();
  // A draft is not finished, and nothing may use it.
  return items.filter(isUsable).map((kb) => ({ value: kb.id, label: kb.name }));
};

/**
 * `Check`'s detector picker.
 *
 * `/api/guardrails` returns *every registered detector* with its effective
 * view, not only the ones a workspace has overridden — which is the whole
 * reason this param is dynamic rather than a static option list: an installed
 * plugin's check appears in the node with no frontend change. `detectorCopy`
 * gives the plain-language name and falls back to the slug for exactly that
 * case, so a new detector degrades to something readable instead of vanishing.
 */
LOAD_OPTIONS_METHODS.guardrail_detectors = async () => {
  const { items } = await listGuardrails();
  return items.map((rule) => ({ value: rule.detector, label: detectorCopy(rule.detector).name }));
};

/**
 * The App node's App picker.
 *
 * The value is the App's `id`, and the label carries the slug because that is
 * the name the CLI, the manifest and the git binding all use — an author
 * reading `pricing-engine` in the panel and `tamtree publish --app
 * pricing-engine` in their terminal should not have to work out that they are
 * the same thing. The version and entrypoint that complete the pin depend on
 * the App chosen here, and this registry's loaders take no arguments, so those
 * two stay text fields until the App node gets its own panel.
 */
LOAD_OPTIONS_METHODS.apps = async () => {
  const apps = await listApps();
  return apps.map((app) => ({ value: app.id, label: `${app.name} (${app.slug})` }));
};

/**
 * Add to Digest's digest picker: the workspace's *active* Digest Triggers.
 *
 * The value is the digest's name, never the trigger id — republishing a flow
 * recreates its trigger rows, and a step pointing at an id would break on the
 * receiving flow's next edit. The label names the flow too, because "which
 * workflow will these items start?" is the question the author is answering.
 */
LOAD_OPTIONS_METHODS.digests = async () => {
  const { items } = await listDigests();
  return items.map((digest) => ({
    value: digest.digest_name,
    label: `${digest.digest_name} (${digest.flow_name})`,
  }));
};

export {};
