"""Read-only diagnostics for Oneiric model routing."""

from __future__ import annotations

import json
from pathlib import Path

import typer
import yaml
from pydantic import ValidationError

from oneiric.routing import (
    Surface,
    load_catalogue,
    resolve_provider,
    resolve_task_model,
)

routing_app = typer.Typer(
    help="Inspect configured model routes without sending a request."
)


@routing_app.command("resolve")
def resolve(
    task: str,
    surface: Surface = typer.Option(Surface.ANTHROPIC, "--surface"),
    config: Path | None = typer.Option(None, "--config"),
    project_name: str = typer.Option("oneiric", "--project-name"),
    project_root: Path | None = typer.Option(None, "--project-root"),
) -> None:
    """Print the model and configured provider for a task; never print secrets."""
    try:
        catalogue = load_catalogue(
            config, project_name=project_name, project_root=project_root
        )
        model = resolve_task_model(task, catalogue)
        if model is None:
            raise LookupError(f"no model route for task {task!r}")
        provider = resolve_provider(model, surface, catalogue)
    except LookupError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from None
    except OSError, TypeError, ValueError, ValidationError, yaml.YAMLError:
        typer.echo(
            "Could not read the routing configuration; check provider and routing settings.",
            err=True,
        )
        raise typer.Exit(1) from None
    typer.echo(
        json.dumps(
            {
                "task": task,
                "model": model,
                "provider": provider.name,
                "surface": surface.value,
            }
        )
    )
