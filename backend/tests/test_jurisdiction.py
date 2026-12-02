"""Tests for territorial applicability of regional regulations (Perda).

Offline: the domicile extraction uses a fake ``complete`` callable, grounding a
fake MCP client, and the evidence / resolver filters fake sessions.
"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest

from app.models.enums import IndexSourceType
from app.services.analysis_engine import _with_regulation_identity
from app.services.citation_guardrails import SqlAlchemyKnowledgeBaseResolver
from app.services.jurisdiction import (
    KABUPATEN,
    KOTA,
    PROVINSI,
    UNDETERMINED,
    ContractJurisdiction,
    Region,
    extract_contract_jurisdiction,
    is_regional_name,
    parse_issuing_region,
    region_from_label,
)
from app.services.legal_knowledge_api_client import CandidateDoc, FetchResult
from app.services.mcp_grounding import ground_discovery_result
from app.services.retrieval import Candidate

JAKARTA = ContractJurisdiction(regions=(Region.of(PROVINSI, "DKI Jakarta"),), determined=True)
BEKASI = ContractJurisdiction(
    regions=(Region.of(PROVINSI, "Jawa Barat"), Region.of(KOTA, "Bekasi")), determined=True
)


# ===========================================================================
# Parsing
# ===========================================================================


@pytest.mark.parametrize(
    ("name", "level", "label"),
    [
        (
            "Peraturan Daerah (Perda) Kabupaten Luwu Utara Nomor 8 Tahun 2023 tentang X",
            KABUPATEN,
            "Kabupaten Luwu Utara",
        ),
        ("Peraturan Daerah (Perda) Kota Padang Nomor 2 Tahun 2021 tentang Y", KOTA, "Kota Padang"),
        (
            "Peraturan Daerah (Perda) Provinsi DKI Jakarta Nomor 6 Tahun 2004 tentang Z",
            PROVINSI,
            "Provinsi DKI Jakarta",
        ),
        (
            "Peraturan Daerah Provinsi Daerah Khusus Ibukota Jakarta Nomor 1 Tahun 2012",
            PROVINSI,
            "Provinsi DKI Jakarta",
        ),
        (
            "Peraturan Bupati (Perbup) Kabupaten Luwu Timur Nomor 38 Tahun 2024 tentang W",
            KABUPATEN,
            "Kabupaten Luwu Timur",
        ),
    ],
)
def test_parse_issuing_region(name, level, label):
    region = parse_issuing_region(name)
    assert region is not None
    assert region.level == level
    assert region.label == label


def test_national_regulation_has_no_region():
    name = "Peraturan Pemerintah (PP) Nomor 35 Tahun 2021 tentang Perjanjian Kerja Waktu Tertentu"
    assert parse_issuing_region(name) is None
    assert is_regional_name(name) is False
    assert is_regional_name("Peraturan Daerah (Perda) Kota Metro Nomor 4 Tahun 2022") is True


def test_kabupaten_and_kota_with_same_name_are_distinct():
    assert Region.of(KABUPATEN, "Bekasi").key == Region.of(KOTA, "Bekasi").key
    assert BEKASI.allows(regional=True, region=Region.of(KOTA, "Bekasi")) is True
    assert BEKASI.allows(regional=True, region=Region.of(KABUPATEN, "Bekasi")) is False


def test_region_label_round_trip():
    assert region_from_label("Kabupaten Luwu Utara") == Region.of(KABUPATEN, "Luwu Utara")
    assert region_from_label("Kab. Bekasi") == Region.of(KABUPATEN, "Bekasi")
    assert region_from_label("Bekasi") is None


# ===========================================================================
# Applicability rule
# ===========================================================================


def test_national_regulation_always_applies():
    assert JAKARTA.allows(regional=False, region=None) is True
    assert UNDETERMINED.allows(regional=False, region=None) is True


def test_perda_of_domicile_province_applies():
    assert JAKARTA.allows_regulation_name(
        "Peraturan Daerah (Perda) Provinsi DKI Jakarta Nomor 6 Tahun 2004 tentang Ketenagakerjaan"
    )


def test_perda_of_other_region_does_not_apply():
    # The case reported by the user: a Jakarta PKWT citing Perda Kab. Luwu Utara.
    assert not JAKARTA.allows_regulation_name(
        "Peraturan Daerah (Perda) Kabupaten Luwu Utara Nomor 8 Tahun 2023 tentang X"
    )


def test_provincial_perda_applies_to_city_in_that_province():
    assert BEKASI.allows(regional=True, region=Region.of(PROVINSI, "Jawa Barat")) is True
    assert BEKASI.allows(regional=True, region=Region.of(PROVINSI, "Jawa Tengah")) is False


def test_undetermined_domicile_excludes_every_regional_regulation():
    assert UNDETERMINED.allows(regional=True, region=Region.of(PROVINSI, "DKI Jakarta")) is False


def test_regional_regulation_with_unknown_region_is_excluded():
    assert JAKARTA.allows(regional=True, region=None) is False
    record = SimpleNamespace(jenis_peraturan="Perda", wilayah=None)
    assert JAKARTA.allows_record(record) is False


def test_allows_record_uses_stored_wilayah():
    ok = SimpleNamespace(jenis_peraturan="Perda", wilayah="Provinsi DKI Jakarta")
    other = SimpleNamespace(jenis_peraturan="Perda", wilayah="Kabupaten Luwu Utara")
    national = SimpleNamespace(jenis_peraturan="UU", wilayah=None)
    assert JAKARTA.allows_record(ok) is True
    assert JAKARTA.allows_record(other) is False
    assert JAKARTA.allows_record(national) is True


# ===========================================================================
# Extraction
# ===========================================================================


def _fake_complete(payload: dict, seen: list | None = None):
    def _complete(system, user, *, operation, zdr_payload):
        if seen is not None:
            seen.append({"operation": operation, "user": user, "zdr": zdr_payload})
        return json.dumps(payload)

    return _complete


def test_extract_jakarta_parties():
    seen: list = []
    result = extract_contract_jurisdiction(
        ["PKWT. Alamat: Jl. Merdeka No. 10, Jakarta", "Pasal 1 ..."],
        complete=_fake_complete(
            {
                "pihak": [
                    {"nama": "PT Sejahtera Abadi", "provinsi": "DKI Jakarta", "kabupaten_kota": None},
                    {"nama": "Budi Santoso", "provinsi": "Jakarta", "kabupaten_kota": None},
                ]
            },
            seen,
        ),
    )
    assert result.determined is True
    assert result.labels == ["Provinsi DKI Jakarta"]
    assert seen[0]["operation"] == "jurisdiction"
    assert "Jl. Merdeka" in seen[0]["zdr"]  # content goes through the ZDR guard


def test_extract_keeps_province_and_city_of_each_party():
    result = extract_contract_jurisdiction(
        ["..."],
        complete=_fake_complete(
            {
                "pihak": [
                    {"nama": "A", "provinsi": "DKI Jakarta", "kabupaten_kota": None},
                    {"nama": "B", "provinsi": "Jawa Barat", "kabupaten_kota": "Kota Bekasi"},
                    {"nama": "C", "provinsi": "Jawa Barat", "kabupaten_kota": "Bogor"},  # ambiguous
                ]
            }
        ),
    )
    assert sorted(result.labels) == ["Kota Bekasi", "Provinsi DKI Jakarta", "Provinsi Jawa Barat"]


def test_extract_without_address_is_undetermined():
    result = extract_contract_jurisdiction(["..."], complete=_fake_complete({"pihak": []}))
    assert result == UNDETERMINED


def test_extract_failure_is_undetermined_and_never_raises():
    def _boom(*_a, **_kw):
        raise RuntimeError("Vertex down")

    assert extract_contract_jurisdiction(["..."], complete=_boom) == UNDETERMINED
    assert extract_contract_jurisdiction(["..."], complete=lambda *a, **k: "not json") == UNDETERMINED
    assert extract_contract_jurisdiction([], complete=_boom) == UNDETERMINED


# ===========================================================================
# Grounding: out-of-region candidates are not read (no MCP credit spent)
# ===========================================================================


class _NoDbSession:
    def execute(self, *_a, **_kw):
        return SimpleNamespace(first=lambda: None)

    def flush(self):
        pass


class _RecordingClient:
    def __init__(self):
        self.read_refs: list = []

    def read_pasal_batch(self, refs):
        self.read_refs.extend(refs)
        return []


def _cand(reg_id: str, name: str) -> CandidateDoc:
    return CandidateDoc(
        canonical_id=reg_id, pasal="1", metadata={"regulation_name": name, "regulation_id": reg_id}
    )


def test_grounding_skips_out_of_region_candidates(monkeypatch):
    monkeypatch.setattr("app.services.mcp_grounding.read_cache.lookup", lambda *a, **k: None)
    client = _RecordingClient()
    result = FetchResult(
        candidates=(
            _cand("342782", "Peraturan Daerah (Perda) Kabupaten Luwu Utara Nomor 8 Tahun 2023"),
            _cand("161904", "Peraturan Pemerintah (PP) Nomor 35 Tahun 2021 tentang PKWT"),
            _cand("100001", "Peraturan Daerah (Perda) Provinsi DKI Jakarta Nomor 6 Tahun 2004"),
        )
    )
    summary = ground_discovery_result(
        _NoDbSession(), client, result, candidate_filter=JAKARTA.allows_candidate
    )
    assert summary.out_of_jurisdiction == 1
    assert [r.regulation_id for r in client.read_refs] == ["161904", "100001"]


# ===========================================================================
# Evidence: out-of-region Perda chunks never reach the judge
# ===========================================================================


class _RegQuery:
    def __init__(self, docs):
        self._docs = docs

    def filter(self, *_a, **_kw):
        return self

    def all(self):
        return self._docs


class _RegSession:
    def __init__(self, docs):
        self._docs = docs

    def query(self, _model):
        return _RegQuery(self._docs)


def _candidate(source_id: uuid.UUID) -> Candidate:
    return Candidate(
        chunk_id=uuid.uuid4(),
        source_type=IndexSourceType.REGULATION_DOCUMENT,
        source_id=source_id,
        pasal="Pasal 1",
        ayat=None,
        text="isi",
        dense_score=0.5,
        sparse_score=0.5,
        combined_score=0.5,
    )


def _doc(jenis: str, wilayah: str | None, nomor: str = "8"):
    return SimpleNamespace(
        id=uuid.uuid4(), jenis_peraturan=jenis, wilayah=wilayah, nomor=nomor, tahun=2023, judul="J"
    )


def test_evidence_drops_out_of_region_perda_and_labels_region():
    luwu = _doc("Perda", "Kabupaten Luwu Utara")
    dki = _doc("Perda", "Provinsi DKI Jakarta")
    pp = _doc("PP", None, nomor="35")
    session = _RegSession([luwu, dki, pp])
    out = _with_regulation_identity(
        session, [_candidate(luwu.id), _candidate(dki.id), _candidate(pp.id)], JAKARTA
    )
    texts = [c.text for c in out]
    assert len(out) == 2
    assert texts[0].startswith("[Perda Provinsi DKI Jakarta Nomor 8 Tahun 2023")
    assert texts[1].startswith("[PP Nomor 35 Tahun 2023")


def test_evidence_unfiltered_without_jurisdiction():
    luwu = _doc("Perda", "Kabupaten Luwu Utara")
    out = _with_regulation_identity(_RegSession([luwu]), [_candidate(luwu.id)])
    assert len(out) == 1


# ===========================================================================
# Citation resolver: same Nomor/Tahun from another region is not picked
# ===========================================================================


class _ResolverQuery:
    def __init__(self, docs):
        self._docs = docs

    def filter(self, *_a, **_kw):
        return self

    def first(self):
        return self._docs[0] if self._docs else None

    def all(self):
        return list(self._docs)


class _ResolverSession:
    def __init__(self, docs):
        self._docs = docs

    def query(self, _model):
        return _ResolverQuery(self._docs)


def _perda_record(wilayah: str):
    return SimpleNamespace(
        id=uuid.uuid4(), jenis_peraturan="Perda", wilayah=wilayah, status="Aktif", ayat=None
    )


def test_resolver_picks_perda_of_domicile_region():
    from app.services.risk_classification import ProvisionReference

    other = _perda_record("Kota Tasikmalaya")
    mine = _perda_record("Provinsi DKI Jakarta")
    ref = ProvisionReference(jenis_peraturan="Perda", nomor="1", tahun=2024, pasal="Pasal 17")

    unfiltered = SqlAlchemyKnowledgeBaseResolver(_ResolverSession([other, mine]))
    assert unfiltered.resolve(ref).source_record_id == other.id  # the old, wrong pick

    filtered = SqlAlchemyKnowledgeBaseResolver(
        _ResolverSession([other, mine]), record_filter=JAKARTA.allows_record
    )
    assert filtered.resolve(ref).source_record_id == mine.id


def test_resolver_suppresses_when_only_other_region_matches():
    from app.services.risk_classification import ProvisionReference

    ref = ProvisionReference(jenis_peraturan="Perda", nomor="8", tahun=2023, pasal="Pasal 81")
    resolver = SqlAlchemyKnowledgeBaseResolver(
        _ResolverSession([_perda_record("Kabupaten Luwu Utara")]),
        record_filter=JAKARTA.allows_record,
    )
    assert resolver.resolve(ref) is None


# ===========================================================================
# Regional discovery hint + unsupported types skipped before reading
# ===========================================================================


def test_regional_query_hint():
    assert JAKARTA.regional_query_hint() == "Peraturan Daerah Provinsi DKI Jakarta"
    assert BEKASI.regional_query_hint() == "Peraturan Daerah Provinsi Jawa Barat Kota Bekasi"
    assert UNDETERMINED.regional_query_hint() is None


def test_grounding_skips_unsupported_types_before_reading(monkeypatch):
    # Pergub / Perbup have no Knowledge_Base Jenis: reading them only wasted credit.
    monkeypatch.setattr("app.services.mcp_grounding.read_cache.lookup", lambda *a, **k: None)
    client = _RecordingClient()
    result = FetchResult(
        candidates=(
            _cand("200001", "Peraturan Gubernur (Pergub) Provinsi DKI Jakarta Nomor 5 Tahun 2020"),
            _cand("200002", "Peraturan Bupati (Perbup) Kabupaten Luwu Timur Nomor 38 Tahun 2024"),
            _cand("100001", "Peraturan Daerah (Perda) Provinsi DKI Jakarta Nomor 6 Tahun 2004"),
            CandidateDoc(canonical_id="300003", pasal="2", metadata={}),  # no identity: kept
        )
    )
    summary = ground_discovery_result(
        _NoDbSession(), client, result, candidate_filter=JAKARTA.allows_candidate
    )
    assert summary.unsupported == 2
    assert [r.regulation_id for r in client.read_refs] == ["100001", "300003"]


# ===========================================================================
# Ayat locator with a point ("1 huruf g") resolves to its parent Ayat
# ===========================================================================


@pytest.mark.parametrize(
    ("ayat", "expected"),
    [
        ("1 huruf g", {"1 huruf g", "1", "(1)"}),
        ("(1) huruf g", {"(1) huruf g", "1", "(1)"}),
        ("ayat (2) angka 3", {"ayat (2) angka 3", "2", "(2)"}),
        ("2a", {"2a", "(2a)"}),
        ("(1)", {"(1)", "1"}),
    ],
)
def test_ayat_forms_include_parent_ayat(ayat, expected):
    from app.services.citation_guardrails import _ayat_forms

    assert expected <= set(_ayat_forms(ayat))


def test_point_inside_ayat_does_not_invent_a_different_ayat():
    from app.services.citation_guardrails import _ayat_forms

    assert "(2)" not in _ayat_forms("1 huruf g")


# ===========================================================================
# Revoked regulations never reach the judge; judged Jenis with region resolves
# ===========================================================================


def test_evidence_drops_revoked_regulation_even_without_jurisdiction():
    revoked = _doc("Permen", None, nomor="70/M-DAG/PER/12/2013")
    revoked.status = "Dicabut"
    active = _doc("UU", None, nomor="8")
    active.status = "Aktif"
    out = _with_regulation_identity(
        _RegSession([revoked, active]), [_candidate(revoked.id), _candidate(active.id)]
    )
    assert [c.source_id for c in out] == [active.id]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Perda Provinsi DKI Jakarta", "Perda"),
        ("Peraturan Daerah Provinsi DKI Jakarta", "Perda"),
        ("Perda Provinsi DKI Jakarta Nomor 2 Tahun 2018 tentang Perpasaran", "Perda"),
        ("Peraturan Menteri Perdagangan", "Permen"),
        ("UU", "UU"),
        ("Surat Edaran Direksi", None),
    ],
)
def test_canonical_jenis_handles_region_and_spelled_out_types(raw, expected):
    from app.services.citation_guardrails import _canonical_jenis

    assert _canonical_jenis(raw) == expected
