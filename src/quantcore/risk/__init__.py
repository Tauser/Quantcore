"""Risk Engine (F4.3): versioned admissibility of hypothetical strategy intents.

The Strategy Engine proposes a hypothetical intent; this package decides whether it
is admissible under a versioned policy, sizes it from a risk budget and reports the
simulated exposure after the decision. Nothing here places, routes or simulates the
execution of an order (F5/F7), and no default is a recommendation of real capital.
"""
