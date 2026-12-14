"""Action plans (AK07, ASK-PLAN): Kora proposes changes as a plan, the user
reviews and approves it, and a durable workflow runs the steps.

- ``state``: the allowed status changes of plans and steps.
- ``drafting``: turns the model's write calls into a plan, previewed by code.
- ``decisions``: approve, reject, edit, stop and refresh.
- ``execution``: runs one step, re-checking who may do it; settles the plan.
- ``starter``: starts the workflow from the outbox event.
- ``events``: frames to the user's devices, pushes and the plan as clients see it.
"""
