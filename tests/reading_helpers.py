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
import re


def normalized_file_text(path):
    """File text with leading '#' comment markers stripped per
    line and all whitespace runs collapsed to single spaces."""
    with open(path) as f:
        lines = [re.sub(r'^\s*#\s?', '', line) for line in f]
    return re.sub(r'\s+', ' ', ' '.join(lines))
