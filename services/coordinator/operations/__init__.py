"""Coordinator writes. TaskService resolves the caller and opens each transaction.

The prepare_* functions validate input before taking the write lock and
compute request digests that do not depend on persisted state.
Handlers and nested helpers use only the supplied connection.
A failed operation must propagate to the transaction owner for rollback."""
