# Design: Making Citations Clickable in Review Page

**Version:** 1.0  
**Date:** 2025  
**Status:** Ready for Implementation  
**Scope:** Legal Document Review — Make citations clickable links/downloads  

---

## Overview

This design extends the citation display in the Review page (SideBySideReview.vue) to make citations clickable, following the File Ref pattern already implemented in the Knowledge Repository. Citations will resolve to their source regulation documents or legal articles and provide two interaction modes: external URLs open in a new tab with an external-link icon, while local file references show a download button. The implementation requires minimal backend changes (surfacing existing fields already in the database) and a new reusable frontend component that mirrors the Knowledge Repository's UX patterns.

---

## Problem Statement

Currently, citations in the Review page are displayed as plain text with no interactivity. Users cannot directly navigate to cited regulations or articles. The Knowledge Repository already implements a File Ref pattern for regulations that handles both external URLs and downloadable files. We need to:

1. Surface the `file_ref` from source regulation/article records through the API
2. Add source record identifiers to CitationView so the frontend can fetch files
3. Create a reusable citation link component that renders clickable citations following the Knowledge Repository pattern
4. Ensure visual indicators (icons, colors) distinguish clickable from plain-text citations
5. Handle both external URL and file download scenarios with proper security and error handling

---

## Data Model Alignment

### Backend Citation Model

The Citation record already contains the linkage we need:
- `source_record_type`: enum ("regulation_document" | "legal_article") — identifies which KB table
- `source_record_id`: UUID — the ID of that record

Both Regulation_Document and Legal_Article models have:
- `file_ref`: str — either an external URL or file path/identifier for local downloads

**Current Gap:** The CitationView dataclass (returned by the review endpoint) does not include these fields. They must be added.

### Database Schema

No migration required. All necessary fields already exist:
- `citation.source_record_type` and `citation.source_record_id` (already in Citation table)
- `regulation_document.file_ref` and `legal_article.file_ref` (already in their tables)

This is a pure application-layer change to surface and use existing data.

---

## Architecture Decisions

### 1. Field Resolution Strategy: Backend vs. Frontend

**Decision:** Resolve `file_ref` in the backend during CitationView creation.

**Reasoning:**
- Avoids N+1 queries on the frontend (would require individual fetch calls per citation)
- Keeps citation data self-contained in the API response
- Simpler frontend logic: render based on local data, no additional async calls
- Cost: +1 DB lookup per citation at backend (acceptable for typical 1-3 citations per finding)

**Alternative Considered:** Frontend fetches source record when citation is clicked. This adds latency and complexity but avoids the N+1 backend query. Rejected because most findings have few citations, backend query cost is minimal, and self-contained data is cleaner for a read-only scenario.

### 2. Link vs. Download Rendering

**Decision:** Use URL protocol detection (`http://` or `https://` prefix) to distinguish rendering modes.

**Rendering:**
- **External URL:** `<a href>` with external-link icon (pi-external-link)
- **Local file:** Inline text with download button (pi-download icon)
- **No file_ref:** Plain text (graceful fallback)

**Reasoning:**
- Matches Knowledge Repository's existing File Ref pattern exactly
- Intuitive: external links open in new tab, files download locally
- Icon consistency signals interaction mode to users
- No schema change needed; protocol is embedded in file_ref value

### 3. Component Architecture

**Decision:** Create a single-responsibility CitationLink component and consume it in SideBySideReview.

**CitationLink Component Responsibilities:**
- Format citation text (gathering from multiple fields: jenis_peraturan, nomor, tahun, pasal, ayat, status_flag)
- Detect URL vs. local file based on file_ref protocol
- Render appropriate UI (link, download button, or plain text)
- Handle download interaction and errors

**Reasoning:**
- Isolates citation rendering logic, making SideBySideReview simpler
- Reusable: could be used in other parts of the app that display citations
- Easier to test and modify appearance
- Follows Vue composition best practice

### 4. Error Handling Strategy

**Download Failures (network, file not found, permission):**
- Caught in try/catch within CitationLink
- Logged to console for debugging
- Could be extended to emit error event to parent or show toast notification
- Does not break the UI; citation remains displayed with download button

**Missing Source Records:**
- `file_ref` resolves to `null`
- Citation renders as plain text (no link)
- Graceful degradation; user still sees citation text

**Invalid URLs:**
- Relying on browser behavior (fails silently or shows error)
- Could add URL validation in CitationLink for stricter UX (future enhancement)

---

## Implementation Plan

### Phase 1: Backend Citation View Update

**File:** `backend/app/services/review_service.py`

**Changes:**

1. **Extend CitationView dataclass** with three new fields:
   ```python
   @dataclass(frozen=True, slots=True)
   class CitationView:
       citation_id: uuid.UUID
       jenis_peraturan: str
       nomor: str
       tahun: int
       pasal: str
       ayat: str | None = None
       status_flag: str | None = None
       source_record_type: str  # ✅ NEW
       source_record_id: uuid.UUID  # ✅ NEW
       file_ref: str | None = None  # ✅ NEW
   ```

2. **Update `_citation_view()` function** to resolve source records:
   ```python
   def _citation_view(citation: Citation, db: Session) -> CitationView:
       file_ref: str | None = None
       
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
           source_record_type=citation.source_record_type,
           source_record_id=citation.source_record_id,
           file_ref=file_ref,
       )
   ```

3. **Add imports:**
   ```python
   from app.models.regulation_document import RegulationDocument
   from app.models.legal_article import LegalArticle
   ```

4. **Update all callers** of `_citation_view()` to pass `db` parameter:
   - Called from `_finding_view()` 
   - Called from `_redline_view()`
   - Both already have access to `db` session

**Test:** Verify GET `/contracts/{id}/review` returns citations with new fields populated.

---

### Phase 2: Frontend Type Update

**File:** `frontend/src/lib/api.ts`

**Changes:** Extend CitationView interface with three optional fields (backward compatible):

```typescript
export interface CitationView {
  citation_id: string;
  jenis_peraturan: string;
  nomor: string;
  tahun: number;
  pasal: string;
  ayat?: string | null;
  status_flag?: string | null;
  source_record_type?: string;  // ✅ NEW
  source_record_id?: string;    // ✅ NEW
  file_ref?: string | null;     // ✅ NEW
}
```

**Test:** TypeScript compilation succeeds with new fields in API responses.

---

### Phase 3: Frontend CitationLink Component

**File:** `frontend/src/components/CitationLink.vue` (NEW)

This component encapsulates all citation rendering and interaction logic:

```vue
<script setup lang="ts">
import { ref } from "vue";
import type { CitationView } from "@/lib/api";
import { downloadRegulationFile, downloadArticleFile } from "@/lib/api";

const props = defineProps<{
  citation: CitationView;
}>();

const isDownloading = ref(false);

function getCitationText(): string {
  const basePart = `${props.citation.jenis_peraturan} No. ${props.citation.nomor} Tahun ${props.citation.tahun} ${props.citation.pasal}`;
  const withAyat = props.citation.ayat ? `${basePart} ${props.citation.ayat}` : basePart;
  return props.citation.status_flag ? `${withAyat} [${props.citation.status_flag}]` : withAyat;
}

function isExternalUrl(): boolean {
  return !!(props.citation.file_ref && (
    props.citation.file_ref.startsWith("http://") || 
    props.citation.file_ref.startsWith("https://")
  ));
}

async function handleDownload() {
  if (!props.citation.source_record_id) return;
  
  isDownloading.value = true;
  try {
    const { blob, filename } = 
      props.citation.source_record_type === "regulation_document"
        ? await downloadRegulationFile(props.citation.source_record_id)
        : await downloadArticleFile(props.citation.source_record_id);
    downloadBlob(blob, filename);
  } catch (err) {
    console.error("Failed to download citation file:", err);
  } finally {
    isDownloading.value = false;
  }
}

// Helper to download blob
function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
}
</script>

<template>
  <!-- External URL: render as clickable link with external-link icon -->
  <a v-if="isExternalUrl()"
    :href="props.citation.file_ref" 
    target="_blank" 
    rel="noopener noreferrer"
    class="citation-link"
    :title="`Open: ${getCitationText()}`"
  >
    {{ getCitationText() }}
    <i class="pi pi-external-link citation-icon"></i>
  </a>
  
  <!-- Local file: render text with download icon/button -->
  <span v-else-if="props.citation.file_ref" class="citation-with-download">
    {{ getCitationText() }}
    <button
      class="download-icon-btn"
      :aria-label="`Download ${getCitationText()}`"
      :title="`Download: ${getCitationText()}`"
      :disabled="isDownloading"
      @click="handleDownload"
    >
      <i :class="['pi', isDownloading ? 'pi-spin pi-spinner' : 'pi-download']"></i>
    </button>
  </span>
  
  <!-- No file_ref: render as plain text -->
  <span v-else class="citation-plain">
    {{ getCitationText() }}
  </span>
</template>

<style scoped>
.citation-link {
  color: #0066cc;
  text-decoration: none;
  cursor: pointer;
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  transition: opacity 0.2s;
}

.citation-link:hover {
  opacity: 0.8;
  text-decoration: underline;
}

.citation-icon {
  font-size: 0.85rem;
  opacity: 0.8;
}

.citation-with-download {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
}

.download-icon-btn {
  background: none;
  border: none;
  cursor: pointer;
  color: #0066cc;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 0.85rem;
  transition: opacity 0.2s;
  margin-left: 0.2rem;
}

.download-icon-btn:hover:not(:disabled) {
  opacity: 0.8;
}

.download-icon-btn:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

.citation-plain {
  color: #333;
}
</style>
```

**Key Details:**
- Uses `isExternalUrl()` to detect URL vs. file based on `file_ref` protocol
- Download action calls backend APIs (`downloadRegulationFile` or `downloadArticleFile`)
- Loading state while downloading (spinner icon replaces download icon)
- Graceful fallback to plain text if no file_ref
- Accessibility: aria-labels on interactive elements, proper button semantics

**Test:**
- Verify external URLs render as links
- Verify file references show download button
- Verify missing file_ref falls back to plain text
- Manual test: clicking external link opens in new tab
- Manual test: clicking download button downloads file

---

### Phase 4: Update SideBySideReview Component

**File:** `frontend/src/components/SideBySideReview.vue`

**Changes:**

1. **Import CitationLink component:**
   ```vue
   <script setup lang="ts">
   import CitationLink from "./CitationLink.vue";
   // ... other imports
   </script>
   ```

2. **Remove or simplify `formatCitation()` function** (no longer needed; logic moved to CitationLink)

3. **Update citation list rendering** (in findings section):
   ```vue
   <ul v-if="row.finding.citations.length" class="citation-list" data-testid="citation-list">
     <li v-for="c in row.finding.citations" :key="c.citation_id" class="citation-item">
       <CitationLink :citation="c" />
     </li>
   </ul>
   ```

4. **Update citation list rendering** (in redlines section):
   ```vue
   <ul v-if="rl.citations.length" class="citation-list" data-testid="citation-list">
     <li v-for="c in rl.citations" :key="c.citation_id" class="citation-item">
       <CitationLink :citation="c" />
     </li>
   </ul>
   ```

5. **Add optional CSS for citation list styling:**
   ```vue
   <style scoped>
   .citation-list {
     list-style: none;
     padding-left: 0;
     margin: 0.5rem 0;
   }
   
   .citation-item {
     font-size: 0.85rem;
     line-height: 1.5;
     margin: 0.25rem 0;
   }
   </style>
   ```

**Test:**
- Verify citations render using CitationLink
- Verify links and download buttons are functional
- Verify page layout is unchanged

---

## API Response Structure

### GET `/contracts/{id}/review` — Extended Response

**Before:**
```json
{
  "findings": [
    {
      "finding_id": "uuid-1",
      "citations": [
        {
          "citation_id": "uuid-10",
          "jenis_peraturan": "UU",
          "nomor": "8",
          "tahun": 1997,
          "pasal": "1",
          "ayat": null,
          "status_flag": null
        }
      ]
    }
  ]
}
```

**After:**
```json
{
  "findings": [
    {
      "finding_id": "uuid-1",
      "citations": [
        {
          "citation_id": "uuid-10",
          "jenis_peraturan": "UU",
          "nomor": "8",
          "tahun": 1997,
          "pasal": "1",
          "ayat": null,
          "status_flag": null,
          "source_record_type": "regulation_document",
          "source_record_id": "uuid-20",
          "file_ref": "https://aturan.org/uu-8-1997.pdf"
        }
      ]
    }
  ]
}
```

The new fields are optional (can be null/missing for backward compatibility). Frontend gracefully handles missing fields by rendering plain text.

---

## Edge Cases & Resilience

### Missing Source Records

If a citation's `source_record_id` references a KB record that has been deleted or no longer exists:
- Backend query returns null
- `file_ref` resolves to null
- Frontend displays plain text citation (no link)
- User sees the citation text but cannot interact with it
- **Status:** Acceptable; graceful degradation

### Null or Empty file_ref

Some KB records might not have file_ref populated:
- `file_ref` is null in CitationView
- Frontend renders plain text (no link)
- **Status:** Expected; no action available

### Invalid URL Syntax

If file_ref contains malformed URL:
- Browser attempt to open link fails silently or shows error
- Download attempt fails silently
- Error logged to console
- **Future Enhancement:** Add URL validation and show user-friendly error message

### Download Failures (Network Error, File Not Found, Permission Denied)

- Caught in try/catch in CitationLink
- Error logged to console
- Button returns to normal state (no spinner)
- User can retry by clicking button again
- **Future Enhancement:** Show toast notification with error message

### XSS Prevention

Citation text is interpolated into the DOM via Vue templates (safe by default). External URLs are set via `:href` binding with `target="_blank"` and `rel="noopener noreferrer"` (prevents referrer leakage). File downloads use safe blob API.
- **Status:** Secure

---

## Performance Considerations

### Backend Query Cost

- `_citation_view()` function performs one DB query per citation to resolve source record
- Typical finding has 1-3 citations → 1-3 additional queries per finding
- For a contract with 10 findings (30 citations), adds ~30 queries to the review endpoint
- **Mitigation:** These are indexed primary-key lookups; negligible latency in practice

### Optional Optimization (Future)

If performance becomes an issue with high-citation documents:
1. Use SQLAlchemy eager loading (`selectinload()` or `joinedload()`) when fetching citations
2. Or batch-load all source records in a single query and cache in-memory

This is not required for initial implementation but is noted for future optimization.

---

## Security Considerations

### External URL Safety

- URLs validated by browser before opening
- `target="_blank"` combined with `rel="noopener noreferrer"` prevents reverse tabnapping
- No user input in URL construction; URL comes from database

### File Download Safety

- File download API (`downloadRegulationFile`, `downloadArticleFile`) is backend-controlled
- No arbitrary file paths; backend validates request and serves intended file
- No user input in file path construction

### Input Validation

- Citation text fields (jenis_peraturan, nomor, pasal, etc.) are displayed via Vue template interpolation (safe by default)
- No HTML/script injection risk

---

## Testing Strategy

### Unit Tests (Backend)

- Test `_citation_view()` resolves file_ref correctly for regulation_document
- Test `_citation_view()` resolves file_ref correctly for legal_article
- Test `_citation_view()` handles missing source records gracefully (file_ref = null)

### Integration Tests (Backend)

- Test GET `/contracts/{id}/review` returns citations with new fields
- Test response includes source_record_type, source_record_id, and file_ref

### Component Tests (Frontend)

- Test CitationLink renders external URL as link
- Test CitationLink renders local file with download button
- Test CitationLink renders plain text when file_ref is null
- Test download button click calls correct API function

### End-to-End Tests (Manual)

- Create test contract with findings that have citations
- Verify citations in Review page are clickable
- Verify external URL links open in new tab
- Verify file download works for local files
- Verify citations without file_ref render as plain text

---

## Implementation Sequence

1. **Backend CitationView Update** → Extend dataclass with 3 new fields
2. **Backend _citation_view() Function** → Add source record resolution logic
3. **Backend Testing** → Verify API response includes new fields
4. **Frontend Types** → Update CitationView interface
5. **Frontend CitationLink Component** → Create new component with rendering logic
6. **Frontend SideBySideReview Update** → Use CitationLink component
7. **Frontend Testing** → Unit and manual tests for link/download functionality
8. **Full Integration Test** → End-to-end flow from contract review to file download

---

## Files Modified/Created

| File | Type | Change |
|------|------|--------|
| `backend/app/services/review_service.py` | Modified | CitationView dataclass: +3 fields; _citation_view(): +source record lookup |
| `frontend/src/lib/api.ts` | Modified | CitationView interface: +3 optional fields |
| `frontend/src/components/CitationLink.vue` | New | Reusable component for rendering clickable citations |
| `frontend/src/components/SideBySideReview.vue` | Modified | Import CitationLink; update citation list rendering |

---

## Backward Compatibility

- New CitationView fields are optional in API response (can be null/missing)
- Frontend gracefully handles missing fields (renders plain text)
- Existing approved documents remain unchanged
- No breaking changes to API contracts

---

## Assumptions

1. **Backend:** `RegulationDocument` and `LegalArticle` models have a `file_ref` field
2. **Backend:** Citation model has `source_record_type` and `source_record_id` fields
3. **Backend:** Database query methods (`.query()`, `.filter()`, `.first()`) are available in the Session
4. **Frontend:** `downloadRegulationFile()` and `downloadArticleFile()` API functions exist and return `{blob, filename}`
5. **Frontend:** PrimeIcons library is available for `pi pi-external-link` and `pi pi-download` icons
6. **Frontend:** Vue 3 composition API is in use
7. **UX:** Users expect external URLs to open in new tabs (standard web behavior)
8. **UX:** Users expect file downloads to trigger browser download (standard web behavior)

---

## Dependencies & Tech Stack

**Backend:**
- FastAPI (already in use)
- SQLAlchemy ORM (already in use)
- Python 3.9+

**Frontend:**
- Vue 3 (already in use)
- TypeScript (already in use)
- PrimeIcons (already in use for icon library)

No new external dependencies required.

---

## Next Steps

1. Review and approve this design
2. Proceed with backend implementation (Phase 1)
3. Run backend tests to verify API response
4. Proceed with frontend implementation (Phases 2-4)
5. Manual end-to-end testing
6. Deploy to production

---

## Design Review Findings

*(To be filled in after design review)*

None yet.
