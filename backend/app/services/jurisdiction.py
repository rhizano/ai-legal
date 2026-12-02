"""Territorial applicability of regional regulations (Perda and other regional rules).

A regional regulation (Peraturan Daerah, Peraturan Gubernur/Bupati/Walikota,
Qanun) binds only inside the region that issued it. When reviewing a contract,
only regional regulations of the parties' domicile regions are relevant; a
Perda of another region must never be used as evidence or cited.

This module provides:

- :func:`parse_issuing_region` — the issuing region of a regulation from its
  Aturan.org ``regulation_name`` (e.g. "Peraturan Daerah (Perda) Kabupaten Luwu
  Utara Nomor 8 Tahun 2023 ..." -> ``Kabupaten Luwu Utara``).
- :class:`ContractJurisdiction` — the domicile regions of a contract's parties
  and the applicability rule.
- :func:`extract_contract_jurisdiction` — reads the parties' addresses from the
  contract text with one ZDR-gated LLM call.

Applicability rule (:meth:`ContractJurisdiction.allows`):

- a national regulation (UU, PP, Permen, ...) always applies;
- a regional regulation applies only when its issuing region is one of the
  parties' domicile regions: a provincial regulation when a party is domiciled
  in that province, a regency/city regulation when a party is domiciled in that
  regency/city;
- a regional regulation whose issuing region is unknown, or any regional
  regulation when the parties' domicile could not be determined, does NOT
  apply: its territorial applicability cannot be established.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

PROVINSI = "provinsi"
KABUPATEN = "kabupaten"
KOTA = "kota"

_LEVEL_LABEL = {PROVINSI: "Provinsi", KABUPATEN: "Kabupaten", KOTA: "Kota"}

#: Region in an Aturan.org regulation name: "... (Perda) Provinsi Jawa Barat Nomor 1 ...".
_NAME_REGION_RE = re.compile(
    r"\b(Provinsi|Kabupaten|Kota)\s+(?:Administrasi\s+)?(.+?)\s+(?:Nomor|No\.?)\s",
    re.IGNORECASE,
)
#: Region label as stored: "Kabupaten Luwu Utara", "Provinsi DKI Jakarta", "Kab. Bekasi".
_LABEL_RE = re.compile(
    r"^\s*(Provinsi|Prov\.?|Kabupaten|Kab\.?|Kota)\s+(?:Administrasi\s+)?(.+?)\s*$",
    re.IGNORECASE,
)

_REGIONAL_MARKERS = (
    "peraturan daerah",
    "(perda)",
    "peraturan gubernur",
    "(pergub)",
    "peraturan bupati",
    "(perbup)",
    "peraturan walikota",
    "peraturan wali kota",
    "(perwali)",
    "qanun",
)

#: Province-name aliases (applied to province-level names only).
_PROVINCE_ALIASES = {
    "dki": "dki jakarta",
    "jakarta": "dki jakarta",
    "daerah khusus ibukota jakarta": "dki jakarta",
    "daerah khusus ibu kota jakarta": "dki jakarta",
    "daerah khusus jakarta": "dki jakarta",
    "dk jakarta": "dki jakarta",
    "diy": "di yogyakarta",
    "yogyakarta": "di yogyakarta",
    "daerah istimewa yogyakarta": "di yogyakarta",
    "nanggroe aceh darussalam": "aceh",
    "kep bangka belitung": "kepulauan bangka belitung",
    "bangka belitung": "kepulauan bangka belitung",
    "babel": "kepulauan bangka belitung",
    "kep riau": "kepulauan riau",
    "kepri": "kepulauan riau",
    "ntb": "nusa tenggara barat",
    "ntt": "nusa tenggara timur",
}


def _level_of(word: str) -> str:
    w = word.strip().lower().rstrip(".")
    if w.startswith("prov"):
        return PROVINSI
    if w.startswith("kab"):
        return KABUPATEN
    return KOTA


def normalize_region_name(name: str, level: str) -> str:
    """Comparable key for a region name (case/punctuation/alias-insensitive)."""
    text = re.sub(r"[^\w\s]", " ", name.lower())
    text = re.sub(r"\s+", " ", text).strip()
    for prefix in ("provinsi ", "kabupaten ", "kota administrasi ", "kota "):
        if text.startswith(prefix):
            text = text[len(prefix):]
    if level == PROVINSI:
        text = _PROVINCE_ALIASES.get(text, text)
    return text


@dataclass(frozen=True, slots=True)
class Region:
    """One Indonesian region at province or regency/city level."""

    level: str
    key: str
    label: str

    @classmethod
    def of(cls, level: str, name: str) -> Region:
        key = normalize_region_name(name, level)
        if level == PROVINSI and key == "dki jakarta":
            pretty = "DKI Jakarta"
        elif level == PROVINSI and key == "di yogyakarta":
            pretty = "DI Yogyakarta"
        else:
            pretty = " ".join(w.capitalize() for w in key.split())
        return cls(level=level, key=key, label=f"{_LEVEL_LABEL[level]} {pretty}")


def parse_issuing_region(regulation_name: str | None) -> Region | None:
    """Issuing region from an Aturan.org ``regulation_name``, or ``None`` (national)."""
    if not regulation_name:
        return None
    match = _NAME_REGION_RE.search(regulation_name)
    if match is None:
        return None
    return Region.of(_level_of(match.group(1)), match.group(2))


def region_from_label(label: str | None) -> Region | None:
    """Parse a stored region label ("Kabupaten Luwu Utara") back into a :class:`Region`."""
    if not label:
        return None
    match = _LABEL_RE.match(label)
    if match is None:
        return None
    return Region.of(_level_of(match.group(1)), match.group(2))


def is_regional_name(regulation_name: str | None) -> bool:
    """True when an Aturan.org regulation name denotes a regional regulation."""
    if not regulation_name:
        return False
    text = regulation_name.lower()
    return any(marker in text for marker in _REGIONAL_MARKERS)


# ---------------------------------------------------------------------------
# Contract jurisdiction
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ContractJurisdiction:
    """The parties' domicile regions and the territorial applicability rule.

    ``determined`` is False when the domicile could not be established (no
    address found, or the extraction call failed); then no regional regulation
    applies.
    """

    regions: tuple[Region, ...] = ()
    determined: bool = False

    @property
    def labels(self) -> list[str]:
        return [r.label for r in self.regions]

    def allows(self, *, regional: bool, region: Region | None) -> bool:
        """Whether a regulation (regional flag + issuing region) applies to the contract."""
        if not regional:
            return True
        if region is None or not self.determined:
            return False
        return any(r.level == region.level and r.key == region.key for r in self.regions)

    def allows_regulation_name(self, regulation_name: str | None) -> bool:
        """Applicability of an Aturan.org discovery/read result by its ``regulation_name``."""
        return self.allows(
            regional=is_regional_name(regulation_name),
            region=parse_issuing_region(regulation_name),
        )

    def allows_record(self, record: Any) -> bool:
        """Applicability of a stored Regulation_Document (``jenis_peraturan`` + ``wilayah``)."""
        regional = str(getattr(record, "jenis_peraturan", "") or "") == "Perda"
        return self.allows(
            regional=regional, region=region_from_label(getattr(record, "wilayah", None))
        )

    def allows_candidate(self, candidate: Any) -> bool:
        """Applicability of a discovery candidate (``metadata['regulation_name']``)."""
        metadata = getattr(candidate, "metadata", None) or {}
        name = metadata.get("regulation_name") if isinstance(metadata, Mapping) else None
        if not isinstance(name, str):
            name = getattr(candidate, "title", None)
        return self.allows_regulation_name(name if isinstance(name, str) else None)

    def regional_query_hint(self) -> str | None:
        """Search prefix for the regional discovery, e.g. "Peraturan Daerah Provinsi DKI Jakarta".

        ``None`` when the domicile is unknown (no regional regulation applies, so
        there is nothing to search for). At most three regions are named.
        """
        if not self.determined or not self.regions:
            return None
        return "Peraturan Daerah " + " ".join(self.labels[:3])

    def describe(self) -> str:
        """One-line Bahasa Indonesia statement for the judge prompt."""
        if not self.determined or not self.regions:
            return (
                "Domisili para pihak tidak dapat ditentukan dari kontrak; peraturan "
                "daerah tidak digunakan."
            )
        return "Domisili para pihak: " + "; ".join(self.labels) + "."


UNDETERMINED = ContractJurisdiction()


# ---------------------------------------------------------------------------
# Extraction from the contract text
# ---------------------------------------------------------------------------

#: How much of the contract (in clause order) is sent for domicile extraction.
#: The parties' identity block sits at the start of an Indonesian contract.
MAX_EXTRACTION_CHARS = 6000

_EXTRACTION_INSTRUCTIONS = (
    "Anda membaca identitas para pihak sebuah kontrak Indonesia. Tentukan "
    "wilayah domisili (alamat) SETIAP pihak, hanya berdasarkan alamat atau "
    "domisili yang TERTULIS di teks. Jangan menebak jika tidak tertulis.\n"
    "Untuk setiap pihak berikan provinsi (nama resmi, tanpa kata 'Provinsi', "
    "misalnya 'DKI Jakarta', 'Jawa Barat') dan kabupaten_kota ('Kabupaten X' "
    "atau 'Kota X', atau null jika tidak dapat ditentukan). Untuk alamat di "
    "Jakarta gunakan provinsi 'DKI Jakarta' dan kabupaten_kota null, karena kota "
    "administrasi di DKI Jakarta tidak menerbitkan peraturan daerah sendiri.\n"
    'Jawab HANYA dengan JSON objek {"pihak": [{"nama": string, '
    '"provinsi": string atau null, "kabupaten_kota": string atau null}]}. '
    'Jika tidak ada alamat sama sekali, jawab {"pihak": []}.'
)


def _regions_from_payload(obj: Any) -> tuple[Region, ...]:
    entries = obj.get("pihak") if isinstance(obj, Mapping) else None
    if not isinstance(entries, list):
        return ()
    found: dict[tuple[str, str], Region] = {}
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        prov = entry.get("provinsi")
        if isinstance(prov, str) and prov.strip():
            region = Region.of(PROVINSI, prov)
            found.setdefault((region.level, region.key), region)
        kabkota = entry.get("kabupaten_kota")
        if isinstance(kabkota, str) and kabkota.strip():
            region = region_from_label(kabkota)
            # A bare name without "Kabupaten"/"Kota" is ambiguous (Kabupaten
            # Bekasi vs Kota Bekasi), so it is ignored rather than guessed.
            if region is not None and region.level != PROVINSI:
                found.setdefault((region.level, region.key), region)
    return tuple(found.values())


def _default_complete(settings: Any) -> Callable[..., str]:
    from app.services.vertex_connector import VertexAIClient

    return VertexAIClient(settings).complete


def extract_contract_jurisdiction(
    contract_texts: Iterable[str],
    *,
    settings: Any = None,
    complete: Callable[..., str] | None = None,
) -> ContractJurisdiction:
    """Read the parties' domicile regions from the contract; never raises.

    ``contract_texts`` are the Clause texts in order; the first
    :data:`MAX_EXTRACTION_CHARS` characters are sent once to the configured LLM
    (ZDR-gated). Any failure yields :data:`UNDETERMINED`.
    """
    text = "\n".join(t.strip() for t in contract_texts if t and t.strip())
    text = text[:MAX_EXTRACTION_CHARS]
    if not text:
        return UNDETERMINED
    try:
        if complete is None:
            from app.config import get_settings

            complete = _default_complete(settings or get_settings())
        raw = complete(
            _EXTRACTION_INSTRUCTIONS,
            f"TEKS KONTRAK:\n{text}",
            operation="jurisdiction",
            zdr_payload=text,
        )
        regions = _regions_from_payload(json.loads(raw))
    except Exception as exc:  # noqa: BLE001 - extraction never breaks analysis
        logger.warning("Ekstraksi domisili para pihak gagal: %s", type(exc).__name__)
        return UNDETERMINED
    if not regions:
        return UNDETERMINED
    return ContractJurisdiction(regions=regions, determined=True)


__all__ = [
    "KABUPATEN",
    "KOTA",
    "PROVINSI",
    "UNDETERMINED",
    "ContractJurisdiction",
    "Region",
    "extract_contract_jurisdiction",
    "is_regional_name",
    "normalize_region_name",
    "parse_issuing_region",
    "region_from_label",
]
