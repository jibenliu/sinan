"""Sinan delivery MVP: a thin, local, read-only delivery workflow around Sinan.

The package is intentionally standard-library only and keeps all of its state
under ``<project>/.sinan-delivery/``.  Sinan remains the system of record for
task execution, evidence, approval and acceptance.
"""

__version__ = "0.1.0"

__all__ = ["__version__"]
