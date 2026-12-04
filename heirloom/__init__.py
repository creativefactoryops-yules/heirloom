"""Heirloom — advisory repo-estate reconciler for GitHub accounts.

Heirloom clusters an account's repositories into lineages (families of the same
project), elects a "live head" per family, and emits KEEP / MERGE-INTO-HEAD /
ARCHIVE / DELETE verdicts. It is ADVISORY ONLY: it never archives, merges,
deletes or otherwise modifies anything on GitHub — output is a markdown report
and a machine-readable JSON model.

Stdlib only, no third-party dependencies. Targets Python 3.12 (runs on 3.10+).
"""

__version__ = "1.0.0"
