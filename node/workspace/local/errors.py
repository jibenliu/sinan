"""Exception hierarchy for the local workspace manager."""

from __future__ import annotations


class WorkspaceError(Exception):
    pass


class WorkspaceNotFound(WorkspaceError):
    pass


class WorkspaceModifiedAfterSeal(WorkspaceError):
    pass


class WorkspaceQuarantined(WorkspaceError):
    pass


class WorkspaceBundleError(WorkspaceError):
    """Invalid, unsafe or oversized workspace takeover bundle."""
