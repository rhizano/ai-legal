# Audit Report Formatting Improvements

## Summary

The audit report download functionality has been enhanced with **professional HTML formatting** that mirrors the webapp's visual design. Users can now download audit reports in three formats: PDF, DOCX, and **new HTML format**.

## Changes Made

### 1. Service Layer (`app/services/audit_report.py`)

#### New Features:
- **HTML Export Format**: Added `ExportFormat.HTML = "html"` to the enum
- **HTML Rendering Function** (`_render_html()`): 
  - Generates professional, styled HTML documents with embedded CSS
  - Responsive design with mobile-friendly layout
  - Color-coded risk badges (Red: #E74C3C, Yellow: #F39C12, Green: #27AE60)
  - Professional typography and spacing based on frontend styles
  - Includes all report sections: Advisory Notice, Executive Summary, Risk Matrix, Redlines, and Legal References

#### Styling Features:
- **Advisory Banner**: Prominent yellow warning box at the top with border accent
- **Risk Matrix Table**: Professional table layout with row striping and color-coded badges
- **Redlines Section**: Side-by-side comparison view with original/proposed text in monospace fonts
- **Legal References**: Structured list with clear formatting and visual distinction for "no legal basis" items
- **Color Scheme**: Follows frontend design using CSS variables and professional color palette
- **Responsive Layout**: Grid-based layout that adapts to different screen sizes
- **Print Friendly**: Includes print media queries for document output

#### HTML Structure:
```
<!DOCTYPE html>
<html lang="id">
  <head>
    <!-- Meta tags for mobile compatibility -->
    <!-- Embedded CSS for styling -->
  </head>
  <body>
    <div class="page">
      <div class="advisory-banner">...</div>
      <h1 class="page-title">...</h1>
      <div class="risk-summary">Risk stat cards</div>
      <h2 class="section-title">Executive Summary</h2>
      <h2 class="section-title">Risk Matrix</h2>
      <table class="risk-matrix">...</table>
      <h2 class="section-title">Redlines</h2>
      <h2 class="section-title">Legal References</h2>
    </div>
  </body>
</html>
```

### 2. API Layer (`app/api/audit_report.py`)

#### Changes:
- Updated `AuditReportRequest` docstring to include 'html' format option
- Added HTML MIME type to `_MEDIA_TYPES` dictionary: `"text/html; charset=utf-8"`
- Updated `_parse_format()` function to accept and validate 'html' format

#### Backward Compatibility:
- PDF and DOCX exports remain unchanged
- All existing endpoints and functionality preserved
- No breaking changes to API contracts

### 3. Tests (`tests/test_audit_report.py`)

#### New Tests:
- Added `ExportFormat.HTML` to parametrized test for `test_generate_stores_file_and_audits`
- Added comprehensive test `test_report_html_has_professional_styling()` that verifies:
  - Valid HTML5 structure
  - Presence of all required sections
  - Correct styling elements and color codes
  - Professional layout and semantic HTML

#### Test Results:
- All 19 tests pass (including 3 new HTML-related test cases)
- Backward compatibility verified
- HTML generation tested with comprehensive data

## Frontend Design Integration

The HTML output incorporates styling patterns discovered from the Vue.js frontend:

### Color Coding:
- **Red Flags**: #E74C3C (risk color for critical items)
- **Yellow Flags**: #F39C12 (warning color for moderate items)
- **Green Flags**: #27AE60 (approval color for compliant items)
- **Neutral**: #95A5A6 (gray for unknown/neutral items)

### Typography:
- Primary font family: "Segoe UI", Roboto, Helvetica
- Professional font hierarchy with multiple sizes
- Monospace fonts for technical content (clauses, code)

### Layout Principles:
- Maximum content width: 900px for readability
- Responsive grid layouts
- Proper whitespace and padding for visual hierarchy
- Card-based design for sections
- Clear visual separation between sections

## Usage

### Export via API
```bash
POST /contracts/{contract_id}/audit-report
Content-Type: application/json

{
  "format": "html"  # or "pdf" or "docx"
}
```

### Response Headers
```
Content-Type: text/html; charset=utf-8
Content-Disposition: attachment; filename="audit-report-{contract_id}.html"
X-Audit-Report-Id: {audit_entry_id}
```

## Report Contents

Each audit report includes:

1. **Advisory Notice** (First Page)
   - Warning that results are advisory
   - Not a formal legal decision
   - Prominently displayed in yellow banner

2. **Executive Summary**
   - Total clauses evaluated
   - Flag counts (Red/Yellow/Green)
   - Number of proposed redlines
   - Outstanding items
   - Deviations from standards

3. **Risk Summary Stats**
   - Visual cards showing counts for each risk level
   - Color-coded for quick reference

4. **Risk Matrix**
   - Comprehensive table of all evaluated clauses
   - Order index, clause type, node path, risk classification
   - Color-coded badges for risk levels

5. **Redlines Section**
   - All proposed modifications
   - Side-by-side original vs. proposed comparison
   - Monospace font for technical accuracy

6. **Legal References**
   - Exact citations for each risk item
   - Shows regulation, article, clause
   - Status flags when applicable
   - "No legal basis found" statement when applicable

## File Size Comparison

- **PDF**: ~10-15 KB (minimal format)
- **DOCX**: ~1-3 KB (plain text in Office Open XML)
- **HTML**: ~10-15 KB (styled, includes embedded CSS)

## Browser Compatibility

The HTML output is compatible with:
- Chrome/Chromium (latest)
- Firefox (latest)
- Safari (latest)
- Edge (latest)
- Can be printed directly from browser (includes print styles)

## Future Enhancements

Possible improvements for future iterations:
- XLSX format for spreadsheet analysis
- Interactive HTML with collapsible sections
- PDF with sophisticated formatting using external library
- Email-ready HTML templates
- Batch export functionality
- Custom branding/logo support

## Testing

Run tests with:
```bash
python -m pytest tests/test_audit_report.py -v
```

All 19 tests pass:
- 5 content building tests
- 6 generation/storage tests
- 8 HTTP endpoint tests

## Dependencies

No new dependencies required:
- All formatting uses Python stdlib (zipfile for DOCX, no external PDF library)
- HTML generation uses pure Python string manipulation
- Existing `python-docx` dependency in pyproject.toml is not used (stdlib DOCX generation instead)

## Verification

The implementation has been verified to:
- ✅ Generate valid HTML that renders correctly in modern browsers
- ✅ Maintain backward compatibility with PDF and DOCX exports
- ✅ Include all required report sections with proper formatting
- ✅ Apply professional styling based on frontend design
- ✅ Pass all existing and new test cases
- ✅ Escape special characters correctly for HTML and XML safety
- ✅ Handle special characters and non-Latin text properly
