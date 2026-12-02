"""Add the issuing region (``wilayah``) to regulation_documents.

A regional regulation (Perda) binds only in the region that issued it, so
analysis must know each Perda's issuing region to cite only the Perda of the
contract parties' domicile. The region is parsed from the Aturan.org
``regulation_name`` ("Peraturan Daerah (Perda) Kabupaten Luwu Utara Nomor 8
Tahun 2023 ..." -> "Kabupaten Luwu Utara").

Backfill: existing Perda rows sourced from Aturan.org get their region from the
cached read payload (``mcp_read_cache``) or discovery candidates
(``mcp_discovery_cache``) of the same ``canonical_id``. Rows whose region cannot
be found stay NULL; such a Perda is treated as not applicable (its territorial
applicability cannot be established).

Additive; downgrade drops the column.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0012_regulation_wilayah"
down_revision: str | None = "0011_llm_token_usage"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Kept local (not imported from app code) so the migration stays stable.
_REGION_RE = re.compile(
    r"\b(Provinsi|Kabupaten|Kota)\s+(?:Administrasi\s+)?(.+?)\s+(?:Nomor|No\.?)\s",
    re.IGNORECASE,
)


def _region_label(name: str | None) -> str | None:
    if not name:
        return None
    match = _REGION_RE.search(name)
    if match is None:
        return None
    level = match.group(1).capitalize()
    region = " ".join(w if w.isupper() else w.capitalize() for w in match.group(2).split())
    return f"{level} {region}"[:128]


def upgrade() -> None:
    op.add_column(
        "regulation_documents", sa.Column("wilayah", sa.String(length=128), nullable=True)
    )

    bind = op.get_bind()
    names: dict[str, str] = {}
    for reg_id, name in bind.execute(
        sa.text(
            "SELECT regulation_id, payload->>'regulation_name' FROM mcp_read_cache "
            "WHERE payload ? 'regulation_name'"
        )
    ):
        if reg_id and name:
            names.setdefault(reg_id, name)
    for (candidates,) in bind.execute(sa.text("SELECT candidates FROM mcp_discovery_cache")):
        for cand in candidates or []:
            meta = cand.get("metadata") or {}
            reg_id = cand.get("canonical_id") or meta.get("regulation_id")
            name = meta.get("regulation_name")
            if reg_id and name:
                names.setdefault(reg_id, name)

    rows = bind.execute(
        sa.text(
            "SELECT DISTINCT canonical_id FROM regulation_documents "
            "WHERE jenis_peraturan = 'Perda' AND canonical_id IS NOT NULL"
        )
    ).all()
    for (canonical_id,) in rows:
        label = _region_label(names.get(canonical_id))
        if label:
            bind.execute(
                sa.text(
                    "UPDATE regulation_documents SET wilayah = :w WHERE canonical_id = :c"
                ),
                {"w": label, "c": canonical_id},
            )


def downgrade() -> None:
    op.drop_column("regulation_documents", "wilayah")
