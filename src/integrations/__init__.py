from importlib import import_module

_EXPORTS = {
    "Integration": (".integration", "Integration"),
    "IntegrationError": (".integration", "IntegrationError"),
    "LoginFailed": (".integration", "LoginFailed"),
    "Stremio": (".stremio", "Stremio"),
    "Jellyfin": (".jellyfin", "Jellyfin"),
    "Nuvio": (".nuvio", "Nuvio"),
    "EngineError": (".nuvio", "EngineError"),
    "Images": (".images", "Images"),
    "MediaHub": (".hub", "MediaHub"),
}


def __getattr__(name: str):
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr = target
    value = getattr(import_module(module_name, __name__), attr)
    globals()[name] = value
    return value
