# Fungsi dan Teknis Pemanggilan MCP Aturan.org

## Pendahuluan

**MCP Aturan.org** adalah Model Context Protocol server yang menyediakan akses ke knowledge base peraturan perundang-undangan Indonesia secara real-time. Ini bukan REST API biasa—ini adalah **structured protocol over Streamable HTTP** dengan JSON-RPC 2.0.

---

## 1. Fungsi Utama MCP Aturan.org

### Tujuan
Menyediakan **legal knowledge layer** yang:
- ✓ Up-to-date (real-time regulatory changes)
- ✓ Authoritative (official Indonesian regulations)
- ✓ Searchable (discovery tools)
- ✓ Readable (full text retrieval)

### Masalah yang Diselesaikan
```
❌ OLD APPROACH (Pre-training cutoff):
   "My training data ends in April 2023"
   "Pasal X dari UU Y 2024? Tidak tahu"
   → Stale knowledge

✅ NEW APPROACH (MCP Integration):
   "Sebagai, check Aturan.org for Pasal X UU Y 2024"
   "Real-time knowledge, always current"
   → Always up-to-date
```

---

## 2. Arsitektur MCP

### Protocol Stack

```
Application Layer (Legal Document Review)
        ↓ (JSON-RPC 2.0)
MCP Transport Layer (Streamable HTTP)
        ↓ (HTTP/2 or HTTP/1.1)
Aturan.org Server (https://mcp.aturan.org/mcp)
        ↓ (Internal API)
Legal Knowledge Database (Regulations, Pasal, etc)
```

### Endpoint
```
URL: https://mcp.aturan.org/mcp
Protocol: Streamable HTTP (not REST)
Method: POST (all requests)
Content-Type: application/json
```

### Authentication
```
Header: Authorization: Bearer <API_KEY>
Example: Authorization: Bearer atorg_sk_live_a1b2c3d4e5f6g7h8
```

---

## 3. Lima MCP Tools

### **Tool 1: `cari_peraturan_terkait`** (Regulation Discovery)

**Fungsi:** Mencari regulasi yang relevan dengan query semantik.

**Input:**
```json
{
  "query": "tanggung jawab vendor terhadap kerugian",
  "top_k": 40,
  "jurisdiction": "Indonesia"  // optional
}
```

**Constraints:**
- Query: 3-2000 karakter
- top_k: max 40 results
- Language: Indonesian atau English

**Output (Contoh):**
```json
{
  "success": true,
  "groups": [
    {
      "regulation_id": "uupk-1997",
      "title": "UU No. 8 Tahun 1997 tentang Perlindungan Konsumen",
      "type": "UU",
      "number": "8",
      "year": 1997,
      "status": "Aktif",
      "semantic_hit_pasals": [
        {
          "pasal": "27",
          "preview": "Pengusaha dilarang membatasi tanggung jawab atas...",
          "relevance": 0.95
        },
        {
          "pasal": "28",
          "preview": "Tanggung jawab atas jaminan kualitas...",
          "relevance": 0.89
        }
      ]
    },
    {
      "regulation_id": "kuh-perdata",
      "title": "KUH Perdata",
      "type": "Peraturan Umum",
      "semantic_hit_pasals": [
        {
          "pasal": "1365",
          "preview": "Tiap-tiap orang yang karena salahnya...",
          "relevance": 0.92
        }
      ]
    }
  ]
}
```

**Use Case:**
- Find related regulations for a clause
- Discover which laws apply to specific topic
- Support documentation/research

---

### **Tool 2: `cari_pasal_terkait`** (Norm/Article Discovery)

**Fungsi:** Mencari Pasal spesifik yang relevan dengan query.

**Input:**
```json
{
  "query": "pembatasan tanggung jawab vendor",
  "top_k": 10
}
```

**Output:**
```json
{
  "success": true,
  "pasals": [
    {
      "regulation_id": "uupk-1997",
      "regulation": "UU No. 8 Tahun 1997",
      "pasal": "27",
      "ayat": "1",
      "preview": "Pengusaha dilarang membatasi tanggung jawab...",
      "relevance": 0.97
    },
    {
      "regulation_id": "kuhjp-2023",
      "regulation": "KUH Jaminan Pihak Ketiga 2023",
      "pasal": "5",
      "ayat": "2",
      "preview": "Pembatasan tanggung jawab hanya berlaku jika...",
      "relevance": 0.94
    }
  ]
}
```

**Use Case:**
- Targeted search for specific articles
- Find applicable Pasal before reading full text
- Narrow down from broad regulations

---

### **Tool 3: `cari_judul_peraturan`** (Regulation Identity Resolution)

**Fungsi:** Validasi & resolve regulation identity menggunakan literal/full-text search.

**Input:**
```json
{
  "query": "UU No. 8 Tahun 1997 tentang Perlindungan Konsumen",
  "top_k": 5,
  "sort": "relevance"  // atau "year", "type"
}
```

**Output:**
```json
{
  "success": true,
  "regulations": [
    {
      "regulation_id": "uupk-1997",
      "title": "UU No. 8 Tahun 1997 tentang Perlindungan Konsumen",
      "type": "UU",
      "number": "8",
      "year": 1997,
      "status": "Aktif",
      "tanggal_berlaku": "1997-04-20",
      "exact_match": true  // ← Important!
    }
  ]
}
```

**Use Case:**
- Confirm regulation exists and get its regulation_id
- Resolve ambiguous regulation references
- Validate before reading Pasal

---

### **Tool 4: `baca_isi_pasal`** (Read Single Article)

**Fungsi:** Membaca bunyi lengkap satu Pasal. **WAJIB sebelum cite!**

**Input:**
```json
{
  "regulation_id": "uupk-1997",
  "pasal": "27",
  "ayat": null  // Optional: specific Ayat, null = all Ayat
}
```

**Pasal Format:**
- `"27"` → Pasal 27 (all Ayat)
- `"27A"` → Pasal 27A
- `"5"` → Pasal 5 (all Ayat)
- Format regex: `^[0-9]+[A-Z]{0,3}$`

**Output:**
```json
{
  "success": true,
  "data": {
    "regulation_id": "uupk-1997",
    "regulation": "UU No. 8 Tahun 1997",
    "pasal": "27",
    "full_text": "Pengusaha dilarang:\na. Membatasi tanggung jawab atas...\nb. Mengasingkan tanggung jawab atas...\nc. ...",
    "ayat_count": 3,
    "ayats": [
      {
        "ayat": "1",
        "text": "Pengusaha dilarang memaksa konsumen untuk..."
      },
      {
        "ayat": "2",
        "text": "Ketentuan sebagaimana dimaksud pada ayat (1)..."
      },
      {
        "ayat": "3",
        "text": "Pengusaha yang melanggar ketentuan..."
      }
    ]
  }
}
```

**Critical:** Ini adalah **bunyi norma actual**, bukan preview.

---

### **Tool 5: `baca_isi_pasal_batch`** (Read Multiple Articles - Optimized)

**Fungsi:** Membaca hingga 20 Pasal dalam 1 call (efficient).

**Input:**
```json
{
  "items": [
    {
      "regulation_id": "uupk-1997",
      "pasal": "27"
    },
    {
      "regulation_id": "uupk-1997",
      "pasal": "28"
    },
    {
      "regulation_id": "kuh-perdata",
      "pasal": "1365"
    }
  ]
  // Max 20 items per call
}
```

**Output:**
```json
{
  "success": true,
  "results": [
    {
      "ok": true,
      "data": {
        "regulation_id": "uupk-1997",
        "pasal": "27",
        "full_text": "..."
      }
    },
    {
      "ok": true,
      "data": {
        "regulation_id": "uupk-1997",
        "pasal": "28",
        "full_text": "..."
      }
    },
    {
      "ok": false,
      "error": "Pasal not found",
      "code": "PASAL_NOT_FOUND"
    }
  ]
}
```

**Key:** Per-item success/failure, hanya pakai yang `ok: true`.

---

## 4. 4-Phase DISCOVER → IDENTIFY → READ → ANALYZE Flow

### Complete Flow Diagram

```
Phase 1: DISCOVER
┌──────────────────────────────────────────┐
│ Input: Clause                            │
│ "Vendor tidak bertanggung jawab..."      │
└──────────────────┬───────────────────────┘
                   ↓
         Tool: cari_peraturan_terkait
                   ↓
┌──────────────────────────────────────────┐
│ Output: Candidates (preview)             │
│ ├─ UU 8/1997 Pasal 27 (0.95)              │
│ ├─ KUH Perdata Pasal 1365 (0.92)         │
│ └─ PP 1/2002 Pasal 5 (0.88)              │
└──────────────────┬───────────────────────┘
                   ↓
Phase 2: IDENTIFY
┌──────────────────────────────────────────┐
│ Validate regulation_id & status          │
│ ├─ Check all regulation_id valid         │
│ ├─ Check all status = "Aktif"            │
│ └─ No "Dicabut" regulations               │
└──────────────────┬───────────────────────┘
                   ↓
Phase 3: READ (CRITICAL - Read-Before-Cite)
┌──────────────────────────────────────────┐
│ Tool: baca_isi_pasal_batch               │
│ Input: regulation_id + pasal              │
│ ├─ [uupk-1997, Pasal 27]                 │
│ ├─ [kuh-perdata, Pasal 1365]             │
│ └─ [pp-1-2002, Pasal 5]                  │
└──────────────────┬───────────────────────┘
                   ↓
         Full text bunyi norma
         (NOT preview anymore!)
                   ↓
Phase 4: ANALYZE
┌──────────────────────────────────────────┐
│ LLM analyze dengan context:              │
│ ├─ Clause text                           │
│ ├─ Full bunyi Pasal (from Phase 3)       │
│ ├─ Retrieve chunks ranking               │
│ └─ Grounding guardrails                  │
└──────────────────┬───────────────────────┘
                   ↓
         Finding + Classification + Citation
```

---

## 5. Teknis Pemanggilan (Implementation Details)

### Transport Layer: Streamable HTTP

```python
import httpx
import json

class MCP_Client:
    def __init__(self, endpoint: str, api_key: str):
        self.endpoint = endpoint
        self.api_key = api_key
        self.client = httpx.Client(timeout=30.0)
    
    def call(self, method: str, params: dict) -> dict:
        """Call MCP tool via JSON-RPC 2.0"""
        payload = {
            "jsonrpc": "2.0",
            "id": uuid4().hex,
            "method": method,
            "params": params
        }
        
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        
        response = self.client.post(
            self.endpoint,
            json=payload,
            headers=headers,
            timeout=30.0
        )
        
        # Handle error
        if response.status_code != 200:
            raise MCPError(f"HTTP {response.status_code}")
        
        result = response.json()
        
        # Check JSON-RPC error
        if "error" in result:
            raise MCPError(result["error"]["message"])
        
        return result["result"]
```

### Real Call Example

```python
# 1. DISCOVER: Find related regulations
discovery_result = mcp.call(
    "cari_peraturan_terkait",
    {
        "query": "pembatasan tanggung jawab vendor",
        "top_k": 40
    }
)
# → Returns: groups[] with regulations + preview Pasal

# 2. IDENTIFY: Extract regulation_id & pasal
pasal_items = []
for group in discovery_result["groups"]:
    for hit in group["semantic_hit_pasals"]:
        pasal_items.append({
            "regulation_id": group["regulation_id"],
            "pasal": hit["pasal"]
        })

# 3. READ: Get full text (batch read for efficiency)
read_result = mcp.call(
    "baca_isi_pasal_batch",
    {"items": pasal_items[:20]}  # Max 20
)
# → Returns: per-item results with full_text

# 4. ANALYZE: Pass to LLM
context_chunks = []
for item in read_result["results"]:
    if item["ok"]:
        context_chunks.append({
            "regulation": item["data"]["regulation"],
            "pasal": item["data"]["pasal"],
            "text": item["data"]["full_text"]
        })

finding = llm.analyze(
    clause=clause_text,
    context=context_chunks,
    # ... other params
)
```

---

## 6. Rate Limiting & Reliability

### Rate Limits
- **1 call per second** per API key (scheduler-based)
- One batch call = 1 slot (even if 20 items)
- If you send 2 calls/sec → 2nd call queued/delayed

### Timeout
- **30 seconds** per call (default)
- If no response in 30s → timeout error
- Retry logic: up to 3 times

### Error Handling

```python
def call_with_retry(mcp, method, params, max_retries=3):
    for attempt in range(max_retries):
        try:
            return mcp.call(method, params)
        except MCPError as e:
            if e.is_retryable():  # Network, timeout
                if attempt < max_retries - 1:
                    time.sleep(2 ** attempt)  # Exponential backoff
                    continue
            elif e.is_unretryable():  # Invalid params
                raise
            raise
    
    # All retries failed: fallback
    return None  # Use local Knowledge_Base instead
```

### Fallback Strategy
```
IF MCP_call fails (after 3 retries):
   ├─ Log failure to Audit_Log
   ├─ Continue analysis using local Knowledge_Base
   ├─ Mark Finding as "No external grounding"
   └─ Set citation status as "Unverified"
   
Result: No fatal error, graceful degradation
```

---

## 7. Data Flow: Clause → MCP → Knowledge_Base → Finding

### End-to-End Data Flow

```
┌────────────────────────────┐
│ Clause from Contract       │
│ "Vendor liability capped"  │
└────────────────┬───────────┘
                 ↓
         Analysis_Engine.evaluateClause()
                 ↓
    ┌──────────────────────────┐
    │ Phase 1: DISCOVER        │
    │ cari_peraturan_terkait   │
    │ Query: "liability capped"│
    └────────────┬─────────────┘
                 ↓
         ┌─────────────────────────────┐
         │ MCP Response (Groups)       │
         │ ├─ UU 8/1997 (reg_id: X)   │
         │ ├─ KUH Perdata (reg_id: Y) │
         │ └─ ... 38 more             │
         └────────────┬────────────────┘
                      ↓
         ┌──────────────────────────┐
         │ Phase 2: IDENTIFY        │
         │ Extract regulation_id    │
         └────────────┬─────────────┘
                      ↓
         ┌──────────────────────────┐
         │ Phase 3: READ            │
         │ baca_isi_pasal_batch     │
         │ Input: 20 (pasal, reg_id)│
         └────────────┬─────────────┘
                      ↓
         ┌──────────────────────────┐
         │ MCP Response (Full text) │
         │ ├─ Pasal 27 full text    │
         │ ├─ Pasal 1365 full text  │
         │ └─ ... per item results  │
         └────────────┬─────────────┘
                      ↓
         ┌──────────────────────────┐
         │ Retrieved Chunks         │
         │ (Store in Knowledge_Base)│
         └────────────┬─────────────┘
                      ↓
         ┌──────────────────────────┐
         │ Phase 4: ANALYZE         │
         │ LLM.analyze(             │
         │   clause=clause_text,    │
         │   context=chunks         │
         │ )                        │
         └────────────┬─────────────┘
                      ↓
    ┌────────────────────────────────┐
    │ Finding                        │
    │ ├─ Classification: RED_FLAG    │
    │ ├─ Citation: UU 8/1997 Ps 27  │
    │ ├─ Reasoning: ...              │
    │ └─ Redline: ...                │
    └────────────────────────────────┘
```

---

## 8. Key Security & Best Practices

### API Key Management
```
❌ WRONG:
  - Hardcode in source code
  - Log to stdout/files
  - Send in URL params
  - Commit to git

✓ RIGHT:
  - Store in Secrets Manager / .env
  - Only in HTTP Authorization header
  - Rotate quarterly
  - Monitor usage
```

### No Fabrication Rule
```
IF regulation_id from MCP is invalid or missing
  ├─ DO NOT guess or fabricate regulation_id
  ├─ DO NOT infer from partial data
  └─ MUST re-query MCP to find valid regulation_id

Result: No hallucinated regulations
```

### Read-Before-Cite Discipline
```
✓ CORRECT:
  1. Discover regulation (get preview)
  2. Read full Pasal via baca_isi_pasal
  3. Use full_text for analysis
  4. Cite exact Pasal + Ayat

❌ WRONG:
  1. Discover regulation (get preview)
  2. Cite based on preview (VIOLATES Requirement 3.4)
```

---

## 9. Configuration & Setup

### Environment Variables
```bash
# .env
LLM_LEGAL_KNOWLEDGE_API_ENDPOINT=https://mcp.aturan.org/mcp
LLM_LEGAL_KNOWLEDGE_API_KEY=atorg_sk_live_xxxxx
LLM_LEGAL_KNOWLEDGE_API_RATE_LIMIT_PER_SEC=1.0
LLM_LEGAL_KNOWLEDGE_API_TIMEOUT_SECONDS=30
LLM_MCP_READ_CACHE_TTL_HOURS=720  # 30 days cache
```

### Initialize MCP Client
```python
# backend/app/services/mcp_client.py
from app.config import settings

mcp_client = MCPClient(
    endpoint=settings.LLM_LEGAL_KNOWLEDGE_API_ENDPOINT,
    api_key=settings.LLM_LEGAL_KNOWLEDGE_API_KEY,
    rate_limit=settings.LLM_LEGAL_KNOWLEDGE_API_RATE_LIMIT_PER_SEC,
    timeout=settings.LLM_LEGAL_KNOWLEDGE_API_TIMEOUT_SECONDS,
    cache_ttl_hours=settings.LLM_MCP_READ_CACHE_TTL_HOURS
)
```

---

## 10. Monitoring & Logging

### Metrics to Track
```
1. MCP Call Count (per hour)
2. Response Latency (p50, p95, p99)
3. Error Rate (by error type)
4. Cache Hit Rate (local cache vs live MCP)
5. Cost (API calls × pricing)
```

### Logging Example
```python
audit_log.record(
    event_type="MCP_CALL",
    timestamp=now(),
    endpoint=settings.LLM_LEGAL_KNOWLEDGE_API_ENDPOINT,
    tools_used=["cari_peraturan_terkait", "baca_isi_pasal_batch"],
    documents_new=5,
    documents_updated=2,
    documents_skipped=3,
    failures=0,
    # API Key NOT logged here
)
```

---

## Kesimpulannya

**MCP Aturan.org adalah critical component** untuk:
- ✓ Keeping knowledge base current
- ✓ Ensuring legal accuracy
- ✓ Supporting read-before-cite discipline
- ✓ Providing authoritative sources

**4-Phase flow (DISCOVER → IDENTIFY → READ → ANALYZE)** ensures:
- No fabrication (every regulation verified)
- No stale knowledge (always live data)
- Traceable citations (exact Pasal + Ayat)
- Defensible decisions (backed by official regulations)

---

**Dokumen ini dibuat:** November 4, 2026  
**Format:** Markdown Technical Documentation  
**Audience:** Backend developers, architects  
**Versi:** 1.0
