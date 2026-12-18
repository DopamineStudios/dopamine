from __future__ import annotations

from dopamine.core.config import COMMAND_PREFIX
from dopamine.core.container import ServiceContainer


def test_service_container():
    container = ServiceContainer()
    container.register("test_service", "hello")
    assert container.get("test_service") == "hello"
    assert container.get("nonexistent") is None


def test_config_constants():
    assert COMMAND_PREFIX == "!!"
