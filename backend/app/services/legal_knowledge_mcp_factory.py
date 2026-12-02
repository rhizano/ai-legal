"""Factory for a live Aturan.org MCP client + clause fetcher.

Bridges the stored Legal_Knowledge_API configuration (endpoint + API key) to a
ready-to-use :class:`~app.services.legal_knowledge_api_client.MCPClient` backed
by the live Streamable-HTTP transport
(:class:`~app.services.mcp_http_transport.HttpMcpTransport`).

The Analysis_Engine consults the Legal_Knowledge_API **only when configured**:
:func:`build_clause_fetcher` returns ``None`` when no config row (or no API key)
is stored, so analysis runs normally on the existing Knowledge_Base without any
external call (Kebutuhan 3 — opt-in). When configured it returns the client's
``discover_for_clause`` bound method, which the engine calls per Clause and
whose failures are already non-fatal fallbacks (Kebutuhan 3.10).

Secret handling: the stored ``api_key`` is read here and passed only to the
transport's ``Authorization`` header; it is never logged (Kebutuhan 3.2). For
the MVP the ``api_key`` column holds the key (or a secret reference); a real
deployment resolves it from a secret manager before this point.
"""

from __future__ import annotations

import datetime
import time

from sqlalchemy.orm import Session

from app.config import get_settings
from app.services import mcp_discovery_cache as cache
from app.services.jurisdiction import is_regional_name
from app.services.legal_knowledge_api import get_active_config
from app.services.legal_knowledge_api_client import (
    PASAL_TOP_K_DEFAULT,
    ClauseContext,
    ClientConfig,
    FetchResult,
    MCPClient,
)
from app.services.logging_utils import log_mcp_call, get_or_create_request_id
from app.services.mcp_grounding import ground_discovery_result
from app.services.mcp_http_transport import HttpMcpTransport


def build_mcp_client(session: Session) -> MCPClient | None:
    """Build a live :class:`MCPClient` from the stored config, or ``None``.

    Returns ``None`` when the Legal_Knowledge_API is not configured or has no
    API key — the caller then skips external consultation.
    """
    config = (
        session.query(_config_model())
        .order_by(_config_model().id)
        .first()
    )
    if config is None or not config.api_key:
        return None

    request_id = get_or_create_request_id()
    
    # Log client build with endpoint and configuration (no credentials)
    log_mcp_call(
        provider='mcp_client',
        tool_name='build',
        input_data={
            'request_id': request_id,
            'endpoint': config.endpoint,
            'rate_limit_per_sec': config.rate_limit_per_sec,
            'timeout_seconds': config.timeout_seconds,
            'max_retries': config.max_retries,
        },
        output_data={'status': 'building'},
        latency_ms=0,
        status='success',
        request_id=request_id,
    )

    client_config = ClientConfig(
        endpoint=config.endpoint,
        credentials=config.api_key,  # secret — passed only to the Bearer header
        rate_limit=float(config.rate_limit_per_sec),
        timeout_seconds=int(config.timeout_seconds),
        max_retries=int(config.max_retries),
    )
    transport = HttpMcpTransport(config.endpoint, config.api_key)
    return MCPClient(client_config, transport, audit_session=session)


def _cache_query_key(query: str, top_k: int) -> str:
    """Discovery cache key: the query plus the requested ``top_k``.

    The legacy key (query only) is kept for the old default ``top_k`` so a
    previous discovery of the same query is still reused; any other ``top_k``
    gets its own key, because a cached 10-candidate result cannot stand in for a
    20-candidate request.
    """
    return query if top_k == PASAL_TOP_K_DEFAULT else f"{query}\x1ftop_k={top_k}"


def build_clause_fetcher(session: Session):
    """Return a clause fetcher bound to a live MCP client, or ``None``.

    The returned callable matches the Analysis_Engine ``ClauseFetcher`` seam
    (``ClauseContext -> FetchResult | None``). ``None`` means "not configured —
    do not consult the Legal_Knowledge_API".

    Per Clause it runs up to two discovery passes, each cached and grounded
    (read -> store -> index) on its own read budget:

    1. **Clause pass** — the clause query with ``mcp_discovery_top_k``
       candidates; up to ``mcp_max_reads_per_clause`` Pasal are read.
    2. **Regional pass** — only when ``context.region_hint`` is set (the
       parties' domicile is known) and ``mcp_regional_discovery_enabled``: the
       same query prefixed with the region ("Peraturan Daerah Provinsi DKI
       Jakarta ..."), keeping only applicable *regional* regulations; up to
       ``mcp_regional_max_reads_per_clause`` Pasal are read.

    ``context.candidate_filter`` (territorial applicability) applies to both
    passes before any read.
    """
    client = build_mcp_client(session)
    if client is None:
        return None

    def _discover(
        context: ClauseContext, *, top_k: int, prefix: str | None, label: str
    ) -> FetchResult:
        """One cached discovery pass (Kebutuhan 3). Never raises."""
        request_id = get_or_create_request_id()
        start_time = time.time()
        context_summary = {
            'clause_id': context.clause_id,
            'clause_type': context.clause_type,
            'context_length': len(str(context)) if context else 0,
            'pass': label,
            'top_k': top_k,
        }

        # DISCOVERY cache lookup (Kebutuhan 3): reuse a prior successful discovery
        # for an identical normalised query instead of re-spending MCP credit.
        query_hash = cache.hash_query(_cache_query_key(context.build_query(prefix), top_k))
        cached_row = cache.lookup(
            session,
            query_hash,
            ttl=datetime.timedelta(hours=get_settings().llm.mcp_discovery_cache_ttl_hours),
        )
        if cached_row is not None:
            result = cache.build_fetch_result_from_cache(cached_row)
            log_mcp_call(
                provider='mcp_client',
                tool_name='discover_for_clause',
                input_data=context_summary,
                output_data={
                    'candidates_count': len(result.candidates),
                    'status': 'success',
                    'source': 'cache',
                },
                latency_ms=(time.time() - start_time) * 1000,
                status='success',
                request_id=request_id,
            )
            return result

        try:
            result = client.discover_for_clause(context, top_k=top_k, prefix=prefix)
            log_mcp_call(
                provider='mcp_client',
                tool_name='discover_for_clause',
                input_data=context_summary,
                output_data={
                    'candidates_count': len(result.candidates),
                    'status': 'success',
                    'source': 'live',
                },
                latency_ms=(time.time() - start_time) * 1000,
                status='success',
                request_id=request_id,
            )
            # Persist a successful discovery so a repeat analysis of the same
            # Clause reuses it (never cache a fallback). Best-effort / non-fatal.
            if not result.fallback:
                cache.write(session, query_hash=query_hash, result=result)
            return result
        except Exception as e:  # noqa: BLE001 - Kebutuhan 3.10: never fatal
            log_mcp_call(
                provider='mcp_client',
                tool_name='discover_for_clause',
                input_data=context_summary,
                output_data={'status': 'error', 'source': 'live'},
                latency_ms=(time.time() - start_time) * 1000,
                status='error',
                error=str(e),
                request_id=request_id,
            )
            return FetchResult(
                candidates=(), fallback=True, endpoint='', tool='discover_for_clause'
            )

    def _ground(
        context: ClauseContext,
        result: FetchResult,
        *,
        max_reads: int,
        candidate_filter,
        label: str,
    ) -> None:
        """READ -> store -> index the pass's top candidates (Kebutuhan 3.4, 3.7, 3.13)."""
        request_id = get_or_create_request_id()
        grounding_start = time.time()
        try:
            summary = ground_discovery_result(
                session,
                client,
                result,
                max_reads=max_reads,
                candidate_filter=candidate_filter,
            )
            log_mcp_call(
                provider='mcp_client',
                tool_name='ground_discovery_result',
                input_data={'clause_id': context.clause_id, 'pass': label},
                output_data={
                    'requested': summary.requested,
                    'reused': summary.reused,
                    'stored': summary.stored,
                    'skipped': summary.skipped,
                    'failed': summary.failed,
                    'read_cache_hits': summary.read_cache_hits,
                    'out_of_jurisdiction': summary.out_of_jurisdiction,
                    'unsupported': summary.unsupported,
                    'refreshed': summary.refreshed,
                },
                latency_ms=(time.time() - grounding_start) * 1000,
                status='success',
                request_id=request_id,
            )
            # After grounding flushes MCP-discovered regulations, flush pending
            # writes and expire the identity map so the following retrieval and
            # the citation resolver see the newly persisted rows (Kebutuhan 3.13).
            session.flush()
            session.expire_all()
        except Exception as e:  # noqa: BLE001 - grounding must never break analysis
            log_mcp_call(
                provider='mcp_client',
                tool_name='ground_discovery_result',
                input_data={'clause_id': context.clause_id, 'pass': label},
                output_data={'status': 'error'},
                latency_ms=(time.time() - grounding_start) * 1000,
                status='error',
                error=f"{type(e).__name__}: {e}",
                request_id=request_id,
            )

    def _fetch(context: ClauseContext) -> FetchResult:
        llm = get_settings().llm
        applies = getattr(context, "candidate_filter", None)

        result = _discover(context, top_k=llm.mcp_discovery_top_k, prefix=None, label='clause')
        if not result.fallback:
            _ground(
                context,
                result,
                max_reads=llm.mcp_max_reads_per_clause,
                candidate_filter=applies,
                label='clause',
            )

        hint = getattr(context, "region_hint", None)
        if hint and llm.mcp_regional_discovery_enabled:

            def _regional_only(cand) -> bool:
                meta = getattr(cand, "metadata", None) or {}
                name = meta.get("regulation_name") if isinstance(meta, dict) else None
                if not is_regional_name(name if isinstance(name, str) else None):
                    return False  # national hits are the clause pass's job
                return applies(cand) if applies is not None else True

            regional = _discover(
                context, top_k=llm.mcp_regional_top_k, prefix=hint, label='regional'
            )
            if not regional.fallback:
                _ground(
                    context,
                    regional,
                    max_reads=llm.mcp_regional_max_reads_per_clause,
                    candidate_filter=_regional_only,
                    label='regional',
                )
        return result

    return _fetch


def _config_model():
    # Imported lazily to avoid importing the ORM model at module import time.
    from app.models.legal_knowledge_api_config import LegalKnowledgeApiConfig

    return LegalKnowledgeApiConfig


# ``get_active_config`` is re-exported for callers that only need the view.
__all__ = ["build_clause_fetcher", "build_mcp_client", "get_active_config"]
