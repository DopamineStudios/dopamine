from __future__ import annotations

from typing import Any


class ServiceContainer:
    """Centralized dependency injection container for Dopamine services and managers."""

    def __init__(self, db: Any = None):
        self.db = db
        self.services: dict[str, Any] = {}

    def register(self, name: str, service: Any) -> None:
        self.services[name] = service

    def get(self, name: str) -> Any | None:
        return self.services.get(name)
