"""CLI for the native LLM routing gateway."""

from __future__ import annotations

from pathlib import Path

import typer

gateway_app = typer.Typer(help="Run the native LLM routing gateway.")


@gateway_app.command("serve")
def serve(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address (loopback)."),
    port: int = typer.Option(8473, "--port", help="Gateway listen port."),
    config: Path | None = typer.Option(
        None, "--config", help="Explicit routing catalogue override."
    ),
) -> None:
    """Serve the OpenAI-compatible and Anthropic-native gateway surfaces."""
    import uvicorn

    from oneiric.gateway.server import build_app
    from oneiric.routing import load_catalogue

    catalogue = load_catalogue(config)
    typer.echo(f"Oneiric gateway listening on http://{host}:{port}")
    uvicorn.run(build_app(catalogue), host=host, port=port, log_level="info")
