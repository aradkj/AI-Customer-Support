"""EventBus backend factory wired from runtime Settings (no silent downgrade)."""

from app.core.config import Settings
from app.modules.events.bus import EventBus, org_event_bus


def build_event_bus(settings: Settings) -> tuple[EventBus, bool]:
    """Construct the configured EventBus. Returns ``(bus, owns_resource)``."""
    if settings.event_bus_backend == "redis":
        from app.modules.events.redis_bus import RedisStreamsEventBus

        bus = RedisStreamsEventBus.from_url(
            settings.redis_url,
            stream_prefix=settings.event_bus_stream_prefix,
            maxlen=settings.event_bus_stream_maxlen,
        )
        return bus, True
    return org_event_bus, False
