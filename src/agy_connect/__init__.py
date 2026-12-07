"""agy-connect: read, watch and talk to your Antigravity desktop agents from anywhere."""

__version__ = "0.1.0"

from .core import Agy, AgyError, discover  # noqa: E402

__all__ = ["Agy", "AgyError", "discover", "__version__"]
