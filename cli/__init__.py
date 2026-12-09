"""Overlook command line interface package.

Entry point: ``overlook`` (see ``cli.main:main``) or ``python -m cli``.
Stdlib-only; reads the service API when it is up and the on-disk
catalog/data layer when it is stopped. See ``cli/README.md``.
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
