__all__ = ["CSRACore", "Upsampler"]

def __getattr__(nombre):
    if nombre in __all__:
        from importlib import import_module

        return getattr(import_module(".csra_core", __name__), nombre)
    raise AttributeError(f"module {__name__!r} has no attribute {nombre!r}")