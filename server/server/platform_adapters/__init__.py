_ADAPTER_CACHE = {}


def get_adapter(_platform: str = 'bluesky', user=None):
    """Return the Bluesky adapter used by the current feed pipeline."""
    cache_key = getattr(user, 'did', None)
    if cache_key in _ADAPTER_CACHE:
        return _ADAPTER_CACHE[cache_key]

    from server.platform_adapters.bluesky_adapter import BlueskyAdapter
    adapter = BlueskyAdapter(user=user)
    _ADAPTER_CACHE[cache_key] = adapter
    return adapter
