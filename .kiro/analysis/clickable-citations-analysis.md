# Technical Analysis: Making Citations Clickable

## Overview

This document provides a detailed technical analysis of the current citation implementation in the Legal Document Review application and outlines the changes needed to make citations clickable, following the File Ref pattern used in the Knowledge Repository (KnowledgeView.vue).

---

## 1. Current Backend Citation Model

### 1.1 Citation Model (backend/app/models/citation.py)

**Current Fields:**
- `citation_id` (UUID, primary key)
- `source_record_type` (enum: "regulation_document" | "legal_article") — determines which KB table the citation references
- `source_record_id` (UUID) — the ID of the Regulation_Document or Legal_Article
- `jenis_peraturan` (str) — regulation type (e.g., "UU", "PP", "PerMen")
- `nomor` (str) — regulation number
- `tahun` (int) — year
- `pasal` (str) — article/section number
- `ayat` (str | null) — sub-article number
- `status_flag` (str | null) — optional status marker (Diubah/Dicabut)
- `finding_id` (UUID, FK to Finding)
- `redline_id` (UUID | null, FK to Redline)

**Key Finding:** The Citation model has `source_record_type` and `source_record_id`, which allow us to look up the source Regulation_Document or Legal_Article record. However, **this link is not currently followed** to retrieve the `file_ref` field.

### 1.2 Knowledge Base Records (Have file_ref)

**RegulationDocument** (backend/app/models/regulation_document.py):
- `file_ref: str` — object storage reference (URL or file path)
- This can be either:
  - External URL (starts with `http://` or `https://`)
  - File path/identifier for local file download

**LegalArticle** (backend/app/models/legal_article.py):
- `file_ref: str` — same pattern as RegulationDocument

---

## 2. Frontend Citation Display

### 2.1 Current CitationView Interface (frontend/src/lib/api.ts)

```typescript
export interface CitationView {
  citation_id: string;
  jenis_peraturan: string;
  nomor: string;
  tahun: number;
  pasal: string;
  ayat?: string | null;
  status_flag?: string | null;
  // ❌ NO file_ref or source_record_id currently
}
```

**Current Rendering** (frontend/src/components/SideBySideReview.vue):
```typescript
function formatCitation(c: CitationView): string {
  const basePart = `${c.jenis_peraturan} No. ${c.nomor} Tahun ${c.tahun} ${c.pasal}`;
  const withAyat = c.ayat ? `${basePart} ${c.ayat}` : basePart;
  return c.status_flag ? `${withAyat} [${c.status_flag}]` : withAyat;
}
```

```vue
<ul class="citation-list" v-if="row.finding.citations.length">
  <li v-for="c in row.finding.citations" :key="c.citation_id">
    {{ formatCitation(c) }}
  </li>
</ul>
```

**Current Result:** Plain text, no clickable functionality.

### 2.2 File Ref Pattern in KnowledgeView (frontend/src/views/KnowledgeView.vue)

**Pattern for External URLs:**
```vue
<a v-if="data.file_ref && (data.file_ref.startsWith('http://') || data.file_ref.startsWith('https://'))"
  :href="data.file_ref" 
  target="_blank" 
  rel="noopener noreferrer"
  style="color: #0066cc; text-decoration: none; display: inline-flex; align-items: center; justify-content: center"
>
  <i class="pi pi-external-link" style="font-size: 1rem"></i>
</a>
```

**Pattern for Local Files (Download):**
```vue
<Button
  v-else-if="data.file_ref"
  icon="pi pi-download"
  text
  rounded
  title="Download file"
  @click="downloadFile('regulation', data.regulation_id)"
/>
```

**Pattern for Missing file_ref:**
```vue
<span v-else style="color: #999; display: inline-flex; align-items: center; justify-content: center">
  <i class="pi pi-file" style="font-size: 1rem"></i>
</span>
```

**Key Methods:**
```typescript
async function downloadFile(type: "regulation" | "article", id: string) {
  try {
    const { blob, filename } =
      type === "regulation"
        ? await downloadRegulationFile(id)
        : await downloadArticleFile(id);
    downloadBlob(blob, filename);
  } catch (err) {
    monitoringError.value = errMsg(err);
  }
}
```

**API Calls Used:**
- `downloadRegulationFile(id)` → returns `{blob, filename}`
- `downloadArticleFile(id)` → returns `{blob, filename}`
- Defined in `frontend/src/lib/api.ts`

---

## 3. Data Flow Analysis

### 3.1 Current Flow (without clickable citations)

```
Database (Citation record)
  ├── citation_id
  ├── jenis_peraturan, nomor, tahun, pasal, ayat, status_flag
  ├── source_record_type ("regulation_document" | "legal_article")
  └── source_record_id (UUID)
           ↓
Backend (review_service.py → _citation_view function)
  └── Creates CitationView
      ├── citation_id
      ├── jenis_peraturan, nomor, tahun, pasal, ayat, status_flag
      └── ❌ source_record_id NOT included
           ↓
JSON Response (GET /contracts/{id}/review)
  └── CitationView (without source record info)
       ↓
Frontend
  └── Renders plain text citation
```

### 3.2 Required Flow (with clickable citations)

```
Database (Citation + Source Record)
  ├── Citation:
  │   ├── citation_id
  │   ├── jenis_peraturan, nomor, tahun, pasal, ayat, status_flag
  │   ├── source_record_type ("regulation_document" | "legal_article")
  │   └── source_record_id (UUID)
  │
  └── Regulation_Document or Legal_Article:
      └── file_ref (URL or file path)
           ↓
Backend (review_service.py → _citation_view function)
  └── Creates CitationView
      ├── citation_id
      ├── jenis_peraturan, nomor, tahun, pasal, ayat, status_flag
      ├── source_record_type ✅ NEW
      ├── source_record_id ✅ NEW
      └── file_ref ✅ NEW (resolved from KB record)
           ↓
JSON Response (GET /contracts/{id}/review)
  └── CitationView with source info
       ↓
Frontend
  └── Renders citation as clickable link/download button
```

---

## 4. Backend Changes Required

### 4.1 Update CitationView Dataclass

**File:** `backend/app/services/review_service.py`

**Current:**
```python
@dataclass(frozen=True, slots=True)
class CitationView:
    """One Citation as shown in the review (Kebutuhan 16.3)."""

    citation_id: uuid.UUID
    jenis_peraturan: str
    nomor: str
    tahun: int
    pasal: str
    ayat: str | None = None
    status_flag: str | None = None
```

**Required Changes:**
Add three new fields to make the citation linkable:
```python
@dataclass(frozen=True, slots=True)
class CitationView:
    """One Citation as shown in the review (Kebutuhan 16.3)."""

    citation_id: uuid.UUID
    jenis_peraturan: str
    nomor: str
    tahun: int
    pasal: str
    ayat: str | None = None
    status_flag: str | None = None
    source_record_type: str  # ✅ NEW: "regulation_document" | "legal_article"
    source_record_id: uuid.UUID  # ✅ NEW: UUID of the KB record
    file_ref: str | None = None  # ✅ NEW: URL or file path from KB record
```

### 4.2 Update _citation_view Helper Function

**File:** `backend/app/services/review_service.py`

**Current Implementation:**
```python
def _citation_view(citation: Citation) -> CitationView:
    return CitationView(
        citation_id=citation.id,
        jenis_peraturan=citation.jenis_peraturan,
        nomor=citation.nomor,
        tahun=citation.tahun,
        pasal=citation.pasal,
        ayat=citation.ayat,
        status_flag=citation.status_flag,
    )
```

**Required Changes:**
Resolve the source record and retrieve its `file_ref`:
```python
def _citation_view(citation: Citation, db: Session) -> CitationView:
    """Convert Citation ORM to CitationView, resolving file_ref from source record."""
    
    file_ref: str | None = None
    
    # Resolve the source record to get file_ref
    if citation.source_record_type == "regulation_document":
        source_record = db.query(RegulationDocument).filter(
            RegulationDocument.id == citation.source_record_id
        ).first()
        if source_record:
            file_ref = source_record.file_ref
    elif citation.source_record_type == "legal_article":
        source_record = db.query(LegalArticle).filter(
            LegalArticle.id == citation.source_record_id
        ).first()
        if source_record:
            file_ref = source_record.file_ref
    
    return CitationView(
        citation_id=citation.id,
        jenis_peraturan=citation.jenis_peraturan,
        nomor=citation.nomor,
        tahun=citation.tahun,
        pasal=citation.pasal,
        ayat=citation.ayat,
        status_flag=citation.status_flag,
        source_record_type=citation.source_record_type,  # ✅ NEW
        source_record_id=citation.source_record_id,      # ✅ NEW
        file_ref=file_ref,                               # ✅ NEW
    )
```

**Important:** This function is called from multiple places:
- `_finding_view()` — creates FindingView with citations
- `_redline_view()` — creates RedlineView with citations

All calls must pass the `db` parameter.

### 4.3 Import Statements

Add these imports to `backend/app/services/review_service.py`:
```python
from app.models.regulation_document import RegulationDocument
from app.models.legal_article import LegalArticle
```

---

## 5. Frontend Changes Required

### 5.1 Update CitationView TypeScript Interface

**File:** `frontend/src/lib/api.ts`

**Current:**
```typescript
export interface CitationView {
  citation_id: string;
  jenis_peraturan: string;
  nomor: string;
  tahun: number;
  pasal: string;
  ayat?: string | null;
  status_flag?: string | null;
}
```

**Required:**
```typescript
export interface CitationView {
  citation_id: string;
  jenis_peraturan: string;
  nomor: string;
  tahun: number;
  pasal: string;
  ayat?: string | null;
  status_flag?: string | null;
  source_record_type?: string;  // ✅ NEW: "regulation_document" | "legal_article"
  source_record_id?: string;    // ✅ NEW: UUID as string
  file_ref?: string | null;     // ✅ NEW: URL or file path
}
```

### 5.2 Create Citation Rendering Component

**File:** `frontend/src/components/CitationLink.vue` (NEW)

A reusable component that renders a single citation with appropriate link/download interaction:

```vue
<script setup lang="ts">
import type { CitationView } from "@/lib/api";
import { downloadRegulationFile, downloadArticleFile } from "@/lib/api";

defineProps<{
  citation: CitationView;
}>();

async function handleDownload() {
  const { blob, filename } = 
    citation.source_record_type === "regulation_document"
      ? await downloadRegulationFile(citation.source_record_id!)
      : await downloadArticleFile(citation.source_record_id!);
  // downloadBlob helper from lib/errors
}

function getCitationText(): string {
  const basePart = `${citation.jenis_peraturan} No. ${citation.nomor} Tahun ${citation.tahun} ${citation.pasal}`;
  const withAyat = citation.ayat ? `${basePart} ${citation.ayat}` : basePart;
  return citation.status_flag ? `${withAyat} [${citation.status_flag}]` : withAyat;
}

function isExternalUrl(): boolean {
  return !!(citation.file_ref && (
    citation.file_ref.startsWith('http://') || 
    citation.file_ref.startsWith('https://')
  ));
}
</script>

<template>
  <span>
    <!-- External URL: use link icon -->
    <a v-if="isExternalUrl()"
      :href="citation.file_ref" 
      target="_blank" 
      rel="noopener noreferrer"
      style="color: #0066cc; text-decoration: none; cursor: pointer; display: inline-flex; align-items: center; gap: 0.3rem"
      :title="`Open: ${getCitationText()}`"
    >
      {{ getCitationText() }}
      <i class="pi pi-external-link" style="font-size: 0.9rem"></i>
    </a>
    
    <!-- Local file: use download button (icon after text) -->
    <span v-else-if="citation.file_ref" 
      style="display: inline-flex; align-items: center; gap: 0.3rem; cursor: pointer"
      :title="`Download: ${getCitationText()}`"
    >
      {{ getCitationText() }}
      <button
        icon="pi pi-download"
        class="citation-download-btn"
        aria-label="Download file"
        @click="handleDownload"
      />
    </span>
    
    <!-- No file_ref: plain text -->
    <span v-else>
      {{ getCitationText() }}
    </span>
  </span>
</template>

<style scoped>
.citation-download-btn {
  background: none;
  border: none;
  cursor: pointer;
  color: #0066cc;
  padding: 0;
  display: inline-flex;
  align-items: center;
  font-size: 0.9rem;
}

.citation-download-btn:hover {
  opacity: 0.7;
}
</style>
```

### 5.3 Update SideBySideReview.vue

**File:** `frontend/src/components/SideBySideReview.vue`

**Changes:**
1. Remove or simplify the `formatCitation` function (now in CitationLink component)
2. Import and use the CitationLink component
3. Update citation list rendering

```vue
<script setup lang="ts">
import CitationLink from "./CitationLink.vue";
// ... other imports ...
</script>

<template>
  <!-- In the findings section -->
  <ul v-if="row.finding.citations.length" class="citation-list" data-testid="citation-list">
    <li v-for="c in row.finding.citations" :key="c.citation_id" style="font-size: 0.85rem">
      <CitationLink :citation="c" />
    </li>
  </ul>

  <!-- In the redlines section -->
  <ul v-if="rl.citations.length" class="citation-list" data-testid="citation-list">
    <li v-for="c in rl.citations" :key="c.citation_id" style="font-size: 0.85rem">
      <CitationLink :citation="c" />
    </li>
  </ul>
</template>
```

### 5.4 Error Handling

Add error handling in CitationLink for download failures:

```typescript
import { errMsg } from "@/lib/errors";

async function handleDownload() {
  try {
    const { blob, filename } = 
      citation.source_record_type === "regulation_document"
        ? await downloadRegulationFile(citation.source_record_id!)
        : await downloadArticleFile(citation.source_record_id!);
    downloadBlob(blob, filename);
  } catch (err) {
    console.error("Failed to download citation file:", err);
    // Could emit error event to parent or show toast notification
  }
}
```

---

## 6. API Response Changes

### 6.1 Backend Response Structure

The GET `/contracts/{id}/review` endpoint will now return citations with the new fields:

**Before:**
```json
{
  "citations": [
    {
      "citation_id": "uuid-1",
      "jenis_peraturan": "UU",
      "nomor": "8",
      "tahun": 1997,
      "pasal": "1",
      "ayat": null,
      "status_flag": null
    }
  ]
}
```

**After:**
```json
{
  "citations": [
    {
      "citation_id": "uuid-1",
      "jenis_peraturan": "UU",
      "nomor": "8",
      "tahun": 1997,
      "pasal": "1",
      "ayat": null,
      "status_flag": null,
      "source_record_type": "regulation_document",
      "source_record_id": "uuid-2",
      "file_ref": "https://example.com/uu-8-1997.pdf"
    }
  ]
}
```

---

## 7. Database Considerations

### 7.1 No Schema Changes Required

The Citation table already has:
- `source_record_type`
- `source_record_id`

The Regulation_Document and Legal_Article tables already have:
- `file_ref`

**No migration needed** — only application logic changes to surface these fields.

### 7.2 Query Performance

The `_citation_view` function will perform additional lookups (1 query per citation to resolve source record). For documents with many citations, this could result in N+1 queries.

**Optimization (optional for later):**
- Use SQLAlchemy eager loading with `selectinload()` or `joinedload()` when fetching Citations
- Or batch-load all source records at once and cache in memory

For now, this is acceptable as:
- Most findings have 1-3 citations
- These queries are cached at the database level
- Future optimization can use batch loading pattern

---

## 8. Implementation Sequence

### Phase 1: Backend
1. Update `CitationView` dataclass to add 3 new fields
2. Update `_citation_view()` function to resolve `file_ref` from source records
3. Verify database queries and handle edge cases (missing source records)

### Phase 2: Frontend Types
1. Update `CitationView` TypeScript interface in `api.ts`

### Phase 3: Frontend UI
1. Create `CitationLink.vue` component
2. Update `SideBySideReview.vue` to use CitationLink
3. Test link/download functionality

### Phase 4: Testing & Verification
1. Unit test the backend query logic
2. Integration test the full flow (Citation → Review → Link/Download)
3. Manual testing in browser

---

## 9. Edge Cases & Error Handling

### 9.1 Missing Source Records

If a Citation references a source_record_id that no longer exists:
- `file_ref` will be `null`
- Frontend displays plain text citation (no link)
- This is graceful degradation

### 9.2 Null/Empty file_ref

Some KB records might not have file_ref set:
- Frontend displays plain text (no link)
- No error, just no action available

### 9.3 Invalid URLs

If file_ref contains invalid URL syntax:
- Frontend link click will likely fail silently (browser behavior)
- Could add URL validation in frontend for better UX

### 9.4 Download Failures

Network errors or missing files on storage:
- Caught by try/catch in CitationLink
- Logged to console
- Could be extended to show user-facing error notification

---

## 10. Summary of Changes

| Component | File | Change | Impact |
|-----------|------|--------|--------|
| Backend Model | `backend/app/services/review_service.py` | Add 3 fields to CitationView dataclass | DB queries still efficient |
| Backend Logic | `backend/app/services/review_service.py` | Resolve source_record_id to get file_ref in _citation_view() | +1 DB lookup per citation |
| Backend Imports | `backend/app/services/review_service.py` | Add RegulationDocument and LegalArticle imports | No breaking changes |
| Frontend Types | `frontend/src/lib/api.ts` | Add 3 optional fields to CitationView interface | Backward compatible |
| Frontend Component | `frontend/src/components/CitationLink.vue` | NEW component for rendering clickable citations | Follows File Ref pattern |
| Frontend View | `frontend/src/components/SideBySideReview.vue` | Use CitationLink component, remove formatCitation | Cleaner code |

---

## 11. Reference Implementation Pattern

The implementation follows the exact same pattern used in KnowledgeView.vue for File Ref:

1. **Check if URL is external** → render as `<a>` with `pi-external-link` icon
2. **Check if file_ref exists** → render as download button with `pi-download` icon
3. **Fallback** → render as plain text or disabled file icon

This consistency ensures a familiar UX across the application.

---

## 12. No User-Visible Behavior Changes

- Current approved documents remain unchanged
- Citation text remains identical
- Only adds clickability, no deletions or modifications
- Graceful degradation if file_ref is missing
- Download functionality mirrors Knowledge Repository UI

