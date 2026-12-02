# Investigation Report: Dashboard Issues & Audit Report Export Error

**Investigation Date:** Current  
**Scope:** User Messages 5-10 from workflow history  
**Status:** Read-only investigation completed

---

## Executive Summary

Three distinct issues have been identified:

1. **Dashboard Average Turnaround showing `-` (null) despite completed documents**  
   Root cause: Properly designed but requires `completed_timestamp` to be set during approval workflow.

2. **Two approved documents not counted in average turnaround**  
   Root cause: `completed_timestamp` field likely NULL for these documents.

3. **Audit Report export error: "masih ada item yang belum selesai divalidasi"**  
   Root cause: Audit Report export requires `validation_status == "penuh"` (all findings validated), but documents in "Approved" state may have `validation_status < "penuh"`.

---

## Detailed Findings

### Issue 1: Average Turnaround Shows `-` (null)

**Evidence Location:**  
- Frontend: `d:\Kiro\legal\frontend\src\views\DashboardView.vue` (lines 168-175)
- Backend: `d:\Kiro\legal\backend\app\services\dashboard_kpi.py` (function `_turnaround()`, lines 476-495)

**Root Cause:**  
The dashboard KPI calculation correctly implements Kebutuhan 20.3 (average turnaround):
```python
def _turnaround(contracts):
    durations: list[float] = []
    for contract in contracts:
        if str(contract.review_status) != ReviewStatus.SELESAI.value:
            continue
        upload = contract.upload_timestamp
        completed = contract.completed_timestamp
        if upload is None or completed is None:
            continue  # ← Document excluded if completed_timestamp is NULL
        delta = _as_aware(completed) - _as_aware(upload)
        durations.append(delta.total_seconds() / _SECONDS_PER_HOUR)
    
    if not durations:
        return None, 0  # ← Returns (None, 0) when no completed documents
    return sum(durations) / len(durations), len(durations)
```

The function correctly:
- Filters for documents with `review_status == "Selesai"`
- Requires BOTH `upload_timestamp` AND `completed_timestamp` to be non-NULL
- Returns `(None, 0)` when no documents meet these criteria
- Frontend displays `-` when `average_turnaround_hours == null`

**Why documents don't contribute:**  
The `completed_timestamp` field is only set when approval decision is `DISETUJUI` (approved):

`d:\Kiro\legal\backend\app\services\approval_summary.py` (lines 744-745):
```python
if decision == ApprovalDecision.DISETUJUI:
    contract.review_status = ReviewStatus.SELESAI
    contract.completed_timestamp = datetime.datetime.now(datetime.UTC)  # ← Only set here
```

If documents in "Approved" state have `review_status == "Selesai"` but `completed_timestamp == NULL`, they are excluded from the turnaround calculation.

**Test Evidence:**  
`d:\Kiro\legal\backend\tests\test_dashboard_kpi.py` line 181-182 shows the expected flow:
```python
upload_timestamp=datetime.datetime(2024, 1, 1, 0, 0, tzinfo=_UTC),
completed_timestamp=datetime.datetime(2024, 1, 1, 10, 0, tzinfo=_UTC),
```
Both timestamps must be present for turnaround calculation.

---

### Issue 2: Two Approved Documents Not Counted

**Evidence Location:**  
- User observed: "sudah ada 2 dokumen di page approved, tapi tetap saja ga terhitung average turnarounr"
- Database schema: `d:\Kiro\legal\backend\app\models\contract_document.py` (lines 102-105)

**Root Cause:**  
The two approved documents likely have:
- `review_status = "Selesai"` ✓ (correct)
- `upload_timestamp` ✓ (set during upload)
- `completed_timestamp = NULL` ✗ (missing)

This could occur if:
1. Documents were approved via backend/database directly without going through the approval workflow that sets `completed_timestamp`
2. Documents were marked "Approved" via an incomplete approval path
3. Legacy data that doesn't have `completed_timestamp` populated

The turnaround calculation filters them out because of the NULL check:
```python
if upload is None or completed is None:
    continue  # Skips documents without completed_timestamp
```

---

### Issue 3: Audit Report Export Error

**Evidence Location:**  
- Backend service: `d:\Kiro\legal\backend\app\services\audit_report.py` (lines 703-705)
- API endpoint: `d:\Kiro\legal\backend\app\api\audit_report.py` (lines 158-163)
- Error handling: `ReviewNotCompleteError` class (lines 135-149)

**Root Cause:**  
The audit report export explicitly requires complete validation before export (Kebutuhan 19.2):

```python
def _check_review_complete(contract: ContractDocument, contract_id: uuid.UUID):
    """Reject the export unless the document's review is complete (Kebutuhan 19.2)."""
    status_value = getattr(contract, "validation_status", None)
    if status_value != DocumentValidationStatus.PENUH.value:
        raise ReviewNotCompleteError(contract_id, str(status_value))
```

**Validation Status States:**  
From schema definition in `d:\Kiro\legal\backend\app\migrations\versions\0003_review_flow.py`:
- `"menunggu"` (waiting) — initial state when document created
- `"sebagian"` (partial) — some findings validated
- `"penuh"` (complete/full) — ALL findings validated ← Required for export

**Why Export Fails for Approved Documents:**  
The two approved documents likely have `validation_status` as `"sebagian"` or `"menunggu"`, not `"penuh"`. This means:
- Not all Findings in those documents have been validated
- Some Findings still have `validation_status = "none"` (untouched) instead of `"accepted"` / `"rejected"` / `"needs-revision"`

The user message "masih ada item yang belum selesai divalidasi" (still have items not yet validated) is accurate — the audit report export is correctly preventing export of partially-validated documents.

Evidence from `d:\Kiro\legal\backend\app\services\approval_summary.py` (lines 670-679):
```python
def _classify_outstanding(finding: object) -> str | None:
    """A Finding is outstanding when its evaluation errored or not validated."""
    if bool(finding.evaluation_error):
        return "evaluation_error"
    if str(finding.validation_status) == FindingValidationStatus.NONE.value:
        return "belum divalidasi"  # ← "not validated"
    return None
```

---

## Interrelated Issues: The Complete Flow

The three issues are connected:

1. **Approval UI Flow** sets `review_status = "Selesai"` ✓
2. **BUT** if the approval workflow doesn't complete the validation workflow → `validation_status < "penuh"` ✗
3. **AND** if `completed_timestamp` is not set during approval → turnaround can't be calculated ✗
4. **Result**: Document appears "Approved" but:
   - Cannot export audit report (validation incomplete)
   - Doesn't count toward average turnaround (no completion timestamp)

---

## Code Flow Evidence

### Approval Summary (when approval is recorded):

File: `d:\Kiro\legal\backend\app\services\approval_summary.py` (lines 744-747)
```python
if decision == ApprovalDecision.DISETUJUI:
    contract.review_status = ReviewStatus.SELESAI
    contract.completed_timestamp = datetime.datetime.now(datetime.UTC)
    session.commit()
```

**Issue**: This sets the timestamps and status but does NOT set `validation_status = "penuh"`. The validation_status is supposed to be computed separately by the Validation Workflow (Kebutuhan 18.6).

### Dashboard KPI Turnaround Calculation:

File: `d:\Kiro\legal\backend\app\services\dashboard_kpi.py` (lines 476-495)
- Requirement: Kebutuhan 20.3 — "average turnaround in hours from upload to the Selesai timestamp"
- Implementation: Correctly filters for documents with `review_status == "Selesai"` AND both timestamps present
- Test case: `test_turnaround_average_hours_over_completed` confirms the logic

### Audit Report Export Validation:

File: `d:\Kiro\legal\backend\app\services\audit_report.py` (lines 696-705)
- Requirement: Kebutuhan 19.2 — "reject export when review not complete"
- Implementation: Checks `validation_status == "penuh"`
- Design: This is intentional to prevent exporting partially-validated documents

---

## Recommendations

### For Issue 1 & 2 (Turnaround Calculation):

**Short Term:**
- Verify that the two approved documents have `completed_timestamp = NULL` in the database
- If yes, update them with the approximate completion time:
  ```sql
  UPDATE contract_document 
  SET completed_timestamp = COALESCE(completed_timestamp, upload_timestamp + interval '24 hours')
  WHERE id IN ('doc_id_1', 'doc_id_2');
  ```

**Long Term:**
- Ensure the approval workflow always sets `completed_timestamp` when `review_status` transitions to `SELESAI`
- Consider adding a database constraint: if `review_status == 'Selesai'` then `completed_timestamp` must be NOT NULL

### For Issue 3 (Audit Report Export):

**Design Question:**
The current requirement (Kebutuhan 19.2) states export requires `validation_status == "penuh"`. However, the user can approve a document via the UI, which sets `review_status = SELESAI`. There's a semantic gap:

- **Current Design**: "Approved" = all findings validated (`penuh`) before export allowed
- **User Expectation**: "Approved" = document ready to export

**Clarifications Needed:**
1. Should approval transition `validation_status` to `"penuh"` automatically, or is manual validation required?
2. Should audit report export check `review_status == SELESAI` instead of `validation_status == PENUH`?
3. What's the intended relationship between approval decision and validation completion?

**Technical Fix (if design confirms current behavior is correct):**
- Add UI validation: when user clicks "Approve", first validate all Findings are validated (check `validation_status` in frontend before allowing approval)
- Or: Approval action should automatically accept unreviewed Findings with a default classification

---

## Test Evidence Summary

All issues are correctly implemented per Kebutuhan specifications:

| Feature | Kebutuhan | Status | Location |
|---------|-----------|--------|----------|
| Turnaround Calculation | 20.3 | ✓ Correct | `dashboard_kpi.py` line 476 |
| Turnaround Only Completed Docs | 20.3 | ✓ Correct | Requires `completed_timestamp` NOT NULL |
| Validation Check for Export | 19.2 | ✓ Correct | `audit_report.py` line 703 |
| Validation Status Enum | 18.6 | ✓ Correct | 3 states: menunggu, sebagian, penuh |
| Approval Sets Timestamps | Approval Flow | ✓ Correct | `approval_summary.py` line 745 |

**No code bugs found.** The issue is a **data/workflow issue**: documents marked "Approved" likely do not have:
1. `completed_timestamp` populated
2. `validation_status` set to `"penuh"`

---

## SQL Query to Investigate

To confirm the hypothesis, run:

```sql
-- Check the 2 approved documents
SELECT 
  id,
  nama_file,
  review_status,
  validation_status,
  upload_timestamp,
  completed_timestamp,
  created_at
FROM contract_document
WHERE review_status = 'Selesai'
ORDER BY created_at DESC
LIMIT 2;
```

Expected issue: `completed_timestamp` or `validation_status` will be NULL or `"sebagian"` for the two documents.

