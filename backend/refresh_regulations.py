"""Re-read stale Aturan.org Pasal in the Knowledge_Base and update their status.

Run after a new law is published (or periodically) so Pasal that were amended or
repealed since they were stored stop being used as current law:

    .venv\\Scripts\\python.exe refresh_regulations.py         # older than LLM_MCP_KB_REFRESH_HOURS
    .venv\\Scripts\\python.exe refresh_regulations.py --all   # every Aturan.org Pasal

Spends Aturan.org credit: one baca_isi_pasal_batch call per 20 Pasal.
"""

from __future__ import annotations

import argparse
import datetime

from app.config import get_settings
from app.db import get_session_factory
from app.services.legal_knowledge_mcp_factory import build_mcp_client
from app.services.mcp_grounding import refresh_regulations


def main() -> None:
    parser = argparse.ArgumentParser(description="Refresh Aturan.org Pasal status")
    parser.add_argument("--all", action="store_true", help="re-read every Aturan.org Pasal")
    args = parser.parse_args()

    hours = get_settings().llm.mcp_kb_refresh_hours
    # --all: any record older than 1 second counts as stale.
    max_age = datetime.timedelta(seconds=1) if args.all else datetime.timedelta(hours=hours)

    session = get_session_factory()()
    try:
        client = build_mcp_client(session)
        if client is None:
            raise SystemExit("Legal_Knowledge_API (Aturan.org) belum dikonfigurasi.")
        summary = refresh_regulations(session, client, max_age=max_age)
        session.commit()
        print(
            f"Pasal dicek: {summary.checked} | status berubah: {summary.status_changed} "
            f"| gagal dibaca: {summary.failed}"
        )
    finally:
        session.close()


if __name__ == "__main__":
    main()
