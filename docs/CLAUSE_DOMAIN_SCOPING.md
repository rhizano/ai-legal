# Teknis: Clause Domain Scoping untuk Finance/Tax/Legal

## Daftar Isi

1. [Overview: Clause Categorization](#overview-clause-categorization)
2. [Clause Classification System](#clause-classification-system)
3. [Domain Mapping (Legal/Finance/Tax)](#domain-mapping-legalfinancetax)
4. [How Clauses are Tagged](#how-clauses-are-tagged)
5. [Frontend Filtering for Domain-Scoped Users](#frontend-filtering-for-domain-scoped-users)
6. [Backend Authorization per Clause](#backend-authorization-per-clause)
7. [Real Example: Liability Clause Classification](#real-example-liability-clause-classification)
8. [Implementation Details](#implementation-details)

---

## Overview: Clause Categorization

### Problem: Different Teams Need Different Clauses

```
Contract memiliki 50 clauses. 
Tiap team hanya perlu review clausenya sendiri:

LEGAL:
  ├─ Intellectual Property
  ├─ Confidentiality
  ├─ Termination
  ├─ Dispute Resolution
  └─ ... (all legal-domain clauses)

FINANCE:
  ├─ Payment Terms
  ├─ Liability Limits
  ├─ Indemnification
  ├─ Financial Penalties
  └─ ... (all finance-domain clauses)

TAX:
  ├─ Tax Obligations
  ├─ Withholding Requirements
  ├─ Tax Compliance
  └─ ... (all tax-domain clauses)

Question: Bagaimana system tahu Clause X adalah "Finance domain"?
```

### Solution: Clause Domain Tags

Setiap clause punya **domain attribute** yang ditambahkan saat parsing/analysis.

```
Clause {
  id: "clause-15",
  text: "Liability limits: Company not liable for indirect damages...",
  clause_type: "Limitation_of_Liability",  // ← Clause type (legal classification)
  domain: "FINANCE",  // ← Domain scope (legal/finance/tax)
  domains: ["FINANCE", "LEGAL"],  // ← Can be multiple!
}
```

---

## Clause Classification System

### Primary Clause Types (Requirement 9)

Sistem pertama-tama classify clause ke salah satu dari **5 kategori standar**:

```python
class ClauseType(str, Enum):
    CONFIDENTIALITY = "Confidentiality"
    LIMITATION_OF_LIABILITY = "Limitation_of_Liability"
    RIGHTS_AND_OBLIGATIONS = "Rights_and_Obligations"
    TERMINATION = "Termination"
    DISPUTE_RESOLUTION = "Dispute_Resolution"
    UNCLASSIFIED = "Unclassified"  # Fallback
```

**Step 1: Parser mengklasifikasi clause ke salah satu tipe di atas**

```python
# backend/app/services/contract_parser.py

def classify_clause(clause_text: str) -> ClauseType:
    """Classify clause ke 5 kategori standar"""
    
    # Using pattern matching atau LLM
    if "confidential" in clause_text.lower():
        return ClauseType.CONFIDENTIALITY
    elif "liability" in clause_text.lower() or "liable" in clause_text.lower():
        return ClauseType.LIMITATION_OF_LIABILITY
    elif "terminate" in clause_text.lower() or "termination" in clause_text.lower():
        return ClauseType.TERMINATION
    # ... more patterns
    else:
        return ClauseType.UNCLASSIFIED
```

### Secondary Domain Classification

**Step 2: Map ClauseType → Domain(s)**

Setelah clause_type diketahui, kita map ke domain yang sesuai:

```python
CLAUSE_TYPE_TO_DOMAINS = {
    ClauseType.CONFIDENTIALITY: ["LEGAL"],
    ClauseType.LIMITATION_OF_LIABILITY: ["LEGAL", "FINANCE"],  # ← Multiple domains!
    ClauseType.RIGHTS_AND_OBLIGATIONS: ["LEGAL"],
    ClauseType.TERMINATION: ["LEGAL"],
    ClauseType.DISPUTE_RESOLUTION: ["LEGAL"],
    ClauseType.UNCLASSIFIED: ["LEGAL"],  # Default to LEGAL
}

def get_clause_domains(clause_type: ClauseType) -> List[str]:
    return CLAUSE_TYPE_TO_DOMAINS.get(clause_type, ["LEGAL"])
```

---

## Domain Mapping (Legal/Finance/Tax)

### Detailed Clause → Domain Mapping

```
LEGAL Domain Clauses:
├─ Confidentiality (NDA, IP protection)
├─ Rights & Obligations (Legal responsibilities)
├─ Termination (Contract end clauses)
├─ Dispute Resolution (Arbitration, jurisdiction)
├─ Intellectual Property (Copyright, patents)
├─ Indemnification (Legal indemnity)
├─ Insurance (Legal/liability insurance)
└─ Regulatory Compliance (Legal compliance requirements)

FINANCE Domain Clauses:
├─ Payment Terms (Invoice, payment schedule)
├─ Liability Limits (Caps, damage limits)
├─ Indemnification (Financial indemnity)
├─ Financial Penalties (Liquidated damages, fines)
├─ Price Adjustment (Price escalation clauses)
├─ Deposit/Escrow (Financial security)
├─ Currency & Payment Method (Currency, wire, etc)
└─ Cost Allocation (Who bears what cost)

TAX Domain Clauses:
├─ Tax Obligations (Who pays what tax)
├─ Withholding Requirements (Withholding tax)
├─ Tax Compliance (Tax registration, reporting)
├─ Tax Deductions (Allowable deductions)
├─ Transfer Pricing (TP documentation)
├─ Tax Identification (Tax ID requirements)
├─ Tax Indemnification (Who indemnifies tax risk)
└─ Tax Audit Cooperation (Audit support obligations)
```

### Implementation: Clause Domain Detector

```python
# backend/app/services/clause_domain_detector.py

class ClauseDomainDetector:
    """Detects which domains (Legal, Finance, Tax) are relevant to a clause"""
    
    FINANCE_KEYWORDS = {
        "payment", "invoice", "liability", "damage", "indemnity",
        "currency", "fee", "cost", "price", "financial", "penalty",
        "deposit", "escrow", "credit", "debit", "accounting"
    }
    
    TAX_KEYWORDS = {
        "tax", "withholding", "compliance", "deduction", "transfer pricing",
        "tax id", "audit", "vat", "gst", "pph", "paku"
    }
    
    def detect_domains(
        self,
        clause_text: str,
        clause_type: ClauseType
    ) -> List[str]:
        """
        Detect which domain(s) this clause belongs to.
        A clause can be multi-domain (e.g., Liability is both LEGAL & FINANCE)
        """
        
        domains = ["LEGAL"]  # Default: all clauses have legal aspect
        
        text_lower = clause_text.lower()
        
        # Check if Finance-related
        finance_score = sum(
            1 for keyword in self.FINANCE_KEYWORDS
            if keyword in text_lower
        )
        if finance_score > 0 or clause_type == ClauseType.LIMITATION_OF_LIABILITY:
            domains.append("FINANCE")
        
        # Check if Tax-related
        tax_score = sum(
            1 for keyword in self.TAX_KEYWORDS
            if keyword in text_lower
        )
        if tax_score > 0:
            domains.append("TAX")
        
        # Remove duplicates
        return list(set(domains))
    
    def get_primary_domain(self, clause_text: str) -> str:
        """Get the PRIMARY domain (most likely one)"""
        domains = self.detect_domains(clause_text, ClauseType.UNCLASSIFIED)
        
        # Priority: Finance > Tax > Legal
        if "FINANCE" in domains:
            return "FINANCE"
        elif "TAX" in domains:
            return "TAX"
        else:
            return "LEGAL"
```

### Clause Domain Assignment Flow

```
Contract Parsing:
    ├─ Parse document → Segments
    ├─ Segment → Clause text
    │
    ├─ Step 1: Classify Clause Type
    │   ├─ contract_parser.classify_clause(text)
    │   └─ Output: ClauseType.LIMITATION_OF_LIABILITY
    │
    ├─ Step 2: Detect Primary Domain
    │   ├─ domain_detector.get_primary_domain(text)
    │   └─ Output: "FINANCE" (primary)
    │
    ├─ Step 3: Detect All Applicable Domains
    │   ├─ domain_detector.detect_domains(text, clause_type)
    │   └─ Output: ["LEGAL", "FINANCE"] (all)
    │
    └─ Step 4: Store in Database
        └─ Clause {
              id: "clause-15",
              text: "...",
              clause_type: "Limitation_of_Liability",
              primary_domain: "FINANCE",
              domains: ["LEGAL", "FINANCE"],
              created_at: timestamp
           }
```

---

## How Clauses are Tagged

### Database Schema

```python
# backend/app/models/clause.py

from sqlalchemy import Column, String, Enum, ARRAY, ForeignKey
from app.enums import ClauseType

class Clause(Base):
    __tablename__ = "clauses"
    
    id = Column(UUID, primary_key=True)
    contract_id = Column(UUID, ForeignKey("contracts.id"), nullable=False)
    
    # Content
    text = Column(Text, nullable=False)
    sequence_order = Column(Integer, nullable=False)  # Order in contract
    
    # Classification
    clause_type = Column(
        Enum(ClauseType),
        nullable=False,
        default=ClauseType.UNCLASSIFIED
    )
    
    # Domain Scoping ← KEY FIELD
    primary_domain = Column(
        String,  # "LEGAL", "FINANCE", "TAX"
        nullable=False,
        default="LEGAL"
    )
    
    domains = Column(
        ARRAY(String),  # ["LEGAL", "FINANCE"]
        nullable=False,
        default=["LEGAL"]
    )
    
    # Metadata
    created_at = Column(DateTime, default=datetime.utcnow)
    
    # Relationship: 1 Clause → Many Findings
    findings = relationship("Finding", back_populates="clause")
```

### Tagging During Parsing

```python
# backend/app/services/contract_parser.py

async def segment_contract(self, contract_id: UUID, file_content: str):
    """Parse contract & create clauses with domain tags"""
    
    # Parse file into hierarchical structure
    document_tree = self.parse_file(file_content)
    
    # Segment into clauses
    clauses = self.extract_clauses(document_tree)
    
    # Tag each clause
    for idx, clause_text in enumerate(clauses):
        
        # Step 1: Classify type
        clause_type = self.classify_clause(clause_text)
        
        # Step 2: Detect domains
        primary_domain = self.domain_detector.get_primary_domain(clause_text)
        all_domains = self.domain_detector.detect_domains(clause_text, clause_type)
        
        # Step 3: Save to DB
        clause = Clause(
            contract_id=contract_id,
            text=clause_text,
            sequence_order=idx,
            clause_type=clause_type,
            primary_domain=primary_domain,
            domains=all_domains,
        )
        
        db.add(clause)
    
    db.commit()
```

---

## Frontend Filtering for Domain-Scoped Users

### How Backend Returns Clauses (Domain-Filtered)

```python
# backend/app/api/contracts.py

@app.get("/contracts/{id}/review")
async def get_contract_review(
    id: str,
    user: dict = Depends(get_current_user)
):
    """
    Return clauses filtered by user role domain.
    
    - If user role = LEGAL: Return all clauses (or LEGAL-domain clauses)
    - If user role = FINANCE: Return only FINANCE-domain clauses
    - If user role = TAX: Return only TAX-domain clauses
    """
    
    contract = await get_contract(id)
    all_clauses = await get_all_clauses(contract.id)
    
    # Filter clauses by user role
    if user['role'] == 'FINANCE':
        # Only clauses where "FINANCE" in domains
        filtered_clauses = [
            c for c in all_clauses
            if 'FINANCE' in c.domains
        ]
    elif user['role'] == 'TAX':
        # Only clauses where "TAX" in domains
        filtered_clauses = [
            c for c in all_clauses
            if 'TAX' in c.domains
        ]
    elif user['role'] == 'LEGAL':
        # All clauses (Legal sees everything)
        filtered_clauses = all_clauses
    else:
        # COMPLIANCE_OFFICER, LEGAL_COUNSEL: All clauses
        filtered_clauses = all_clauses
    
    # Return with findings
    return {
        "contract": contract,
        "clauses": filtered_clauses,  # ← Domain-filtered!
        "findings": await get_findings(all_clauses)  # ← Also filtered
    }
```

### Frontend: Review Page Shows Only Domain Clauses

```typescript
// frontend/src/pages/contracts/[id]/review.tsx

export default function ReviewPage() {
  const [clauses, setClauses] = useState([]);
  const { user } = useAuth();  // Get current user role
  
  useEffect(() => {
    // Backend returns domain-filtered clauses
    const response = await api.get(`/contracts/${id}/review`);
    setClauses(response.clauses);
    
    // Filter on frontend as well (defensive)
    const filtered = response.clauses.filter(clause => {
      if (user.role === 'FINANCE') {
        return clause.domains.includes('FINANCE');
      }
      if (user.role === 'TAX') {
        return clause.domains.includes('TAX');
      }
      return true;  // LEGAL sees all
    });
    
    setClauses(filtered);
  }, [id, user]);
  
  return (
    <div>
      {clauses.map((clause) => (
        <ClauseReviewCard
          key={clause.id}
          clause={clause}
          domain={clause.primary_domain}  // Show which domain this is
          findings={findings[clause.id]}
        />
      ))}
    </div>
  );
}
```

---

## Backend Authorization per Clause

### Finding Validation Authorization

```python
# backend/app/api/findings.py

@app.post("/findings/{id}/validation")
async def validate_finding(
    id: str,
    validation: ValidationRequest,
    user: dict = Depends(get_current_user)
):
    """
    Validate (accept/reject) a finding.
    
    Authorization:
    - User must have role in [LEGAL, FINANCE, TAX]
    - User can only validate findings in their domain
    """
    
    # Get finding & its clause
    finding = await get_finding(id)
    clause = await get_clause(finding.clause_id)
    
    # Step 1: Check user role
    if user['role'] not in ['LEGAL', 'FINANCE', 'TAX']:
        raise HTTPException(403, "Only review team members can validate")
    
    # Step 2: Check domain match
    user_domain = get_user_domain(user['role'])  # "FINANCE" if role=FINANCE
    
    if user_domain not in clause.domains:
        raise HTTPException(
            403,
            f"You cannot validate {clause.primary_domain}-domain findings"
        )
    
    # Step 3: Validate
    finding.validation_status = validation.status  # accepted/rejected/needs_revision
    finding.validation_reason = validation.reason
    finding.validated_by = user['id']
    finding.validated_at = datetime.utcnow()
    
    db.commit()
    
    # Log to Audit_Log
    await audit_log.record(
        event_type="FINDING_VALIDATED",
        user_id=user['id'],
        resource_id=id,
        clause_domain=clause.primary_domain,
        validation_status=validation.status,
        timestamp=datetime.utcnow()
    )
    
    return {"status": "validated", "finding_id": id}
```

### Helper: Get User Domain

```python
def get_user_domain(role: str) -> str:
    """Map role to primary domain"""
    domain_map = {
        'LEGAL': 'LEGAL',
        'FINANCE': 'FINANCE',
        'TAX': 'TAX',
        'LEGAL_COUNSEL': None,  # Can see all
        'COMPLIANCE_OFFICER': None  # Can see all
    }
    return domain_map.get(role)
```

---

## Real Example: Liability Clause Classification

### Scenario: "Liability Limitation" Clause

**Clause Text:**
```
"Company shall not be liable for indirect, incidental, or 
consequential damages, including lost profits, revenue, or data. 
Company's total liability shall not exceed the total amount paid 
by Client in the preceding 12 months. For tax purposes, any 
liability indemnification must comply with Section 21 of UU No. 8 
Tahun 1997, and Client shall withhold 15% (as per UU No. 7 Tahun 
1983) for tax compliance."
```

### Processing Steps

```
Step 1: Parser classifies type
  Input: "Company shall not be liable for..."
  Output: clause_type = ClauseType.LIMITATION_OF_LIABILITY

Step 2: Domain detector analyzes keywords
  Keywords found:
  ├─ "liability" → FINANCE keyword ✓
  ├─ "damages" → FINANCE keyword ✓
  ├─ "profits, revenue" → FINANCE keywords ✓
  ├─ "tax" → TAX keyword ✓
  ├─ "withhold" → TAX keyword ✓
  ├─ "UU No. 8" → LEGAL reference ✓
  └─ "UU No. 7" → LEGAL/TAX reference ✓

Step 3: Detect domains
  Result:
  ├─ LEGAL? YES (references to laws, indemnification is legal)
  ├─ FINANCE? YES (liability limits, damages, payment amounts)
  └─ TAX? YES (withholding, tax compliance)

Step 4: Assign primary domain
  Priority: FINANCE > TAX > LEGAL
  Result: primary_domain = "FINANCE"

Step 5: Store in DB
  Clause {
    text: "Company shall not be liable...",
    clause_type: "Limitation_of_Liability",
    primary_domain: "FINANCE",  ← FINANCE sees this primary
    domains: ["LEGAL", "FINANCE", "TAX"],  ← All 3 domains see it
  }
```

### Review Assignment

```
Analysis Complete:
  Finding 1: "Red Flag - Unlimited indirect liability not permitted"
    - Risk: HIGH
    - Citation: UU 8/1997 Pasal 27
    - Domain: FINANCE (liability limit is finance responsibility)

  Finding 2: "Yellow Flag - Tax withholding not clearly specified"
    - Risk: MEDIUM
    - Citation: UU 7/1983 Pasal 21
    - Domain: TAX (withholding is tax responsibility)

Review Assignment:
  ├─ LEGAL team: See this clause + both findings
  │                (Legal sees all)
  │
  ├─ FINANCE team: See this clause + Finding 1
  │                 (Can validate FINANCE-related findings)
  │
  └─ TAX team: See this clause + Finding 2
              (Can validate TAX-related findings)
```

### Frontend Display

**LEGAL User Views:**
```
Clause 15: Limitation of Liability
  ├─ Domain: LEGAL / FINANCE / TAX
  ├─ Type: Limitation_of_Liability
  │
  ├─ Finding 1 (Red Flag) - FINANCE
  │  └─ [Accept] [Reject] [Request-Revision]  ← Can validate
  │
  └─ Finding 2 (Yellow Flag) - TAX
     └─ [Accept] [Reject] [Request-Revision]  ← Can validate
```

**FINANCE User Views:**
```
Clause 15: Limitation of Liability
  ├─ Domain: FINANCE (primary)
  │
  ├─ Finding 1 (Red Flag) - FINANCE
  │  └─ [Accept] [Reject] [Request-Revision]  ← Can validate (FINANCE)
  │
  └─ Finding 2 (Yellow Flag) - TAX
     └─ [View ONLY]  ← Cannot validate (not TAX)
```

**TAX User Views:**
```
Clause 15: Limitation of Liability
  ├─ Domain: TAX (from their perspective)
  │
  ├─ Finding 1 (Red Flag) - FINANCE
  │  └─ [VIEW ONLY]  ← Cannot validate (not FINANCE)
  │
  └─ Finding 2 (Yellow Flag) - TAX
     └─ [Accept] [Reject] [Request-Revision]  ← Can validate (TAX)
```

---

## Implementation Details

### Database Query: Get Clauses for Domain

```python
# backend/app/services/clause_service.py

async def get_clauses_for_user(
    contract_id: UUID,
    user_role: str
) -> List[Clause]:
    """
    Get clauses visible to user based on their role/domain.
    """
    
    domain = get_user_domain(user_role)
    
    if domain is None:  # LEGAL_COUNSEL, COMPLIANCE_OFFICER
        # See all clauses
        query = db.query(Clause).filter(Clause.contract_id == contract_id)
    else:
        # See only clauses in their domain
        query = (
            db.query(Clause)
            .filter(Clause.contract_id == contract_id)
            .filter(Clause.domains.contains([domain]))  # PostgreSQL array contains
        )
    
    return query.order_by(Clause.sequence_order).all()
```

### Database Query: Get Findings for Domain

```python
async def get_findings_for_user(
    clause_id: UUID,
    user_role: str
) -> List[Finding]:
    """
    Get findings for a clause, filtered by user domain.
    """
    
    clause = await get_clause(clause_id)
    domain = get_user_domain(user_role)
    
    findings = (
        db.query(Finding)
        .filter(Finding.clause_id == clause_id)
    )
    
    if domain is not None:
        # Filter findings by domain
        findings = findings.filter(Finding.domain == domain)
    
    return findings.all()
```

### Audit Log: Track Domain Access

```python
# Log what domain user accessed

await audit_log.record(
    event_type="CLAUSE_VIEWED",
    user_id=user['id'],
    user_role=user['role'],
    clause_id=clause.id,
    clause_domain=clause.primary_domain,
    access_granted=True,  # or False if unauthorized
    timestamp=datetime.utcnow()
)
```

---

## Summary: Flow Diagram

```
┌─────────────────────────────────────────────────────────────┐
│ Contract Uploaded (50 clauses)                              │
└──────────────────┬──────────────────────────────────────────┘
                   ↓
         Parser + Domain Detector
                   ↓
     Classify each clause:
     ├─ Clause Type (5 categories)
     ├─ Primary Domain (LEGAL/FINANCE/TAX)
     └─ All Domains (multi-domain support)
                   ↓
         Store in DB with domain tags
                   ↓
     ┌──────┬──────────┬──────┐
     ↓      ↓          ↓      ↓
   LEGAL  FINANCE    TAX   COUNSEL
   
   LEGAL sees: ALL 50 clauses
   FINANCE sees: 15 clauses (tagged FINANCE)
   TAX sees: 8 clauses (tagged TAX)
   COUNSEL sees: ALL 50 clauses
                   ↓
     Findings generated per clause
                   ↓
     Findings tagged by domain
                   ↓
     ┌──────────────────────────────────┐
     │ Validation Assignment:           │
     ├─ LEGAL validates: All findings  │
     ├─ FINANCE validates: FINANCE     │
     ├─ TAX validates: TAX             │
     └─ Authorization checked backend  │
                   ↓
      Approval workflow when
      all findings validated
```

---

## Best Practices

### ✓ DO:

1. **Tag clauses during parsing**
   - Don't wait for analysis
   - Faster filtering later

2. **Multi-domain support**
   - Some clauses apply to multiple domains
   - Store all domains + primary domain

3. **Validate authorization on backend**
   - Frontend filtering is for UX only
   - Always server-validate

4. **Log domain access**
   - Track which users accessed which domains
   - Audit trail for compliance

5. **Clear primary domain**
   - Use for UI sorting/filtering
   - Helps users understand clause scope

### ✗ DON'T:

1. ❌ Hardcode domain assignment
   - Use keyword detection + ML
   - Allow manual override

2. ❌ Trust only frontend filtering
   - Always server-validate
   - Prevent cross-domain tampering

3. ❌ Assume one domain per clause
   - Liability spans LEGAL + FINANCE
   - Support multi-domain

4. ❌ Forget to log domain access
   - Critical for audit trail
   - Shows who accessed what domain

---

**Dokumen ini dibuat:** November 4, 2026  
**Format:** Markdown Technical Documentation  
**Audience:** Backend developers, frontend developers  
**Versi:** 1.0
