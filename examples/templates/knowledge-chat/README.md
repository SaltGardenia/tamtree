# Answer questions from your documents

A question comes in on a webhook, a Knowledge search step finds the
passages that answer it, and a Chat step writes the answer from them,
citing each passage as `[n]`.

## What's inside

- A knowledge base (`documents`) the search reads from.
- One pipeline: webhook → Knowledge search (one item with every passage) →
  Chat → reply with the answer.

## Setup

1. **Choose where the knowledge lives.** The knowledge base arrives with no
   storage, because a template never decides where your data goes. The
   install screen offers the choice; you can also make it later on the
   knowledge base's Settings tab.
2. **Add documents** on the knowledge base's page.
3. Rename the webhook path, then POST `{"question": "..."}` to it.

Each passage the search returns carries its number (`n`) and its source
(`citation`), so a later step can show where an answer came from.
