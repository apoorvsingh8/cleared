"""External integrations owned by Cleared.

The package intentionally exposes one schema hook so the application lifespan
can create integration-owned tables without coupling them to ``app.db``.
"""

from .schema import ensure_schema

__all__ = ["ensure_schema"]
