"""Every name bridgectl_lib defines, read through one object, for tests that read them.

Code in the package calls another module's functions through that module (azure.run_az), so
a patch reaches every caller only on the defining module. This view refuses writes: a
mock.patch.object(bridgectl, ...) fails loudly instead of patching a copy nothing reads.
"""

import importlib
import pkgutil
import sys
import types
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bridgectl_lib

MODULES = tuple(
    importlib.import_module(f"{bridgectl_lib.__name__}.{info.name}") for info in pkgutil.iter_modules(bridgectl_lib.__path__)
)


CONSTANTS = importlib.import_module(f"{bridgectl_lib.__name__}.constants")


def defining_module(name):
    """The module whose globals hold the name's definition, not an import of it."""
    for module in MODULES:
        value = vars(module).get(name, CONSTANTS)
        if value is CONSTANTS or isinstance(value, types.ModuleType):
            continue
        imported = value.__module__ != module.__name__ if callable(value) else name in vars(CONSTANTS)
        if imported and module is not CONSTANTS:
            continue
        return module
    raise AttributeError(f"bridgectl_lib defines no {name}")


class ReadOnlyView:
    def __getattr__(self, name):
        return getattr(defining_module(name), name)

    def __setattr__(self, name, value):
        raise AttributeError(f"patch {defining_module(name).__name__}.{name}, the module that looks it up, not this view")

    def __delattr__(self, name):
        self.__setattr__(name, None)


bridgectl = ReadOnlyView()
