"""Standalone stdio entrypoint: python -m reconcileos_mcp."""

from __future__ import annotations

import logging
import sys

import anyio

from .config import ConfigError, load_config
from .contract import ContractError, load_contract
from .runtime import McpRuntime
from .server import serve_stdio


def _configure_stderr_logging() -> None:
    logging.basicConfig(
        stream=sys.stderr,
        level=logging.WARNING,
        format="%(levelname)s %(name)s %(message)s",
        force=True,
    )


def main() -> int:
    try:
        config = load_config()
        contract = load_contract()
    except (ConfigError, ContractError) as exc:
        sys.stderr.write(f"reconcileos-mcp: {exc}\n")
        return 2
    _configure_stderr_logging()
    runtime = McpRuntime(config, contract)
    try:
        anyio.run(serve_stdio, runtime)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        sys.stderr.write(f"reconcileos-mcp: fatal error ({type(exc).__name__})\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
