"""pytest entry point; the sandbox bootstrap lives in tests/__init__.py so a
plain ``python -m unittest`` run gets the same isolation."""
import tests  # noqa: F401  (side effect: sys.path + sandboxed state directories)
