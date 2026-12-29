"""Generic local Host: project registry, directory chooser and worker supervisor.

The Host is the local execution authority. It owns canonical project source
paths, validates explicit project profiles and supervises one isolated worker
per project. The coordinator only receives a leaf display label, an opaque
source fingerprint and bounded metadata -- never a host filesystem path.
"""

from .errors import HostError

__all__ = ["HostError"]
