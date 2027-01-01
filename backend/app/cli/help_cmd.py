"""help 命令：列出所有可用命令与简介。

用法::

    PYTHONPATH=backend python3 -m app.cli help
"""

from __future__ import annotations

import typer
from typer.models import CommandInfo

from app.cli import cli


def _command_summary(command: CommandInfo) -> str:
    """取命令的一段简短说明，即命令 docstring 的首行。"""
    text = command.help or ""
    if not text and command.callback is not None:
        text = command.callback.__doc__ or ""
    lines = [line.strip() for line in text.strip().splitlines() if line.strip()]
    return lines[0] if lines else ""


@cli.command("help")
def help_command() -> None:
    """列出所有可用命令及简要说明。"""
    typer.echo("可用命令：")
    for command in cli.registered_commands:
        if command.hidden:
            continue
        name = command.name or (command.callback.__name__ if command.callback else "")
        typer.echo(f"  {name:<16} {_command_summary(command)}")
    typer.echo("")
    typer.echo("查看某个命令的参数详情：PYTHONPATH=backend python3 -m app.cli <命令> --help")
