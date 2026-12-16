/**
 * The Add member dialog's **New agent** card, second step — name the
 * member and say what it does, and a workspace agent is created from that and
 * the member is based on it.
 *
 * It replaces the Blank member card. Every agent in a crew is a workspace
 * agent now, so a new member is a new agent. Asking for the instructions here
 * is the point: an agent created empty, in another tab, invites the
 * author to stay on the canvas and configure everything through Override —
 * an empty agent with every section overridden, which is a blank member
 * under another name. The agent page is still one click away for the rest.
 *
 * The description goes on the agent and on the member: the lead routes work
 * by member description, so an empty one costs delegation.
 */

import { useId, useState } from 'react';

import type { Agent } from '../../lib/api/agents';
import { Button, Field, Input, Modal, Textarea } from '../../components/ui';
import { NEUTRAL_AGENT_INSTRUCTIONS, useCreateAgentInPlace } from './create-agent-in-place';
import type { MemberSeed } from './AddMemberDialog';

export function NewMemberAgentDialog({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  /** The member to add, based on the agent just created. */
  onCreated: (seed: MemberSeed) => void;
}) {
  if (!open) return null;
  return <NewMemberAgentForm onClose={onClose} onCreated={onCreated} />;
}

function NewMemberAgentForm({
  onClose,
  onCreated,
}: {
  onClose: () => void;
  onCreated: (seed: MemberSeed) => void;
}) {
  const id = useId();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [instructions, setInstructions] = useState('');
  const create = useCreateAgentInPlace({
    onCreated: (agent: Agent) => {
      // The member keeps the name the author typed; the agent may carry a
      // number to stay unique in the workspace.
      onCreated({ name: name.trim(), description: description.trim(), agentId: agent.id });
      onClose();
    },
  });
  const canCreate = name.trim() !== '' && !create.isPending;
  const submit = () => {
    if (!canCreate) return;
    create.mutate({
      name: name.trim(),
      description: description.trim() || null,
      instructions: instructions.trim() || NEUTRAL_AGENT_INSTRUCTIONS,
      tab: null,
    });
  };

  return (
    <Modal
      isOpen
      onClose={onClose}
      title="New agent"
      description="Creates an agent in your workspace and adds it to this crew. You can reuse it in other crews."
      footer={
        <>
          {create.isError && (
            <p className="mr-auto self-center text-sm text-danger-ink">
              Couldn’t create the agent. Try again.
            </p>
          )}
          <Button variant="ghost" size="sm" onClick={onClose}>
            Cancel
          </Button>
          <Button size="sm" disabled={!canCreate} onClick={submit}>
            {create.isPending ? 'Creating…' : 'Create and add'}
          </Button>
        </>
      }
    >
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        <Field htmlFor={`${id}-name`} label="Name">
          <Input
            id={`${id}-name`}
            value={name}
            autoFocus
            placeholder="Researcher"
            onChange={(event) => setName(event.target.value)}
          />
        </Field>
        <Field
          htmlFor={`${id}-description`}
          label="Description"
          hint="The lead reads this to decide what to hand this member."
        >
          {(control) => (
            <Input
              {...control}
              value={description}
              placeholder="Finds and checks sources"
              onChange={(event) => setDescription(event.target.value)}
            />
          )}
        </Field>
        <Field htmlFor={`${id}-instructions`} label="Instructions">
          <Textarea
            id={`${id}-instructions`}
            value={instructions}
            rows={5}
            placeholder="What this agent does and how it should work."
            onChange={(event) => setInstructions(event.target.value)}
          />
        </Field>
      </form>
    </Modal>
  );
}
