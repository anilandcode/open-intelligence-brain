"""Open Intelligence Brain Python SDK."""

from .cli import main as cli_main
from .client import Brain, BrainClient, BrainError

__version__ = "2.12.1"
__all__ = ["Brain", "BrainClient", "BrainError", "cli_main"]
