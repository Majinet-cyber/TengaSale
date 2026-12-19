"""Demo and sample-data commands never run on the live server."""
import os

from django.core.management.base import CommandError


def refuse_on_live_server(what: str = "This command creates sample records") -> None:
    """Render sets RENDER on every service and shell. There is deliberately no override."""
    if os.environ.get("RENDER"):
        raise CommandError(f"{what}. It cannot run on the live server.")
