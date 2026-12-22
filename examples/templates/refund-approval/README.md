# Refund approval

A refund stops at an Approval step before any money moves. The reviewer sees the
customer and the amount, then approves or rejects. Approval issues the refund;
rejection records the reason and sends nothing.

**No model or credentials.** The flow only uses the manual trigger, Set Fields
and Approval steps, so it installs and runs without bindings.

## Try it

1. Open **Library → Templates**, install **Refund approval**, and open the flow.
2. Click **Plan run** with the sample request already in the trigger, then start
   the run.
3. The run parks on **Approve refund**. Approve it in the run panel.
4. The run finishes down **approved** with `status: refunded`, the amount, and
   the person who cleared it.

Reject instead to finish down **rejected**, where `reason` records what the
approver said.

## Tests

The template ships two cases: **Approval issues the refund** and **Rejection
records the reason and refunds nothing**. They replay each decision, so you can
open **Test with**, run both, and see both branches without sending anything.
