"""The fixed text of a production module, for tests that hold the simulated desktop to production's wording.

The simulated desktop repeats what the production tools say when they refuse a request or find nothing.
A test that only compared the fixture with a copy of the sentence would keep passing after the product
was reworded. said_by() therefore looks for the fixed part of a sentence in the source of the production
module that says it: the string constants of the module, with adjacent literals joined as Python joins
them and an f-string split at its fields. Nothing is imported from the fixture and nothing is run.
"""

import ast
import importlib
import inspect
from functools import lru_cache


@lru_cache(maxsize=None)
def constants(module):
    """Every piece of fixed text in the module happy_bot.<module>."""
    source = inspect.getsource(importlib.import_module("happy_bot." + module))
    return [node.value for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)]


def said_by(module, fragment):
    """Whether the production module holds the fragment as fixed text."""
    return any(fragment in constant for constant in constants(module))
