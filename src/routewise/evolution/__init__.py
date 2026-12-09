"""Read-only session-evolution analytics (first-answer acceptance by actual model).

See docs/session-evolution-plan.md and docs/evolution/feasibility.md. Nothing here
changes routing weights, budgets, model selection, or any production config
semantics; it only reads the local usage ledger and classifies locally-supplied
text. v1 is scoped to opted-in Hermes sessions (see feasibility.md).
"""
