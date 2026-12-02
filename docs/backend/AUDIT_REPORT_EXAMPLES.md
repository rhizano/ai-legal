# Audit Report Export Examples

## HTML Export Example

### Request
```bash
curl -X POST http://localhost:8000/contracts/12345678-1234-5678-1234-567812345678/audit-report \
  -H "Authorization: Bearer YOUR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "format": "html"
  }' \
  -o audit-report.html
```

### Response Headers
```
HTTP/1.1 200 OK
content-type: text/html; charset=utf-8
content-disposition: attachment; filename="audit-report-12345678-1234-5678-1234-567812345678.html"
x-audit-report-id: 87654321-4321-8765-4321-876543210987
```

### HTML Structure Example
The generated HTML file contains:

```html
<!DOCTYPE html>
<html lang="id">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Audit Report - Audit_Report</title>
    <style>
        /* Professional styling with color-coded sections */
        :root {
            --red-risk: #E74C3C;
            --yellow-risk: #F39C12;
            --green-risk: #27AE60;
        }
        /* ... full CSS included ... */
    </style>
</head>
<body>
    <div class="page">
        <!-- Advisory Notice Banner -->
        <div class="advisory-banner">
            <strong>Advisory Notice</strong>
            <p>Hasil review audit ini bersifat advisory dan tidak merupakan keputusan hukum formal...</p>
        </div>

        <!-- Page Header -->
        <h1 class="page-title">Audit_Report</h1>
        <div class="document-info">Contract ID: 12345678-1234-5678-1234-567812345678</div>

        <!-- Risk Summary Stats -->
        <div class="risk-summary">
            <div class="risk-stat">
                <div class="risk-stat-value red">3</div>
                <div class="risk-stat-label">Red Flag</div>
            </div>
            <div class="risk-stat">
                <div class="risk-stat-value yellow">5</div>
                <div class="risk-stat-label">Yellow Flag</div>
            </div>
            <!-- ... -->
        </div>

        <!-- Executive Summary -->
        <h2 class="section-title">Executive Summary</h2>
        <div class="executive-summary">
            <div class="summary-item">• Total Clause dievaluasi: 25.</div>
            <div class="summary-item">• Red_Flag: 3; Yellow_Flag: 5; Green_Flag: 17.</div>
            <!-- ... -->
        </div>

        <!-- Risk Matrix -->
        <h2 class="section-title">Risk Matrix</h2>
        <div class="risk-matrix">
            <table>
                <thead>
                    <tr>
                        <th>#</th>
                        <th>Clause Type</th>
                        <th>Node Path</th>
                        <th>Risk Classification</th>
                    </tr>
                </thead>
                <tbody>
                    <tr>
                        <td>1</td>
                        <td>Confidentiality</td>
                        <td><code>/body/clause[1]</code></td>
                        <td><span class="risk-badge red">Red_Flag</span></td>
                    </tr>
                    <!-- ... -->
                </tbody>
            </table>
        </div>

        <!-- Redlines -->
        <h2 class="section-title">Redlines</h2>
        <div class="redline-container">
            <div class="redline-header">Redline #1</div>
            <div class="redline-content">
                <div class="redline-side">
                    <div class="redline-label">Original</div>
                    <div class="redline-text redline-original">
Pihak pertama berhak membatalkan kontrak kapan saja tanpa pemberitahuan.</div>
                </div>
                <div class="redline-side">
                    <div class="redline-label">Proposed</div>
                    <div class="redline-text redline-proposed">
Pihak pertama dapat membatalkan kontrak dengan <mark>pemberitahuan 30 hari</mark>.</div>
                </div>
            </div>
        </div>

        <!-- Legal References -->
        <h2 class="section-title">Legal References</h2>
        <div class="legal-reference">
            <div class="reference-header">[1] Confidentiality - Red_Flag</div>
            <div class="reference-text">UU No. 8/1997 Tentang Dokumen Perusahaan Pasal 1 Ayat 1</div>
        </div>
        <!-- ... -->
    </div>
</body>
</html>
```

## Visual Elements

### Advisory Banner
- Yellow background (#fff8e1) with left border (#f0ad4e)
- Prominently displayed at top of report
- Contains disclaimer about advisory nature

### Risk Badges
- **Red Flag**: #E74C3C (dark red) - Critical compliance issues
- **Yellow Flag**: #F39C12 (amber) - Moderate issues requiring review
- **Green Flag**: #27AE60 (dark green) - Compliant with standards
- **Unknown**: #95A5A6 (gray) - Unclassified

### Tables
- Professional table with alternating row colors
- Color-coded headers with white text
- Clear borders and padding for readability
- Responsive design on smaller screens

### Typography
- **Page Title**: 1.8rem, font-weight 700, dark green (#1b5e3b)
- **Section Titles**: 1.3rem, font-weight 600, dark green with bottom border
- **Body Text**: 0.95rem, dark text (#1e293b)
- **Monospace Code**: Monaco, Menlo, Ubuntu Mono for clauses and code

## Printing

The HTML includes print-friendly CSS that enables:
- Proper page breaks
- Print-optimized colors
- Removed shadows and box-shadows
- Full-width content in print
- Page breaks before major sections

### Print from Browser
```
Press Ctrl+P or Cmd+P to open print dialog
Select "Save as PDF" to create a PDF version
```

## Responsive Design

### Desktop (>768px)
- Full side-by-side redline comparison
- 2-column risk stats layout
- Full table display with all columns

### Mobile/Tablet (≤768px)
- Single-column redline comparison (stacked)
- 2x2 grid for risk stats
- Responsive table with horizontal scrolling if needed

## File Size

The HTML report typically contains:
- ~50-100 lines of CSS
- ~100-200 lines of HTML content
- Total: 10-15 KB (compressed: 3-5 KB)
- Download time: < 1 second on 4G connection

## Browser Compatibility

Tested and working on:
- Chrome 120+
- Firefox 121+
- Safari 17+
- Edge 120+
- Mobile browsers (iOS Safari, Chrome Mobile)

## Integration Examples

### Frontend Download Button
```javascript
// Vue.js example
async downloadAuditReport(contractId, format = 'html') {
  try {
    const response = await fetch(
      `/contracts/${contractId}/audit-report`,
      {
        method: 'POST',
        headers: {
          'Authorization': `Bearer ${this.token}`,
          'Content-Type': 'application/json'
        },
        body: JSON.stringify({ format })
      }
    );

    if (!response.ok) throw new Error('Download failed');

    const blob = await response.blob();
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `audit-report-${contractId}.${format}`;
    document.body.appendChild(a);
    a.click();
    window.URL.revokeObjectURL(url);
  } catch (error) {
    console.error('Error downloading report:', error);
  }
}
```

### Backend Validation
```python
# Automatic format validation on API
POST /contracts/{id}/audit-report
{
  "format": "html"  # Automatically validated against ExportFormat enum
}

# Returns 422 if format is invalid:
# {"detail": "format tidak valid: harus salah satu dari pdf, docx, html."}
```

## Customization Options

### Potential Future Enhancements:

1. **Header/Footer**
   - Company logo placement
   - Report generation timestamp
   - Page numbers for multi-page reports

2. **Color Themes**
   - Dark mode support
   - Custom company colors
   - High contrast mode for accessibility

3. **Language Support**
   - Multi-language UI text
   - Right-to-left language support
   - Regional date/number formatting

4. **Interactive Features**
   - Collapsible sections
   - Search functionality
   - Export filters (risk level, date range, etc.)

5. **Advanced Styling**
   - Syntax highlighting for complex clauses
   - Diff highlighting for redlines
   - Charts for risk distribution

## Troubleshooting

### Issue: HTML doesn't render properly
- Solution: Update to a modern browser (Chrome 100+, Firefox 115+, Safari 15+)

### Issue: Print output looks different
- Solution: Check print settings in browser (margins, background graphics)

### Issue: File is too large
- Solution: HTML with embedded CSS is expected size. Use browser's built-in compression.

### Issue: Special characters appear garbled
- Solution: Ensure browser is set to UTF-8 encoding (automatic in modern browsers)
