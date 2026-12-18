"""Shared text normalization for the reading tests (issue #189).

The #105/#148 reading tests guard comment wording in source
files, not comment layout: strip leading comment markers and
collapse whitespace so a phrase wrapped across comment lines
reads as one. That logic was duplicated across the two files;
it lives here now so a third reading test reuses it instead of
copying it again.

Deliberately separate from tests/helpers.py, which imports
trade: reading tests stay import-light and offline.
"""
import ast
import re


def normalized_file_text(path):
    """File text with leading '#' comment markers stripped per
    line and all whitespace runs collapsed to single spaces."""
    with open(path) as f:
        lines = [re.sub(r'^\s*#\s?', '', line) for line in f]
    return re.sub(r'\s+', ' ', ' '.join(lines))


def uses_shared_normalized_file_text(tree):
    """True iff an AST imports normalized_file_text from
    reading_helpers, calls it, and never rebinds the name.

    Issue #221 (PR #220 review nit): import+call alone is
    shadowable -- a local ``def normalized_file_text`` after the
    import rebinds the name, so the call no longer reaches the
    shared helper while both AST checks still pass. Any other
    binding of the name (def/class, assignment, parameter,
    comprehension/with/except target, or an import from anywhere
    else) therefore fails the pin. Conservative by design: a
    same-named local in an unrelated scope also fails, which is
    fine for a guard pin -- rename the local.
    """
    name = 'normalized_file_text'
    imports = calls = False
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                bound = alias.asname or alias.name
                if bound != name:
                    continue
                if (node.module == 'reading_helpers'
                        and alias.name == name):
                    imports = True
                else:
                    return False
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if (alias.asname or alias.name.split('.')[0]) == name:
                    return False
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                               ast.ClassDef)):
            if node.name == name:
                return False
        elif isinstance(node, ast.arg):
            if node.arg == name:
                return False
        elif isinstance(node, ast.Name):
            if node.id == name and isinstance(
                    node.ctx, (ast.Store, ast.Del)):
                return False
        elif isinstance(node, ast.ExceptHandler):
            if node.name == name:
                return False
        elif isinstance(node, ast.Call):
            if (isinstance(node.func, ast.Name)
                    and node.func.id == name):
                calls = True
        # match-statement captures (Python 3.10+)
        elif type(node).__name__ in ('MatchAs', 'MatchStar'):
            if getattr(node, 'name', None) == name:
                return False
        elif type(node).__name__ == 'MatchMapping':
            if getattr(node, 'rest', None) == name:
                return False
    return imports and calls
