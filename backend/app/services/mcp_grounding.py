"""Ground a Clause on Aturan.org MCP results: discover → READ → store → index.

The Analysis_Engine retrieves evidence only from the Hybrid_Search_Index, so
discovery hits from Aturan.org are useless until the Pasal they point to has
been *read* (``baca_isi_pasal_batch`` — read-before-cite, Kebutuhan 3.4) and
stored + indexed in the Knowledge_Base (Kebutuhan 3.7, 3.13). This module does
exactly that for the top discovery candidates of one Clause, so the retrieval
step that follows finds the norm text and the Citation guardrail can resolve
the provision against a real Regulation_Document row.

Storage granularity: one ``RegulationDocument`` row **per (regulation, Pasal)**
— ``canonical_id`` + ``pasal`` — because the Citation resolver matches
jenis + nomor + tahun + Pasal on the row. A Pasal already stored is reused
(not re-read, not re-indexed), which also keeps repeated analyses fast.

Identity metadata (Jenis / Nomor / Tahun / Judul) is parsed only from the read
payload (``regulation_name`` / ``regulation_hierarchy``); nothing is guessed
(Kebutuhan 3.5). A Pasal whose Jenis cannot be mapped onto the Knowledge_Base
vocabulary (:class:`JenisPeraturan`) is skipped, because it could never be
cited. Every failure is contained: a bad Pasal is discarded inside its own
savepoint and the Clause evaluation continues (Kebutuhan 3.10, 3.14).
"""

from __future__ import annotations

import datetime
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.enums import (
    IndexSourceType,
    JenisPeraturan,
    RecordSource,
    RegulationStatus,
)
from app.models.regulation_document import RegulationDocument
from app.services.audit_log import Actor, AuditLogEntry, append
from app.services.indexer import index_document
from app.config import get_settings
from app.services import mcp_read_cache as read_cache
from app.services.jurisdiction import parse_issuing_region
from app.services.legal_knowledge_api_client import (
    CandidateDoc,
    FetchResult,
    MCPClient,
    PasalRef,
    PasalReadResult,
)
from app.services.legal_knowledge_sync import EVENT_RESULT_STORED

logger = logging.getLogger(__name__)

#: How many discovery candidates are read + indexed per Clause. Each read Pasal
#: costs one embedding call per Ayat, so this bounds per-Clause latency.
MAX_READS_PER_CLAUSE = 5

_ACTOR = Actor(component="Legal_Knowledge_API")

_NAME_RE = re.compile(
    r"Nomor\s+(?P<nomor>[0-9A-Za-z./-]+)\s+Tahun\s+(?P<tahun>[0-9]{4})"
    r"(?:\s+tentang\s+(?P<judul>.+))?",
    re.IGNORECASE | re.DOTALL,
)
_ABBR_RE = re.compile(r"\(([^)]+)\)")

_MONTHS_ID = {
    "januari": 1, "februari": 2, "maret": 3, "april": 4, "mei": 5, "juni": 6,
    "juli": 7, "agustus": 8, "september": 9, "oktober": 10, "november": 11,
    "desember": 12,
}


@dataclass(frozen=True, slots=True)
class GroundingSummary:
    """Counts for one Clause's grounding pass (for logs / diagnostics)."""

    requested: int = 0
    reused: int = 0
    stored: int = 0
    skipped: int = 0
    failed: int = 0
    read_cache_hits: int = 0
    #: Candidates skipped before reading because they are outside the contract
    #: parties' jurisdiction (regional regulation of another region).
    out_of_jurisdiction: int = 0
    #: Candidates skipped before reading because their regulation type cannot
    #: be stored (e.g. Peraturan Gubernur/Bupati/Walikota).
    unsupported: int = 0
    #: Stored Pasal re-read because their last verification was too old.
    refreshed: int = 0


# ---------------------------------------------------------------------------
# Payload → metadata parsing (no fabrication: only what the payload says)
# ---------------------------------------------------------------------------


_KUHPERDATA_RE = re.compile(
    r"kitab\s+undang[\s-]+undang\s+hukum\s+perdata|\bkuh\s*perdata\b|\bkuhper\b"
    r"|burgerlijk\s+wetboek",
    re.IGNORECASE,
)

#: Official identity of the KUHPerdata (Staatsblad 1847 Nomor 23), used when the
#: Aturan.org name carries no "Nomor .. Tahun .." part.
KUHPERDATA_NOMOR = "23"
KUHPERDATA_TAHUN = 1847
KUHPERDATA_JUDUL = "Kitab Undang-Undang Hukum Perdata (Burgerlijk Wetboek)"


def _is_kuhperdata(text: str | None) -> bool:
    return bool(text) and _KUHPERDATA_RE.search(text) is not None


def _resolve_jenis(hierarchy: str | None, name: str | None) -> str | None:
    """Map aturan.org's hierarchy label onto the Knowledge_Base Jenis vocabulary."""
    # KUHPerdata is identified by its title, whatever hierarchy label Aturan.org
    # gives it (it may be filed under "Undang-Undang" or a colonial category),
    # so it is checked on both sources before the generic rules.
    if any(_is_kuhperdata(source) for source in (hierarchy, name)):
        return JenisPeraturan.KUHPERDATA.value
    for source in (hierarchy, name):
        if not source:
            continue
        text = source.strip().lower()
        abbr_match = _ABBR_RE.search(source)
        abbr = abbr_match.group(1).strip().lower() if abbr_match else ""
        # Order matters: Perppu ("Peraturan Pemerintah Pengganti Undang-Undang")
        # must be matched before PP / UU so it is never coerced into either.
        if "pengganti" in text or abbr in ("perpu", "perppu"):
            return JenisPeraturan.PERPPU.value
        if abbr == "perpres" or text.startswith("peraturan presiden"):
            return JenisPeraturan.PERPRES.value
        if abbr == "keppres" or text.startswith("keputusan presiden"):
            return JenisPeraturan.KEPPRES.value
        if abbr == "pojk" or text.startswith("peraturan otoritas jasa keuangan"):
            return JenisPeraturan.POJK.value
        if abbr == "pbi" or text.startswith("peraturan bank indonesia"):
            return JenisPeraturan.PBI.value
        if abbr == "uu" or text.startswith("undang-undang"):
            return JenisPeraturan.UU.value
        if abbr == "pp" or text.startswith("peraturan pemerintah"):
            return JenisPeraturan.PP.value
        if abbr.startswith("permen") or text.startswith("peraturan menteri"):
            return JenisPeraturan.PERMEN.value
        if abbr.startswith("perda") or text.startswith("peraturan daerah"):
            return JenisPeraturan.PERDA.value
    return None


def _resolve_status(raw: Any) -> RegulationStatus | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip().lower()
    if "cabut" in text or "tidak berlaku" in text:
        return RegulationStatus.DICABUT
    if "ubah" in text:
        return RegulationStatus.DIUBAH
    if "berlaku" in text or text == "aktif":
        return RegulationStatus.AKTIF
    return None


_STATUS_RANK = {RegulationStatus.AKTIF: 0, RegulationStatus.DIUBAH: 1, RegulationStatus.DICABUT: 2}


def resolve_currency(data: Mapping[str, Any]) -> tuple[RegulationStatus | None, str | None]:
    """Status + note of one read Pasal, from regulation AND Pasal-level data.

    Aturan.org reports the regulation's ``validity_status`` (e.g. "Berlaku" /
    "Tidak Berlaku") and, per Pasal, ``status_pasal`` (``{"status": "diubah" |
    "dicabut", "oleh": ..., "lokasi": ...}``). A Pasal amended or repealed by a
    later law must not be stored as Aktif even when its regulation is still in
    force; the most severe of the two wins (Dicabut > Diubah > Aktif).
    """
    status = _resolve_status(data.get("validity_status"))
    note = None
    if status is RegulationStatus.DICABUT:
        note = "Peraturan dinyatakan tidak berlaku (Aturan.org)"
    sp = data.get("status_pasal")
    if isinstance(sp, Mapping):
        raw = str(sp.get("status") or "").lower()
        pasal_status = (
            RegulationStatus.DICABUT if "cabut" in raw
            else RegulationStatus.DIUBAH if "ubah" in raw
            else None
        )
        if pasal_status is not None and (
            status is None or _STATUS_RANK[pasal_status] > _STATUS_RANK[status]
        ):
            status = pasal_status
            verb = "Dicabut" if pasal_status is RegulationStatus.DICABUT else "Diubah"
            oleh = str(sp.get("oleh") or "").strip()
            lokasi = str(sp.get("lokasi") or "").strip()
            note = f"{verb} oleh {oleh or 'peraturan lain'}" + (f" ({lokasi})" if lokasi else "")
    return status, (note[:512] if note else None)


def _resolve_date(raw: Any) -> datetime.date | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    try:
        return datetime.date.fromisoformat(text[:10])
    except ValueError:
        pass
    parts = text.split()
    if len(parts) == 3 and parts[0].isdigit() and parts[2].isdigit():
        month = _MONTHS_ID.get(parts[1].lower())
        if month:
            try:
                return datetime.date(int(parts[2]), month, int(parts[0]))
            except ValueError:
                return None
    return None


def _storable_candidate(cand: CandidateDoc) -> bool:
    """Whether a discovery candidate's regulation type can be stored and cited.

    Uses the identity the discovery already returned; a candidate without any
    identity metadata is kept (the type is decided after reading, as before).
    """
    meta = cand.metadata or {}
    name = meta.get("regulation_name") if isinstance(meta.get("regulation_name"), str) else None
    hierarchy = (
        meta.get("regulation_hierarchy")
        if isinstance(meta.get("regulation_hierarchy"), str)
        else None
    )
    if name is None and hierarchy is None:
        return True
    return _resolve_jenis(hierarchy, name) is not None


def _norm_text(data: Mapping[str, Any]) -> str | None:
    for key in ("isi_pasal", "text", "isi", "bunyi", "content"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return None


def _pasal_label(pasal: str) -> str:
    """Canonical ``"Pasal <N>"`` label, matching the chunker's identifiers."""
    return f"Pasal {pasal.strip().upper()}"


# ---------------------------------------------------------------------------
# Store one read Pasal
# ---------------------------------------------------------------------------


def _store_read_pasal(session: Session, read: PasalReadResult) -> bool:
    """Persist + index one read Pasal. Returns True when stored, False when skipped.

    Raises on storage/index failure; the caller wraps this in a savepoint.
    """
    data = dict(read.data or {})
    text = _norm_text(data)
    if text is None:
        return False

    name = data.get("regulation_name") if isinstance(data.get("regulation_name"), str) else None
    hierarchy = (
        data.get("regulation_hierarchy")
        if isinstance(data.get("regulation_hierarchy"), str)
        else None
    )
    jenis = _resolve_jenis(hierarchy, name)
    match = _NAME_RE.search(name or "")
    if jenis == JenisPeraturan.KUHPERDATA.value:
        # The KUHPerdata has one fixed official identity (Staatsblad 1847
        # Nomor 23); Aturan.org may list it without a "Nomor .. Tahun .." part.
        nomor = match.group("nomor").strip() if match else KUHPERDATA_NOMOR
        tahun = int(match.group("tahun")) if match else KUHPERDATA_TAHUN
        judul = KUHPERDATA_JUDUL
    elif jenis is None or match is None:
        # Cannot be cited (unknown Jenis / no Nomor+Tahun): skip, never guess.
        return False
    else:
        nomor = match.group("nomor").strip()
        tahun = int(match.group("tahun"))
        judul = (match.group("judul") or "").strip() or (name or "").strip()
    status, status_note = resolve_currency(data)
    tanggal = _resolve_date(data.get("effective_date"))
    bab = data.get("bab") if isinstance(data.get("bab"), str) else None

    missing = []
    if status is None:
        missing.append("status")
    if tanggal is None:
        missing.append("tanggal_berlaku")

    region = parse_issuing_region(name) if jenis == JenisPeraturan.PERDA.value else None

    record = RegulationDocument(
        jenis_peraturan=jenis,
        nomor=nomor,
        tahun=tahun,
        judul=judul,
        wilayah=region.label if region is not None else None,
        status=(status or RegulationStatus.AKTIF).value,
        tanggal_berlaku=tanggal or datetime.date(1900, 1, 1),
        bab=bab,
        pasal=_pasal_label(read.pasal),
        canonical_id=read.regulation_id,
        source=RecordSource.LEGAL_KNOWLEDGE_API.value,
        file_ref=str(data.get("pasal_url") or ""),
        metadata_incomplete=bool(missing),
        missing_fields=missing,
        status_note=status_note,
        synced_at=datetime.datetime.now(datetime.UTC),
    )
    session.add(record)
    session.flush()

    result = index_document(
        session,
        text=text,
        source_id=record.id,
        source_type=IndexSourceType.REGULATION_DOCUMENT,
    )
    if result.chunks_added == 0:
        # Nothing searchable was produced: discard the record (Kebutuhan 3.14).
        raise RuntimeError(
            f"indexing produced no chunks for {read.regulation_id}/{read.pasal}"
        )

    append(
        session,
        AuditLogEntry(
            event_type=EVENT_RESULT_STORED,
            actor=_ACTOR,
            resource_ref=f"regulation_document:{record.id}",
            new_value={
                "source": RecordSource.LEGAL_KNOWLEDGE_API.value,
                "kind": "regulation_pasal",
                "canonical_id": read.regulation_id,
                "pasal": record.pasal,
                "chunks": result.chunks_added,
                "metadata_incomplete": bool(missing),
                "missing_fields": missing,
            },
        ),
    )
    return True


def refresh_stored_pasal(session: Session, read: PasalReadResult) -> int:
    """Update the stored rows of a re-read Pasal (status, note, synced_at).

    Returns how many rows changed status. The norm text is not re-indexed:
    Aturan.org keeps a Pasal's original wording and reports amendments and
    repeals through its status fields.
    """
    data = dict(read.data or {})
    status, note = resolve_currency(data)
    rows = session.execute(
        select(RegulationDocument).where(
            RegulationDocument.canonical_id == read.regulation_id,
            RegulationDocument.pasal == _pasal_label(read.pasal),
        )
    ).scalars().all()
    now = datetime.datetime.now(datetime.UTC)
    changed = 0
    for row in rows:
        if status is not None and row.status != status.value:
            append(
                session,
                AuditLogEntry(
                    event_type=EVENT_STATUS_REFRESHED,
                    actor=_ACTOR,
                    resource_ref=f"regulation_document:{row.id}",
                    previous_value={"status": row.status, "status_note": row.status_note},
                    new_value={"status": status.value, "status_note": note},
                ),
            )
            row.status = status.value
            changed += 1
        if status is not None:
            row.status_note = note
        row.synced_at = now
    session.flush()
    return changed


#: Audit event recorded when a stored Pasal's status changes on re-read.
EVENT_STATUS_REFRESHED = "regulation.status_refreshed"


def _is_stale(synced_at: datetime.datetime | None, max_age: datetime.timedelta) -> bool:
    if max_age.total_seconds() <= 0:
        return False
    if synced_at is None:
        return True
    return datetime.datetime.now(datetime.UTC) - synced_at > max_age


@dataclass(frozen=True, slots=True)
class RefreshSummary:
    """Outcome of :func:`refresh_regulations`."""

    checked: int = 0
    status_changed: int = 0
    failed: int = 0


def refresh_regulations(
    session: Session,
    client: MCPClient,
    *,
    max_age: datetime.timedelta,
    batch_size: int = 20,
) -> RefreshSummary:
    """Re-read every stale Aturan.org Pasal in the Knowledge_Base and update its status.

    Used to catch amendments/repeals published after a Pasal was stored (e.g.
    run once after a new law), and by grounding for Pasal discovered again.
    Batches of up to ``batch_size`` Pasal per ``baca_isi_pasal_batch`` call.
    """
    rows = session.execute(
        select(RegulationDocument.canonical_id, RegulationDocument.pasal, RegulationDocument.synced_at)
        .where(
            RegulationDocument.source == RecordSource.LEGAL_KNOWLEDGE_API.value,
            RegulationDocument.canonical_id.is_not(None),
            RegulationDocument.pasal.is_not(None),
        )
    ).all()
    stale: dict[tuple[str, str], None] = {}
    for canonical_id, pasal, synced_at in rows:
        if _is_stale(synced_at, max_age):
            number = pasal[len("Pasal "):] if pasal.startswith("Pasal ") else pasal
            stale[(canonical_id, number)] = None
    refs: list[PasalRef] = []
    for canonical_id, number in stale:
        try:
            refs.append(PasalRef.of(canonical_id, number))
        except Exception:  # noqa: BLE001 - malformed stored id → skip
            continue
    checked = changed = failed = 0
    for offset in range(0, len(refs), batch_size):
        for read in client.read_pasal_batch(refs[offset : offset + batch_size]):
            if not read.ok:
                failed += 1
                continue
            checked += 1
            read_cache.write(
                session,
                read_result=read,
                ttl=datetime.timedelta(hours=get_settings().llm.mcp_read_cache_ttl_hours),
            )
            changed += refresh_stored_pasal(session, read)
    return RefreshSummary(checked=checked, status_changed=changed, failed=failed)


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def ground_discovery_result(
    session: Session,
    client: MCPClient,
    fetch_result: FetchResult,
    *,
    max_reads: int = MAX_READS_PER_CLAUSE,
    candidate_filter: Callable[[CandidateDoc], bool] | None = None,
) -> GroundingSummary:
    """Read, store, and index the top discovery candidates of one Clause.

    Only candidates carrying a tool-provided ``regulation_id`` + ``pasal`` are
    read (Kebutuhan 3.5). Pasal already in the Knowledge_Base are reused. All
    writes are flushed into ``session``; the caller owns the commit.

    ``candidate_filter`` drops candidates before they are read (e.g. a Perda of
    a region outside the contract parties' domicile), so no MCP credit is spent
    on them and the read slots go to applicable regulations.
    """
    if fetch_result is None or fetch_result.fallback:
        return GroundingSummary()

    refs: list[PasalRef] = []
    seen: set[tuple[str, str]] = set()
    out_of_scope = 0
    unsupported = 0
    for cand in fetch_result.candidates:
        if not cand.canonical_id or not cand.pasal:
            continue
        if not _storable_candidate(cand):
            # e.g. Peraturan Gubernur/Bupati/Walikota: would be read and then
            # discarded at storage (no Knowledge_Base Jenis) -> don't pay for it.
            unsupported += 1
            continue
        if candidate_filter is not None and not candidate_filter(cand):
            out_of_scope += 1
            continue
        key = (cand.canonical_id, cand.pasal)
        if key in seen:
            continue
        seen.add(key)
        try:
            refs.append(PasalRef.of(cand.canonical_id, cand.pasal))
        except Exception:  # noqa: BLE001 - malformed id → skip, never fix up
            continue
        if len(refs) >= max_reads:
            break

    if not refs:
        return GroundingSummary(out_of_jurisdiction=out_of_scope, unsupported=unsupported)

    # READ-cache TTL (hours → timedelta), read once. A non-positive value
    # disables the cache so every not-yet-stored Pasal is read live.
    ttl = datetime.timedelta(
        hours=get_settings().llm.mcp_read_cache_ttl_hours
    )

    refresh_age = datetime.timedelta(
        hours=float(getattr(get_settings().llm, "mcp_kb_refresh_hours", 0) or 0)
    )
    to_read: list[PasalRef] = []
    to_refresh: list[PasalRef] = []
    cached_reads: list[PasalReadResult] = []
    reused = 0
    read_cache_hits = 0
    for ref in refs:
        exists = session.execute(
            select(RegulationDocument.id, RegulationDocument.synced_at)
            .where(
                RegulationDocument.canonical_id == ref.regulation_id,
                RegulationDocument.pasal == _pasal_label(ref.pasal),
            )
            .limit(1)
        ).first()
        if exists is not None:
            # Already stored as a RegulationDocument: reuse without reading,
            # unless it was last verified too long ago — then re-read live so a
            # later amendment / repeal updates its status.
            reused += 1
            if _is_stale(getattr(exists, "synced_at", None), refresh_age):
                to_refresh.append(ref)
            continue
        # Not stored yet → consult the persistent READ cache before paying for a
        # live read. A fresh hit means this Pasal was already read (credit spent)
        # within the TTL window, so reconstruct the read instead of re-billing.
        cached = read_cache.lookup(session, ref.regulation_id, ref.pasal, ttl=ttl)
        if cached is not None:
            cached_reads.append(cached)
            read_cache_hits += 1
        else:
            to_read.append(ref)

    stored = skipped = failed = refreshed = 0
    reads: list[PasalReadResult] = []
    refresh_reads: list[PasalReadResult] = []
    if to_read or to_refresh:
        batch = list(client.read_pasal_batch([*to_read, *to_refresh]))
        refresh_keys = {(r.regulation_id, r.pasal) for r in to_refresh}
        for read in batch:
            (refresh_reads if (read.regulation_id, read.pasal) in refresh_keys else reads).append(read)
        for read in refresh_reads:
            if read.ok:
                read_cache.write(session, read_result=read, ttl=ttl)
                refresh_stored_pasal(session, read)
                refreshed += 1
        # Cache every successful live read BEFORE storing so a Pasal that reads
        # OK but later fails to store is still never re-read within the TTL.
        for read in reads:
            if read.ok:
                read_cache.write(session, read_result=read, ttl=ttl)

    # Process BOTH cache-hit reconstructions and fresh reads through the existing
    # per-Pasal savepoint store path. Cache-hit reads are NOT re-written (already
    # cached). A cache-hit Pasal still gets stored/indexed if it wasn't before —
    # harmless, and the credit was not spent.
    for read in (*cached_reads, *reads):
        if not read.ok:
            failed += 1
            continue
        savepoint = session.begin_nested()
        try:
            if _store_read_pasal(session, read):
                savepoint.commit()
                stored += 1
            else:
                savepoint.rollback()
                skipped += 1
        except Exception as exc:  # noqa: BLE001 - contain per-Pasal failure (3.14)
            savepoint.rollback()
            failed += 1
            logger.warning(
                "MCP grounding: gagal menyimpan %s/%s: %s",
                read.regulation_id,
                read.pasal,
                type(exc).__name__,
            )

    session.flush()
    return GroundingSummary(
        requested=len(refs),
        reused=reused,
        stored=stored,
        skipped=skipped,
        failed=failed,
        read_cache_hits=read_cache_hits,
        out_of_jurisdiction=out_of_scope,
        unsupported=unsupported,
        refreshed=refreshed,
    )


__all__ = ["GroundingSummary", "MAX_READS_PER_CLAUSE", "ground_discovery_result"]
