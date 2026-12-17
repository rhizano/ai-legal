"""Gemini-format judge prompt and parsing helpers used by the Vertex AI connector.

The judge instructions, evidence formatting, ``generateContent`` request/response
handling and the JSON-judgement parser live here and are used by
:mod:`app.services.vertex_connector` (Gemini on Vertex AI), including the
"no provision -> no conflict" parsing rule.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from app.models.enums import IndexSourceType
from app.services.embeddings import EmbeddingError
from app.services.language import LANG_EN, LANG_ID, clause_language
from app.services.norm_hierarchy import HIERARCHY_ORDERING_ID, UNKNOWN_RANK
from app.services.norm_hierarchy import rank as norm_rank
from app.services.reranking import RankedCandidate
from app.services.risk_classification import (
    looks_like_preamble,
    ProvisionReference,
    RiskClassificationError,
    RiskJudgment,
)

_DEFAULT_TIMEOUT = 30.0
_MAX_EVIDENCE = 8
#: Slots within _MAX_EVIDENCE reserved for Legal_Article (supporting) evidence.
_MAX_ARTICLE_EVIDENCE = 2


class GeminiError(RuntimeError):
    """A transport/protocol failure talking to the Gemini API."""


def _require_https(url: str) -> str:
    if not url.lower().startswith("https://"):
        raise GeminiError("Gemini endpoint must be https")
    return url


_LABEL_JENIS = re.compile(r"^\[(\S+)")
_LABEL_SINCE = re.compile(r"berlaku sejak (\d{4}-\d{2}-\d{2})")


def _authority_key(ranked: RankedCandidate) -> tuple[int, int]:
    """Sort key: higher-tier norm first, then newer 'berlaku sejak' first."""
    text = ranked.candidate.text or ""
    m = _LABEL_JENIS.match(text)
    tier = norm_rank(m.group(1)) if m else UNKNOWN_RANK
    s = _LABEL_SINCE.search(text[:400])
    since = int(s.group(1).replace("-", "")) if s else 0
    return (tier, -since)


def _is_article(ranked: RankedCandidate) -> bool:
    return str(getattr(ranked.candidate, "source_type", "")) == IndexSourceType.LEGAL_ARTICLE.value


def _select_evidence(evidence: list[RankedCandidate]) -> list[RankedCandidate]:
    """Pick at most ``_MAX_EVIDENCE`` items for the judge.

    Regulations come first, highest/newest norm first (stable sort), so they are
    never cut off nor buried below an older/lower regulation. Up to
    ``_MAX_ARTICLE_EVIDENCE`` Legal_Article items (in relevance order) keep a
    reserved slot at the end; otherwise they would always be cut off, since an
    article has no norm tier.
    """
    articles = [r for r in evidence if _is_article(r)][:_MAX_ARTICLE_EVIDENCE]
    regulations = sorted((r for r in evidence if not _is_article(r)), key=_authority_key)
    return regulations[: _MAX_EVIDENCE - len(articles)] + articles


def _evidence_block(evidence: list[RankedCandidate]) -> str:
    lines: list[str] = []
    for i, ranked in enumerate(_select_evidence(evidence), start=1):
        c = ranked.candidate
        ayat = f" Ayat {c.ayat}" if getattr(c, "ayat", None) else ""
        lines.append(f"[{i}] {c.pasal}{ayat}: {c.text}")
    return "\n".join(lines)


_JUDGE_INSTRUCTIONS = (
    "Anda advokat senior hukum kontrak Indonesia yang me-review satu klausa "
    "kontrak untuk klien. Lakukan DUA penilaian terpisah.\n"
    "A. KEPATUHAN HUKUM terhadap BUKTI PERATURAN. Bukti diberi nomor [1], [2], "
    "... dan diawali identitas peraturan dalam kurung siku, misalnya "
    "[UU Nomor 30 Tahun 1999 tentang ...]. Bukti berasal dari pencarian "
    "semantik, jadi sebagian bisa tidak relevan. Tentukan dulu jenis "
    "perjanjian dan kedudukan para pihak, lalu pilih hanya bukti yang benar-"
    "benar berlaku untuk klausa ini. conflicts_mandatory=true hanya jika klausa "
    "jelas melanggar provisi wajib pada bukti yang berlaku.\n"
    "B. KUALITAS DRAFTING terhadap praktik standar kontrak komersial Indonesia "
    "untuk kategori klausa ini. Penilaian ini TIDAK bergantung pada bukti. "
    "Periksa: unsur standar yang tidak ada (misalnya batas waktu, prosedur "
    "pemberitahuan, akibat hukum, batas tanggung jawab), rumusan yang ambigu "
    "atau multitafsir, ketidakseimbangan hak dan kewajiban yang merugikan salah "
    "satu pihak, rujukan yang tidak jelas, dan pengesampingan ketentuan "
    "undang-undang yang berisiko (misalnya Pasal 1266 KUHPerdata). Catat hanya "
    "masalah yang material dan konkret pada teks klausa.\n"
    "Bagian '=== KONTEKS KONTRAK ===' setelah klausa hanya berisi judul kontrak "
    "dan judul pasal lain. Gunakan untuk memahami jenis perjanjian, dan JANGAN "
    "menyatakan suatu ketentuan tidak ada jika sudah diatur di pasal lain. "
    "Jangan menilai pasal lain.\n"
    "ATURAN ANTI-KEBOCORAN (WAJIB): teks setelah '=== KONTEKS KONTRAK' adalah "
    "konteks latar SAJA. conflicts_mandatory, tingkat risiko, "
    "conflicting_provision, dan issues HARUS didasarkan SEMATA-MATA pada teks "
    "klausa SEBELUM penanda tersebut. Jika satu-satunya dasar pelanggaran adalah "
    "fakta (misalnya jangka waktu atau gaji) yang hanya tertulis di konteks "
    "kontrak/pasal lain dan TIDAK ada di teks klausa yang dinilai, JANGAN "
    "menandai klausa ini; masalah itu milik pasal yang memuat faktanya. "
    "Contoh: klausa judul/pembuka tidak boleh di-Red-flag karena lama jangka "
    "waktu yang diatur di pasal jangka waktu tersendiri.\n"
    "ATURAN KEBERLAKUAN WILAYAH: peraturan daerah (Perda, Peraturan Gubernur/"
    "Bupati/Walikota) hanya berlaku di wilayah penerbitnya. Gunakan peraturan "
    "daerah HANYA jika wilayahnya sesuai domisili para pihak yang disebut di "
    "konteks kontrak; jangan mengutip peraturan daerah dari wilayah lain.\n"
    "ATURAN HIERARKI NORMA (lex superior): jika ketentuan pada bukti saling "
    "bertentangan mengenai kewajiban yang sama, peraturan dengan jenis lebih "
    f"tinggi yang berlaku. Urutan (tertinggi ke terendah): {HIERARCHY_ORDERING_ID}. "
    "Rationale dan conflicting_provision harus mencerminkan norma yang berlaku "
    "(lebih tinggi); jangan mendasarkan temuan pada peraturan yang lebih rendah.\n"
    "ATURAN PERATURAN TERBARU (lex posterior): jika dua ketentuan sederajat "
    "atau peraturan yang lebih baru secara tegas mengubah/mencabut yang lama "
    "mengenai hal yang sama, yang berlaku adalah yang lebih baru (lihat "
    "'berlaku sejak' pada identitas bukti). Bukti bertanda 'STATUS: DIUBAH' "
    "bukan bunyi yang berlaku: jangan mendasarkan conflicts_mandatory atau "
    "conflicting_provision padanya; gunakan ketentuan yang mengubahnya bila ada "
    "di bukti. Peraturan pelaksana (PP) yang bertentangan dengan undang-undang "
    "yang lebih baru tidak berlaku sepanjang bertentangan.\n"
    "ATURAN BATAS ANGKA (WAJIB): sebelum menilai, bandingkan angka/batas yang "
    "diatur SEMUA bukti nasional (UU, PP, dst.) untuk hal yang sama (misalnya "
    "jangka waktu PKWT). Jika undang-undang yang lebih tinggi/lebih baru "
    "menetapkan batas yang lebih ketat daripada peraturan pelaksana (PP), "
    "patokan penilaian adalah undang-undang itu; klausa yang melampaui batas "
    "undang-undang tersebut conflicts_mandatory=true dan conflicting_provision "
    "adalah undang-undang itu, MESKIPUN klausa sesuai dengan PP yang lebih "
    "longgar. PP tidak dapat mengesampingkan undang-undang dengan alasan lex "
    "specialis. Jangan pernah menyatakan klausa 'sejalan' dengan PP bila "
    "bertentangan dengan undang-undang pada bukti.\n"
    "ATURAN PEMILIHAN SITASI (WAJIB): jika beberapa bukti yang berlaku mengatur "
    "hal yang sama, MESKIPUN isinya sejalan atau tidak saling bertentangan, "
    "conflicting_provision HARUS ketentuan dengan jenis peraturan tertinggi "
    "menurut urutan hierarki di atas; jika sederajat, pilih yang 'berlaku sejak' "
    "paling baru. Peraturan daerah dipakai sebagai conflicting_provision HANYA "
    "jika tidak ada ketentuan nasional pada bukti yang mengatur hal tersebut; "
    "bila ada, peraturan daerah cukup dicantumkan di supporting_provisions. "
    "Rationale dan issues harus menyebut ketentuan yang dipilih itu.\n"
    "ATURAN ARTIKEL HUKUM (WAJIB): bukti berlabel '[ARTIKEL HUKUM ...]' adalah "
    "tulisan/analisis, BUKAN peraturan. Boleh dipakai untuk memahami dan "
    "menjelaskan penilaian di rationale/issues, tetapi JANGAN pernah dimasukkan "
    "ke conflicting_provision atau supporting_provisions, dan JANGAN menjadi "
    "satu-satunya dasar conflicts_mandatory=true; pelanggaran wajib selalu "
    "harus bersumber dari bukti peraturan.\n"
    "Green berarti klausa wajar dan dapat diterima apa adanya; jangan mencari-"
    "cari masalah kecil atau preferensi gaya bahasa.\n"
    "Jawab HANYA dengan JSON objek dengan field:\n"
    '"relevant_evidence": array nomor bukti yang berlaku (kosong jika tidak ada);\n'
    '"conflicts_mandatory": boolean;\n'
    '"conflicting_provision": objek {jenis_peraturan, nomor, tahun, pasal, ayat} '
    "dari bukti yang berlaku, atau null;\n"
    '"supporting_provisions": array paling banyak 3 objek {jenis_peraturan, '
    "nomor, tahun, pasal, ayat} dari bukti yang berlaku;\n"
    '"issues": array paling banyak 4 objek {"tingkat": "material" atau "minor", '
    '"masalah": string, "saran": string} dalam bahasa Indonesia (kosong jika '
    'tidak ada). "material" HANYA untuk masalah yang nyata dapat menimbulkan '
    "sengketa, kerugian, atau ketidakpastian hukum yang signifikan bagi klien "
    "(misalnya kewajiban utama tanpa batas waktu, hak sepihak yang merugikan, "
    "rujukan yang salah, pengesampingan undang-undang yang berisiko). Perbaikan "
    'kecil, kelengkapan opsional, dan praktik terbaik adalah "minor";\n'
    '"ambiguous_or_nonstandard": boolean, true hanya jika ada issue "material" '
    "dari penilaian B;\n"
    '"rationale": ringkasan penilaian 1-3 kalimat dalam bahasa Indonesia.\n'
    "Salin jenis_peraturan, nomor, tahun, dan pasal persis dari identitas "
    "bukti; jangan mengarang peraturan atau Pasal di luar bukti."
)


# Appended for an English clause. The Indonesian instructions stay the
# reasoning frame; only the language of the free-text fields changes.
_ENGLISH_OUTPUT_RULE = (
    "ATURAN BAHASA OUTPUT (WAJIB): klausa yang dinilai berbahasa Inggris. "
    "Tulis SELURUH nilai \"masalah\", \"saran\", dan \"rationale\" dalam "
    "bahasa Inggris (English) yang baku, tanpa mencampur bahasa Indonesia. "
    "Nama dan identitas peraturan Indonesia (misalnya 'UU Nomor 8 Tahun 1999 "
    "tentang Perlindungan Konsumen') ditulis sebagaimana aslinya. Nilai "
    "\"tingkat\" tetap \"material\" atau \"minor\"."
)


def _judge_instructions(lang: str) -> str:
    """Judge instructions with the free-text output language set to ``lang``."""
    if lang != LANG_EN:
        return _JUDGE_INSTRUCTIONS
    english = _JUDGE_INSTRUCTIONS.replace(
        "dalam bahasa Indonesia", "dalam bahasa Inggris (English)"
    )
    return f"{english}\n{_ENGLISH_OUTPUT_RULE}"


_PREAMBLE_NOTE = (
    "CATATAN: blok klausa ini tampak sebagai judul/pembuka (preamble). Nilai "
    "HANYA isinya sendiri; jangan menilai fakta dari konteks kontrak.\n\n"
)


def _preamble_note(clause_text: str) -> str:
    return _PREAMBLE_NOTE if looks_like_preamble(clause_text) else ""


def _build_judge_payload(
    clause_text: str, evidence: list[RankedCandidate]
) -> dict[str, Any]:
    instructions = _judge_instructions(clause_language(clause_text))
    prompt = (
        f"{instructions}\n\n{_preamble_note(clause_text)}"
        f"KLAUSA:\n{clause_text}\n\n"
        f"BUKTI PERATURAN:\n{_evidence_block(evidence)}"
    )
    return {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.0,
            "responseMimeType": "application/json",
        },
    }


def _extract_text(response: Mapping[str, Any]) -> str:
    """Return the answer text, skipping thought-summary parts (``thought: true``).

    With thinking enabled a candidate may carry thought parts before the answer
    part, so the first *non-thought* text part is the response.
    """
    candidates = response.get("candidates")
    if isinstance(candidates, list) and candidates:
        first = candidates[0]
        content = first.get("content") if isinstance(first, Mapping) else None
        if isinstance(content, Mapping):
            parts = content.get("parts")
            if isinstance(parts, list):
                for part in parts:
                    if not isinstance(part, Mapping) or part.get("thought") is True:
                        continue
                    text = part.get("text")
                    if isinstance(text, str):
                        return text
    raise GeminiError("Gemini response missing candidate text")


def _parse_judgment(text: str, lang: str = LANG_ID) -> RiskJudgment:
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RiskClassificationError("Gemini judgement was not valid JSON") from exc
    if not isinstance(obj, Mapping):
        raise RiskClassificationError("Gemini judgement was not a JSON object")

    conflicts = bool(obj.get("conflicts_mandatory"))
    ambiguous = bool(obj.get("ambiguous_or_nonstandard"))
    provision: ProvisionReference | None = None
    raw = obj.get("conflicting_provision")
    if conflicts and isinstance(raw, Mapping):
        provision = _parse_provision(raw)
        if provision is None:
            conflicts = False
    elif conflicts:
        conflicts = False
    supporting: list[ProvisionReference] = []
    raw_supporting = obj.get("supporting_provisions")
    if isinstance(raw_supporting, list):
        for item in raw_supporting[:3]:
            if isinstance(item, Mapping):
                parsed = _parse_provision(item)
                if parsed is not None:
                    supporting.append(parsed)
    rationale = obj.get("rationale")
    issues, material = _parse_issues(obj.get("issues"), lang)
    # A material drafting issue is the Yellow condition (Kebutuhan 13.3), even
    # if the model forgot to set the flag; minor issues stay suggestions only.
    if isinstance(obj.get("issues"), list) and any(
        isinstance(i, Mapping) for i in obj["issues"]
    ):
        ambiguous = material
    else:
        ambiguous = ambiguous or material
    relevant = obj.get("relevant_evidence")
    has_relevant: bool | None = None
    if isinstance(relevant, list):
        has_relevant = len(relevant) > 0
    if has_relevant is False and (conflicts or supporting):
        # Citing a provision implies the model found relevant evidence.
        has_relevant = True
    return RiskJudgment(
        conflicts_mandatory=conflicts,
        conflicting_provision=provision,
        ambiguous_or_nonstandard=ambiguous,
        rationale=str(rationale) if isinstance(rationale, str) else None,
        supporting_provisions=tuple(supporting),
        issues=issues,
        has_relevant_evidence=has_relevant,
    )


def _parse_issues(raw: Any, lang: str = LANG_ID) -> tuple[tuple[str, ...], bool]:
    """Turn the judge's ``issues`` into display strings + "any material" flag.

    Accepts objects ``{tingkat, masalah, saran}`` (current prompt) and plain
    strings (treated as material, the earlier prompt's meaning). Each display
    string is prefixed ``[Material]`` / ``[Minor]`` and carries the suggestion.
    """
    if not isinstance(raw, list):
        return (), False
    out: list[str] = []
    material = False
    for item in raw[:6]:
        if isinstance(item, str) and item.strip():
            out.append(f"[Material] {item.strip()}")
            material = True
        elif isinstance(item, Mapping):
            problem = str(item.get("masalah") or "").strip()
            if not problem:
                continue
            level = str(item.get("tingkat") or "").strip().lower()
            is_material = level == "material"
            material = material or is_material
            advice = str(item.get("saran") or "").strip()
            text = f"[{'Material' if is_material else 'Minor'}] {problem}"
            if advice:
                label = "Suggestion" if lang == LANG_EN else "Saran"
                text += f" {label}: {advice}"
            out.append(text)
    return tuple(out), material


_NOMOR_PREFIX_RE = re.compile(r"^\s*(?:nomor|no\.?)\s*", re.IGNORECASE)
_NOMOR_TAHUN_RE = re.compile(r"\s+tahun\b\s*(?P<tahun>\d{4})?.*$", re.IGNORECASE | re.DOTALL)


def _normalize_nomor(raw: str) -> tuple[str, int | None]:
    """Strip the "Nomor" prefix and a "Tahun YYYY" tail the model copies into nomor.

    The judge often writes ``"27 Tahun 2026"`` or ``"Nomor 6 Tahun 2004"``; the
    Knowledge_Base stores ``"27"`` / ``"6"``, so the exact-match resolver would
    suppress a correct reference. Returns the bare nomor and the year found in
    the tail (if any).
    """
    text = _NOMOR_PREFIX_RE.sub("", raw.strip())
    year: int | None = None
    match = _NOMOR_TAHUN_RE.search(text)
    if match:
        if match.group("tahun"):
            year = int(match.group("tahun"))
        text = text[: match.start()]
    return text.strip(), year


def _parse_provision(raw: Mapping[str, Any]) -> ProvisionReference | None:
    """Parse one judged provision object; ``None`` when a field is missing/invalid."""
    try:
        nomor, nomor_year = _normalize_nomor(str(raw["nomor"]))
        raw_tahun = raw.get("tahun")
        tahun = int(raw_tahun) if raw_tahun not in (None, "") else nomor_year
        if not nomor or tahun is None:
            return None
        ayat_raw = raw.get("ayat")
        ayat = str(ayat_raw).strip().strip("()").strip() if ayat_raw not in (None, "") else None
        return ProvisionReference(
            jenis_peraturan=str(raw["jenis_peraturan"]).strip(),
            nomor=nomor,
            tahun=int(tahun),
            pasal=str(raw["pasal"]).strip(),
            ayat=ayat or None,
        )
    except (KeyError, ValueError, TypeError):
        return None


def _extract_embedding(response: Mapping[str, Any]) -> list[float]:
    emb = response.get("embedding")
    if isinstance(emb, Mapping):
        values = emb.get("values")
        if isinstance(values, list):
            try:
                return [float(v) for v in values]
            except (TypeError, ValueError) as exc:
                raise EmbeddingError(
                    "Gemini embedding had non-numeric values"
                ) from exc
    raise EmbeddingError("Gemini response missing embedding values")


__all__ = [
    "GeminiError",
]
