"""agy-connect: read, watch and talk to your Antigravity desktop agents from anywhere."""

__version__ = "0.1.0"

from .core import Agy, AgyError, Hub, discover, discover_all  # noqa: E402

__all__ = ["Agy", "AgyError", "Hub", "discover", "discover_all", "__version__"]
