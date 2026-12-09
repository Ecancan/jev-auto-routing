"""Routewise: loopback OpenAI-compatible provider that keeps ``auto`` visible.

Public entry points:
    python -m routewise              start the loopback proxy (8766)
    python -m routewise route ...    one-off routing decision / harness launch
    python -m routewise install ...  register the provider with Hermes/OpenCode
"""
__version__ = "0.3.0"

__all__ = ["__version__"]
