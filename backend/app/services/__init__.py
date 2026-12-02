"""Service / repository layer for the Legal Document Review backend.

Houses cross-component application services such as the append-only Audit_Log
repository (Kebutuhan 22). Services operate on the ORM models in ``app.models``
and are consumed by the API/orchestration layers added in later tasks.
"""
