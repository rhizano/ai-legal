"""Tests for regulation currency: per-Pasal status, refresh, cache expiry, labels."""

from __future__ import annotations

import datetime
import uuid
from types import SimpleNamespace

import pytest

from app.models.enums import RegulationStatus
from app.services import mcp_discovery_cache as dcache
from app.services.analysis_engine import _regulation_label
from app.services.gemini_connector import _JUDGE_INSTRUCTIONS
from app.services.mcp_grounding import _is_stale, resolve_currency

_UU13_59 = {
    "validity_status": "Berlaku",
    "status_pasal": {
        "oleh": "Peraturan Pemerintah Pengganti Undang-Undang (Perpu) Nomor 2 Tahun 2022 tentang Cipta Kerja",
        "lokasi": "Pasal 81 angka 15",
        "status": "diubah",
    },
}


def test_pasal_amended_in_force_regulation_is_diubah_with_note():
    status, note = resolve_currency(_UU13_59)
    assert status is RegulationStatus.DIUBAH
    assert note == (
        "Diubah oleh Peraturan Pemerintah Pengganti Undang-Undang (Perpu) Nomor 2 Tahun "
        "2022 tentang Cipta Kerja (Pasal 81 angka 15)"
    )


def test_repealed_regulation_wins_over_amended_pasal():
    status, note = resolve_currency({**_UU13_59, "validity_status": "Tidak Berlaku"})
    assert status is RegulationStatus.DICABUT
    assert "tidak berlaku" in note.lower()


def test_pasal_repealed_by_later_law():
    data = {
        "validity_status": "Berlaku",
        "status_pasal": {"status": "dicabut", "oleh": "UU Nomor 27 Tahun 2026", "lokasi": "Pasal 311"},
    }
    assert resolve_currency(data) == (
        RegulationStatus.DICABUT,
        "Dicabut oleh UU Nomor 27 Tahun 2026 (Pasal 311)",
    )


def test_plain_in_force_pasal_is_aktif():
    assert resolve_currency({"validity_status": "BERLAKU", "status_pasal": None}) == (
        RegulationStatus.AKTIF,
        None,
    )


def test_staleness():
    week = datetime.timedelta(hours=168)
    now = datetime.datetime.now(datetime.UTC)
    assert _is_stale(None, week) is True
    assert _is_stale(now - datetime.timedelta(days=8), week) is True
    assert _is_stale(now - datetime.timedelta(days=1), week) is False
    assert _is_stale(None, datetime.timedelta(0)) is False  # disabled


class _Session:
    def __init__(self, row):
        self.row = row
        self.deleted = []

    def execute(self, *_a, **_k):
        return SimpleNamespace(scalar_one_or_none=lambda: self.row)

    def delete(self, row):
        self.deleted.append(row)

    def flush(self):
        pass


def test_discovery_cache_expires_after_ttl():
    old = SimpleNamespace(created_at=datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=8))
    session = _Session(old)
    assert dcache.lookup(session, "h", ttl=datetime.timedelta(hours=168)) is None
    assert session.deleted == [old]  # removed so the fresh discovery can be written


def test_discovery_cache_hit_within_ttl_and_without_ttl():
    fresh = SimpleNamespace(created_at=datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=1))
    assert dcache.lookup(_Session(fresh), "h", ttl=datetime.timedelta(hours=168)) is fresh
    old = SimpleNamespace(created_at=datetime.datetime(2020, 1, 1, tzinfo=datetime.UTC))
    assert dcache.lookup(_Session(old), "h") is old


def _doc(**kw):
    base = dict(
        id=uuid.uuid4(), jenis_peraturan="UU", nomor="13", tahun=2003, judul="Ketenagakerjaan",
        wilayah=None, status="Aktif", status_note=None, tanggal_berlaku=datetime.date(2003, 3, 25),
    )
    base.update(kw)
    return SimpleNamespace(**base)


def test_evidence_label_carries_date_and_amendment_status():
    label = _regulation_label(
        _doc(status="Diubah", status_note="Diubah oleh Perpu Nomor 2 Tahun 2022 (Pasal 81 angka 15)")
    )
    assert "berlaku sejak 2003-03-25" in label
    assert "STATUS: DIUBAH - Diubah oleh Perpu Nomor 2 Tahun 2022 (Pasal 81 angka 15)" in label
    assert "bukan bunyi yang berlaku" in label


def test_evidence_label_hides_unknown_date():
    label = _regulation_label(_doc(tanggal_berlaku=datetime.date(1900, 1, 1)))
    assert "berlaku sejak" not in label and "STATUS" not in label


@pytest.mark.parametrize("phrase", ["lex posterior", "STATUS: DIUBAH", "berlaku sejak"])
def test_judge_prompt_has_lex_posterior_rule(phrase):
    assert phrase in _JUDGE_INSTRUCTIONS
