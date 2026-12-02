"""Object storage abstraction for original uploaded files.

The design (design.md — Tech Stack / Object storage) stores the *original* file
bytes of Regulation_Document, Legal_Article (and later Contract_Document,
Audit_Report) in an S3-compatible object store, while the relational metadata
and the ``file_ref`` pointer live in PostgreSQL.

This module defines a minimal, storage-backend-agnostic interface so the rest
of the system only ever deals with an opaque ``file_ref`` string and never with
a concrete backend:

- :class:`ObjectStorage` — the abstract interface (``put`` / ``get`` / ``exists``).
- :class:`InMemoryObjectStorage` — a dependency-free implementation used for the
  MVP and tests. It keeps bytes in a process-local dict so ingestion is fully
  exercisable without provisioning S3.

A real S3-compatible backend can be added later as another
:class:`ObjectStorage` implementation and swapped in via
:func:`set_object_storage` / the :func:`get_object_storage` FastAPI dependency,
without touching the Ingestion_Engine or any router. No real S3 integration is
performed here (Task 5.1 scope).

``file_ref`` format
-------------------
Implementations return an opaque reference string. The in-memory backend uses
``memory://<category>/<uuid>-<safe-filename>`` so the reference is human-readable
in logs and unique per stored object, but callers MUST treat it as opaque.
"""

from __future__ import annotations

import re
import uuid
from abc import ABC, abstractmethod

# Characters allowed verbatim in the filename portion of a generated file_ref.
# Everything else is collapsed to ``_`` so the reference stays log-safe and does
# not depend on the original filename's character set.
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _sanitize_filename(filename: str) -> str:
    """Return a log-safe, bounded filename fragment for a file_ref.

    Collapses disallowed characters to ``_`` and bounds the length so a
    pathological upload name cannot produce an unwieldy reference. Falls back to
    ``"file"`` when nothing usable remains.
    """
    cleaned = _SAFE_FILENAME_RE.sub("_", filename.strip()).strip("._-")
    cleaned = cleaned[:128]
    return cleaned or "file"


class ObjectStorage(ABC):
    """Stores and retrieves original file bytes behind an opaque ``file_ref``.

    Implementations persist the bytes of an uploaded document and return a
    reference string that is later stored on the record's ``file_ref`` column.
    The interface is deliberately tiny so an S3-compatible backend can be
    dropped in without changing callers.
    """

    @abstractmethod
    def put(self, *, data: bytes, filename: str, category: str) -> str:
        """Persist ``data`` and return an opaque ``file_ref``.

        ``filename`` is the original upload name (used only to make the
        reference readable); ``category`` is a coarse bucket/prefix such as
        ``"regulations"`` or ``"articles"``.
        """
        raise NotImplementedError

    @abstractmethod
    def get(self, file_ref: str) -> bytes:
        """Return the bytes previously stored under ``file_ref``.

        Raises :class:`KeyError` if the reference is unknown.
        """
        raise NotImplementedError

    @abstractmethod
    def exists(self, file_ref: str) -> bool:
        """Return whether ``file_ref`` refers to a stored object."""
        raise NotImplementedError

    def delete(self, file_ref: str) -> bool:
        """Remove the object stored under ``file_ref`` (best-effort).

        Returns ``True`` when an object was removed, ``False`` when the
        reference was unknown or could not be removed. Deliberately **not**
        abstract and never raising, so deleting a Contract_Document's original
        file is best-effort cleanup that never blocks the DB deletion. Backends
        override it to actually free storage; the default is a safe no-op for
        any implementation that does not.
        """
        return False


class InMemoryObjectStorage(ObjectStorage):
    """A process-local, dependency-free :class:`ObjectStorage` for MVP/tests.

    Keeps stored bytes in an in-memory dict keyed by the generated ``file_ref``.
    Suitable for the MVP and for tests; it is NOT durable and NOT shared across
    processes. Swap in an S3-compatible backend for production.
    """

    def __init__(self) -> None:
        self._objects: dict[str, bytes] = {}

    def put(self, *, data: bytes, filename: str, category: str) -> str:
        safe_name = _sanitize_filename(filename)
        safe_category = _sanitize_filename(category)
        file_ref = f"memory://{safe_category}/{uuid.uuid4()}-{safe_name}"
        self._objects[file_ref] = bytes(data)
        return file_ref

    def get(self, file_ref: str) -> bytes:
        return self._objects[file_ref]

    def exists(self, file_ref: str) -> bool:
        return file_ref in self._objects

    def delete(self, file_ref: str) -> bool:
        return self._objects.pop(file_ref, None) is not None


class FileSystemObjectStorage(ObjectStorage):
    """A durable, dependency-free :class:`ObjectStorage` backed by local files.

    Unlike :class:`InMemoryObjectStorage`, stored bytes survive a process
    restart because they are written under a base directory on disk. Each object
    is saved to ``<base_dir>/<category>/<uuid>-<safe-filename>`` and the returned
    ``file_ref`` is ``file://<relative-path>`` so it stays readable and portable
    (the base directory is resolved at read time). Suitable for local / single
    node development; swap in an S3-compatible backend for production.
    """

    _SCHEME = "file://"

    def __init__(self, base_dir: str) -> None:
        import pathlib

        self._base = pathlib.Path(base_dir).resolve()
        self._base.mkdir(parents=True, exist_ok=True)

    def put(self, *, data: bytes, filename: str, category: str) -> str:
        safe_name = _sanitize_filename(filename)
        safe_category = _sanitize_filename(category)
        rel = f"{safe_category}/{uuid.uuid4()}-{safe_name}"
        target = self._base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(bytes(data))
        return f"{self._SCHEME}{rel}"

    def _resolve(self, file_ref: str) -> "object":
        rel = file_ref[len(self._SCHEME):] if file_ref.startswith(self._SCHEME) else file_ref
        return self._base / rel

    def get(self, file_ref: str) -> bytes:
        path = self._resolve(file_ref)
        try:
            return path.read_bytes()
        except (FileNotFoundError, OSError) as exc:
            # A missing or malformed/unreadable reference is a cache miss, not a
            # crash: surface it as KeyError like the in-memory backend so callers
            # branch uniformly on "bytes not available".
            raise KeyError(file_ref) from exc

    def exists(self, file_ref: str) -> bool:
        try:
            return self._resolve(file_ref).exists()
        except OSError:
            return False

    def delete(self, file_ref: str) -> bool:
        try:
            path = self._resolve(file_ref)
            path.unlink()
            return True
        except (FileNotFoundError, OSError):
            # Already gone or unremovable — treat as nothing-to-clean, never raise.
            return False


# Process-wide backend. Defaults to the in-memory implementation so the
# dependency is importable and usable without configuration; production wiring
# installs an S3-compatible backend via ``set_object_storage``.
_object_storage: ObjectStorage = InMemoryObjectStorage()


def set_object_storage(backend: ObjectStorage) -> None:
    """Install the process-wide :class:`ObjectStorage` (e.g. swap in S3)."""
    global _object_storage
    _object_storage = backend


def get_object_storage() -> ObjectStorage:
    """Return the active :class:`ObjectStorage` (FastAPI-overridable dependency)."""
    return _object_storage
