"""/routewise — Routewise call counts per provider/model and quota windows (read-only)."""
from . import report


def _handle(raw_args: str = "") -> str:
    return report.build(raw_args)


def register(ctx):
    ctx.register_command("routewise", handler=_handle,
                         description="Routewise çağrı/model kullanımı ve kota pencereleri",
                         args_hint="[7d|12h|modeller|limitler|help]")
