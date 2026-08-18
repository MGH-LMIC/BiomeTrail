"""Deterministic self-evolve harness — the Probe/Propose/Delta/Approve/Apply substrate.

The agentic loop (parallel propose-agents) sits on top of this; these modules are the
test-pinned safety substrate that makes the loop incapable of corrupting the canonical pool
or the served graph. See the project documentation.
"""
