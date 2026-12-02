# Roles dan Permissions Guide - Legal Document Review

## Daftar Isi

1. [Overview Roles](#overview-roles)
2. [5 Roles dalam Sistem](#5-roles-dalam-sistem)
3. [Cara Mengaktifkan Role (Development)](#cara-mengaktifkan-role-development)
4. [Cara Mengaktifkan Role (Production)](#cara-mengaktifkan-role-production)
5. [Permissions per Role (Detailed)](#permissions-per-role-detailed)
6. [Authorization Flow](#authorization-flow)
7. [Token Management](#token-management)
8. [Best Practices](#best-practices)

---

## Overview Roles

### Authentication vs Authorization

```
AUTHENTICATION: Siapa kamu?
  ↓
  Token: "dev-compliance-token"
  User: Compliance Officer

AUTHORIZATION: Apa yang boleh kamu lakukan?
  ↓
  Role: COMPLIANCE_OFFICER
  Permissions: [upload, analyze, review, dashboard, export, approval_decision]
```

### Role-Based Access Control (RBAC)

```
Request → Bearer Token → Identify User → Check Role → Authorize Action
            ↓
        "dev-compliance-token"
            ↓
        Role: COMPLIANCE_OFFICER
            ↓
        Can do: upload? YES → Allow
        Can do: approve? NO → Deny (403 Forbidden)
```

---

## 5 Roles dalam Sistem

### **1. COMPLIANCE OFFICER** 👨‍💼

**Deskripsi:** Operational manager yang menjalankan sistem sehari-hari.

**Responsibilities:**
- Upload peraturan/artikel ke Knowledge_Base
- Upload kontrak untuk direview
- Trigger analisis
- Monitor dashboard KPI
- Export reports
- Maintenance sistem (config, reindex)

**Permission Level:** HIGHEST (semua fitur akses)

**Use Case:**
```
1. Upload UU 8/1997 ke Knowledge_Base
2. Upload Kontrak NDA.docx untuk direview
3. Trigger analysis: POST /contracts/{id}/analyze
4. View dashboard metrics
5. Export audit report PDF
```

---

### **2. LEGAL COUNSEL** ⚖️

**Deskripsi:** Senior legal officer dengan authority final untuk approval decisions.

**Responsibilities:**
- **FINAL APPROVAL DECISION** (approve/reject/request-revision)
- Kurasi Knowledge_Base (maintain regulation status)
- Override/adjust findings jika diperlukan
- Audit trail & compliance review

**Permission Level:** HIGHEST (approval-scoped, curation)

**Use Case:**
```
1. Review Approval Summary
2. Check all Red/Yellow findings validated
3. APPROVE dokumen (atau REJECT / REQUEST-REVISION)
4. Status berubah ke "Selesai"
5. Approver name + timestamp dicatat
```

---

### **3. LEGAL (Review Team)** 📋

**Deskripsi:** Tim legal domain yang melakukan review per-clause.

**Responsibilities:**
- Review per-Clause findings
- Validate risk classification (Red/Yellow/Green)
- Accept/Reject individual findings
- Provide feedback & reasoning
- Collaborate dengan Finance/Tax pada cross-domain findings

**Permission Level:** MEDIUM (review-scoped, finding-level actions)

**Use Case:**
```
1. View Contract side-by-side review
2. See: Risk_Classification, Finding, Citation, Redline
3. Accept/Reject each finding (legal domain)
4. Provide feedback reason (max 5000 char)
5. Accept/Reject redline proposal
```

---

### **4. FINANCE** 💰

**Deskripsi:** Tim finance yang me-review klausul finansial/liability.

**Responsibilities:**
- Review financial/liability clauses
- Validate findings dalam domain finance
- Accept/Reject finance-related findings
- Collaborate dengan Legal & Tax pada findings cross-domain

**Permission Level:** MEDIUM (review-scoped, finance-domain-only)

**Use Case:**
```
1. View Contract side-by-side review (filtered: finance clauses)
2. See: Liability limits, payment terms, financial penalties
3. Accept/Reject finance findings ONLY
4. Cannot act on Legal/Tax findings
5. Provide feedback
```

---

### **5. TAX** 🏛️

**Deskripsi:** Tim tax yang me-review klausul tax-related.

**Responsibilities:**
- Review tax-related clauses
- Validate findings dalam domain tax
- Accept/Reject tax-related findings
- Collaborate dengan Legal & Finance pada findings cross-domain

**Permission Level:** MEDIUM (review-scoped, tax-domain-only)

**Use Case:**
```
1. View Contract side-by-side review (filtered: tax clauses)
2. See: Tax obligations, withholding, compliance requirements
3. Accept/Reject tax findings ONLY
4. Cannot act on Legal/Finance findings
5. Provide feedback
```

---

## Cara Mengaktifkan Role (Development)

### Setup Development Tokens

Development tokens adalah static tokens yang seeded saat app start. Setiap token punya role assignment.

#### **1. Default Development Tokens**

File: `backend/.env`

```bash
# Default seeded tokens (development only)
APP_DEV_TOKEN_COMPLIANCE_OFFICER=dev-compliance-token
APP_DEV_TOKEN_LEGAL_COUNSEL=dev-legal-counsel-token
APP_DEV_TOKEN_LEGAL=dev-legal-token
APP_DEV_TOKEN_FINANCE=dev-finance-token
APP_DEV_TOKEN_TAX=dev-tax-token
```

**Default roles sudah seeded** saat `APP_ENVIRONMENT=development`.

#### **2. Start Backend dengan Development Mode**

```bash
cd backend
export APP_ENVIRONMENT=development
uv run uvicorn app.main:app --reload
```

✓ 5 tokens otomatis registered dengan role mapping.

#### **3. Gunakan Token di Frontend**

Buka http://localhost:3000

```
Top Bar:
  Token field: [dev-compliance-token]
                              ↓ Paste
  → Click "Set Token"
  → Authorization header: Bearer dev-compliance-token
```

#### **4. Verify Role di Browser Console**

```javascript
// Check localStorage
console.log(localStorage.getItem('token'));
// Output: "dev-compliance-token"

// All endpoints now include:
// Authorization: Bearer dev-compliance-token
```

---

### Role-Token Mapping (Development)

| Token | Role | Permissions |
|-------|------|-------------|
| `dev-compliance-token` | COMPLIANCE_OFFICER | All endpoints |
| `dev-legal-counsel-token` | LEGAL_COUNSEL | Approval + curation |
| `dev-legal-token` | LEGAL | Review + validation |
| `dev-finance-token` | FINANCE | Review (finance) + validation |
| `dev-tax-token` | TAX | Review (tax) + validation |

---

## Cara Mengaktifkan Role (Production)

### Production Authentication (Real Implementation)

Production menggunakan authentication provider yang real (bukan static tokens).

#### **Option 1: JWT + OAuth2 (Recommended)**

```python
# backend/app/auth/jwt_provider.py

from jose import JWTError, jwt
from datetime import datetime, timedelta

class JWTProvider:
    def __init__(self, secret_key: str, algorithm: str = "HS256"):
        self.secret_key = secret_key
        self.algorithm = algorithm
    
    def create_token(self, data: dict, expires_delta: timedelta | None = None):
        """Create JWT token dengan role claims"""
        to_encode = data.copy()
        if expires_delta:
            expire = datetime.utcnow() + expires_delta
        else:
            expire = datetime.utcnow() + timedelta(hours=24)
        
        to_encode.update({"exp": expire})
        encoded_jwt = jwt.encode(
            to_encode,
            self.secret_key,
            algorithm=self.algorithm
        )
        return encoded_jwt
    
    def verify_token(self, token: str) -> dict:
        """Verify JWT dan extract claims"""
        try:
            payload = jwt.decode(
                token,
                self.secret_key,
                algorithms=[self.algorithm]
            )
            user_id: str = payload.get("sub")
            role: str = payload.get("role")
            
            if user_id is None or role is None:
                raise JWTError("Invalid token claims")
            
            return {
                "user_id": user_id,
                "role": role,
                "permissions": self.get_role_permissions(role)
            }
        except JWTError:
            raise
```

#### **Option 2: AWS Cognito**

```python
# backend/app/auth/cognito_provider.py

import boto3
from botocore.exceptions import ClientError

class CognitoProvider:
    def __init__(self, user_pool_id: str, client_id: str, region: str):
        self.cognito = boto3.client('cognito-idp', region_name=region)
        self.user_pool_id = user_pool_id
        self.client_id = client_id
    
    def authenticate(self, username: str, password: str):
        """Authenticate user via Cognito"""
        try:
            response = self.cognito.admin_initiate_auth(
                UserPoolId=self.user_pool_id,
                ClientId=self.client_id,
                AuthFlow='ADMIN_NO_SRP_AUTH',
                AuthParameters={
                    'USERNAME': username,
                    'PASSWORD': password,
                }
            )
            
            id_token = response['AuthenticationResult']['IdToken']
            access_token = response['AuthenticationResult']['AccessToken']
            
            # Extract role from ID token
            user_info = self.cognito.get_user(AccessToken=access_token)
            role = self.extract_role_from_attributes(user_info['UserAttributes'])
            
            return {
                'access_token': access_token,
                'id_token': id_token,
                'role': role
            }
        except ClientError as e:
            raise AuthenticationError(str(e))
```

#### **Option 3: SAML (Enterprise)**

```python
# backend/app/auth/saml_provider.py

from onelogin.saml2.auth import OneLogin_Saml2_Auth

class SAMLProvider:
    def __init__(self, settings: dict):
        self.settings = settings
    
    def authenticate(self, saml_response: str):
        """Authenticate via SAML"""
        auth = OneLogin_Saml2_Auth(
            self.create_request(),
            self.settings
        )
        
        auth.process_response()
        
        if auth.is_authenticated():
            attributes = auth.get_attributes()
            user_email = auth.get_nameid()
            role = attributes.get('role', ['LEGAL'])[0]
            
            return {
                'user_email': user_email,
                'role': role,
                'name': attributes.get('displayName', [user_email])[0]
            }
        else:
            raise AuthenticationError("SAML authentication failed")
```

### Production Setup

#### **1. Environment Variables**

```bash
# .env.prod
APP_ENVIRONMENT=production
APP_JWT_SECRET_KEY=very-secure-random-key-min-32-chars

# Or Cognito
AWS_COGNITO_USER_POOL_ID=ap-southeast-1_xxxxx
AWS_COGNITO_CLIENT_ID=xxxxx
AWS_REGION=ap-southeast-1

# Or SAML
SAML_ENABLED=true
SAML_METADATA_URL=https://idp.company.com/metadata
```

#### **2. Backend Middleware**

```python
# backend/app/middleware/auth.py

from fastapi import HTTPException, Depends
from fastapi.security import HTTPBearer, HTTPAuthCredential

security = HTTPBearer()

async def get_current_user(credentials: HTTPAuthCredential = Depends(security)):
    """Extract user dari Bearer token"""
    token = credentials.credentials
    
    try:
        user = auth_provider.verify_token(token)
    except Exception as e:
        raise HTTPException(
            status_code=401,
            detail="Invalid authentication credentials"
        )
    
    return user

async def require_role(*allowed_roles: str):
    """Check jika user punya required role"""
    async def check_role(user: dict = Depends(get_current_user)):
        if user['role'] not in allowed_roles:
            raise HTTPException(
                status_code=403,
                detail="Insufficient permissions"
            )
        return user
    return check_role
```

#### **3. Endpoint Protection**

```python
# backend/app/api/contracts.py

from app.middleware.auth import require_role

@app.post("/contracts/{id}/analyze")
async def analyze_contract(
    id: str,
    user: dict = Depends(require_role("COMPLIANCE_OFFICER", "LEGAL_COUNSEL"))
):
    """Hanya COMPLIANCE_OFFICER & LEGAL_COUNSEL bisa trigger analysis"""
    return analysis_engine.analyze(id)

@app.post("/contracts/{id}/approval-decision")
async def approve_contract(
    id: str,
    decision: dict,
    user: dict = Depends(require_role("LEGAL_COUNSEL"))
):
    """Hanya LEGAL_COUNSEL bisa approve"""
    return approval_service.decide(id, decision, approved_by=user['id'])

@app.post("/findings/{id}/validation")
async def validate_finding(
    id: str,
    validation: dict,
    user: dict = Depends(require_role("LEGAL", "FINANCE", "TAX"))
):
    """LEGAL, FINANCE, TAX bisa validate findings"""
    return validation_service.validate(id, validation, validated_by=user['id'])
```

---

## Permissions per Role (Detailed)

### Complete Permission Matrix

| Endpoint | Method | COMPLIANCE_OFFICER | LEGAL_COUNSEL | LEGAL | FINANCE | TAX |
|----------|--------|-------------------|---------------|-------|---------|-----|
| `/contracts` | POST (upload) | ✓ | ✗ | ✗ | ✗ | ✗ |
| `/contracts/{id}/analyze` | POST | ✓ | ✓ | ✗ | ✗ | ✗ |
| `/contracts/{id}/review` | GET | ✓ | ✓ | ✓ | ✓ | ✓ |
| `/contracts/{id}/approval` | GET | ✓ | ✓ | ✗ | ✗ | ✗ |
| `/contracts/{id}/approval-decision` | POST | ✗ | ✓ | ✗ | ✗ | ✗ |
| `/findings/{id}/validation` | POST | ✗ | ✗ | ✓ | ✓ | ✓ |
| `/findings/{id}/feedback` | POST | ✗ | ✗ | ✓ | ✓ | ✓ |
| `/redlines/{id}/decision` | POST | ✗ | ✗ | ✓ | ✓ | ✓ |
| `/ingestion/regulations` | POST | ✓ | ✗ | ✗ | ✗ | ✗ |
| `/regulations/{id}/status` | PATCH | ✓ | ✓ | ✗ | ✗ | ✗ |
| `/dashboard` | GET | ✓ | ✓ | ✗ | ✗ | ✗ |
| `/dashboard/kpi` | GET | ✓ | ✓ | ✗ | ✗ | ✗ |
| `/contracts/{id}/audit-report` | POST | ✓ | ✗ | ✗ | ✗ | ✗ |
| `/admin/reindex-regulations` | POST | ✓ | ✗ | ✗ | ✗ | ✗ |
| `/integrations/legal-knowledge-api/config` | POST | ✓ | ✗ | ✗ | ✗ | ✗ |
| `/audit-log` | GET | ✓ | ✓ | ✓ | ✓ | ✓ |

### Per-Role Action Detail

#### **COMPLIANCE_OFFICER Permissions**

```
✓ Document Management
  ├─ POST /contracts (Upload)
  ├─ POST /contracts/{id}/analyze (Trigger analysis)
  ├─ GET /contracts (List)
  └─ GET /contracts/{id} (View detail)

✓ Knowledge Management
  ├─ POST /ingestion/regulations (Upload regulations)
  ├─ POST /ingestion/articles (Upload articles)
  ├─ GET /regulations (List regulations)
  └─ GET /regulations/{id} (View regulation)

✓ System Configuration
  ├─ POST /integrations/legal-knowledge-api/config (Config Aturan.org)
  ├─ POST /admin/reindex-regulations (Reindex)
  ├─ POST /taxonomy/categories (Manage Document_Category)
  └─ PATCH /taxonomy/categories/{id}

✓ Reporting
  ├─ GET /dashboard
  ├─ GET /dashboard/kpi
  ├─ POST /dashboard/kpi/export (CSV/PDF)
  └─ POST /contracts/{id}/audit-report (Export report)

✓ Monitoring
  └─ GET /audit-log (Full access)

✗ CANNOT:
  ├─ Approve contracts (approval-decision)
  ├─ Validate findings
  └─ Make legal judgments
```

#### **LEGAL_COUNSEL Permissions**

```
✓ Approval & Decisions
  ├─ GET /contracts/{id}/approval-summary
  ├─ POST /contracts/{id}/approval-decision (APPROVE/REJECT/REQUEST-REVISION)
  └─ Approval history & audit

✓ Knowledge Curation
  ├─ PATCH /regulations/{id}/status (Change Aktif/Diubah/Dicabut)
  └─ GET /regulations (Full list)

✓ Viewing & Analysis
  ├─ GET /contracts/{id}/review (View side-by-side)
  ├─ GET /contracts/{id}/approval (View approval summary)
  ├─ GET /dashboard
  └─ GET /audit-log

✗ CANNOT:
  ├─ Upload contracts
  ├─ Trigger analysis
  ├─ Upload regulations
  ├─ Validate individual findings (that's Legal/Finance/Tax)
  └─ System maintenance
```

#### **LEGAL Permissions (Review Team)**

```
✓ Finding Review
  ├─ GET /contracts/{id}/review
  ├─ POST /findings/{id}/validation (Accept/Reject/Revise)
  ├─ POST /findings/{id}/feedback (Max 5000 char)
  └─ POST /redlines/{id}/decision (Accept/Reject redline)

✓ Collaboration
  ├─ View findings validated by Finance/Tax
  └─ Provide cross-domain feedback

✓ Audit Trail
  └─ GET /audit-log (Own actions)

✗ CANNOT:
  ├─ Approve contracts (only Legal Counsel)
  ├─ Upload contracts
  ├─ Trigger analysis
  ├─ Access Finance/Tax specific findings (scope-restricted)
  ├─ System configuration
  └─ Dashboard metrics
```

#### **FINANCE Permissions**

```
✓ Finding Review (Finance Domain)
  ├─ GET /contracts/{id}/review (Filtered: finance clauses only)
  ├─ POST /findings/{id}/validation (Finance findings only)
  ├─ POST /findings/{id}/feedback
  └─ POST /redlines/{id}/decision

✓ Domain Scope
  ├─ Access: Liability, Payment terms, Financial penalties
  ├─ Restricted from: Legal-specific, Tax-specific findings
  └─ Cannot override findings from other domains

✓ Audit Trail
  └─ GET /audit-log (Own actions)

✗ CANNOT:
  ├─ Approve contracts
  ├─ Validate Legal/Tax findings
  ├─ Upload/manage documents
  ├─ System configuration
  └─ Dashboard metrics
```

#### **TAX Permissions**

```
✓ Finding Review (Tax Domain)
  ├─ GET /contracts/{id}/review (Filtered: tax clauses only)
  ├─ POST /findings/{id}/validation (Tax findings only)
  ├─ POST /findings/{id}/feedback
  └─ POST /redlines/{id}/decision

✓ Domain Scope
  ├─ Access: Tax obligations, Withholding, Compliance
  ├─ Restricted from: Legal-specific, Finance-specific findings
  └─ Cannot override findings from other domains

✓ Audit Trail
  └─ GET /audit-log (Own actions)

✗ CANNOT:
  ├─ Approve contracts
  ├─ Validate Legal/Finance findings
  ├─ Upload/manage documents
  ├─ System configuration
  └─ Dashboard metrics
```

---

## Authorization Flow

### Step-by-Step Flow

```
1. User Login (Production)
   ├─ Username + Password
   └─ → Auth Provider (JWT/Cognito/SAML)
        ↓
        Token + Role Claims

2. User Sets Token (Frontend)
   ├─ Token field → "Bearer XYZ"
   └─ localStorage: token

3. Frontend sends Request
   ├─ GET /contracts/{id}
   └─ Header: Authorization: Bearer XYZ

4. Backend Receives Request
   ├─ Extract token from header
   └─ Verify & decode token

5. Identify User
   ├─ Token valid? YES → Continue
   ├─ Expired? NO → Reject (401)
   └─ Tampered? NO → Reject (401)

6. Extract Role Claims
   ├─ user.role = "COMPLIANCE_OFFICER"
   ├─ user.permissions = [upload, analyze, review, ...]
   └─ user.id = "user-12345"

7. Check Endpoint Permission
   ├─ Required role: ["COMPLIANCE_OFFICER"]
   ├─ User role: "COMPLIANCE_OFFICER"
   ├─ Match? YES → Allow
   └─ Match? NO → Deny (403)

8. Execute Action
   ├─ Process request
   ├─ Record to Audit_Log (user_id, action, timestamp)
   └─ Return response

9. Response to Frontend
   ├─ Status 200 OK + data
   └─ OR Status 401/403 + error message
```

### Code Example: Endpoint Protection

```python
# backend/app/api/contracts.py

from fastapi import APIRouter, Depends, HTTPException
from app.middleware.auth import get_current_user, require_role

router = APIRouter()

@router.post("/contracts/{id}/analyze")
async def analyze_contract(
    id: str,
    user: dict = Depends(require_role("COMPLIANCE_OFFICER"))
):
    """
    Only COMPLIANCE_OFFICER can trigger analysis.
    
    Flow:
    1. get_current_user: Verify token, extract claims
    2. require_role("COMPLIANCE_OFFICER"): Check if user.role in ["COMPLIANCE_OFFICER"]
    3. If not: raise HTTPException(403, "Insufficient permissions")
    4. If yes: Execute analyze_contract
    """
    
    # At this point, user is COMPLIANCE_OFFICER
    contract = await get_contract(id)
    
    # Trigger analysis
    analysis = await analysis_engine.analyze(contract)
    
    # Log to Audit_Log
    await audit_log.record(
        event_type="ANALYSIS_STARTED",
        user_id=user['id'],
        resource_id=id,
        timestamp=now()
    )
    
    return analysis


@router.post("/contracts/{id}/approval-decision")
async def approve_contract(
    id: str,
    decision: ApprovalDecisionRequest,
    user: dict = Depends(require_role("LEGAL_COUNSEL"))  # Only LEGAL_COUNSEL
):
    """
    Only LEGAL_COUNSEL can make approval decisions.
    """
    
    if decision.decision not in ["approved", "rejected", "requested_revision"]:
        raise HTTPException(400, "Invalid decision")
    
    # Update status
    await contract_service.set_status(id, decision.decision)
    
    # Record approval
    await audit_log.record(
        event_type="APPROVAL_DECISION",
        user_id=user['id'],
        resource_id=id,
        decision=decision.decision,
        timestamp=now()
    )
    
    return {"status": decision.decision, "approved_by": user['id']}
```

---

## Token Management

### Development Token Management

#### **1. Add New Development Token**

File: `backend/.env`

```bash
# Add new token
APP_DEV_TOKEN_NEW_ROLE=dev-new-role-token
```

#### **2. Backend Code (auto-registers)**

```python
# backend/app/startup.py

@app.on_event("startup")
async def startup_event():
    if settings.APP_ENVIRONMENT == "development":
        # Read all APP_DEV_TOKEN_* from .env
        for key, value in settings.__dict__.items():
            if key.startswith("APP_DEV_TOKEN_"):
                role = key.replace("APP_DEV_TOKEN_", "")
                auth_service.register_dev_token(value, role)
```

---

### Production Token Management

#### **1. JWT Token Lifecycle**

```
Issue Token:
  ├─ User authenticates (username/password, OAuth, SAML)
  ├─ Server creates JWT: {sub: user_id, role: "LEGAL_COUNSEL", exp: ...}
  ├─ Server signs JWT with secret key
  └─ Return JWT to client

Use Token:
  ├─ Client stores JWT in localStorage
  ├─ Client sends: Authorization: Bearer <JWT>
  └─ Server verifies signature & exp

Refresh Token:
  ├─ When JWT expires (usually 24-48h)
  ├─ Client sends: POST /auth/refresh with refresh_token
  ├─ Server validates refresh_token
  └─ Server issues new JWT

Revoke Token:
  ├─ User logout: DELETE /auth/logout
  ├─ Server blacklists JWT (or removes refresh_token)
  └─ Token no longer valid
```

#### **2. Token Rotation (Best Practice)**

```bash
# Every 24 hours automatically
1. Access Token expires (24h)
2. Frontend uses Refresh Token to get new Access Token
3. New Access Token issued (24h validity)
4. User continues work without re-login
5. If Refresh Token expires (7-30 days) → Must login again
```

---

## Best Practices

### ✓ DO:

1. **Use Principle of Least Privilege**
   ```
   ✓ LEGAL can only validate Legal findings
   ✓ FINANCE can only validate Finance findings
   ✓ LEGAL_COUNSEL only for final approval
   ```

2. **Audit Everything**
   ```
   ✓ Log user_id, action, timestamp
   ✓ Immutable audit log (append-only)
   ✓ No log deletion/modification
   ```

3. **Token Security**
   ```
   ✓ Store tokens securely (localStorage with HttpOnly flag in prod)
   ✓ Always use HTTPS in production
   ✓ Rotate tokens regularly (24-48h)
   ✓ Never log token values
   ```

4. **Role Validation on Backend**
   ```
   ✓ Always check authorization server-side
   ✓ Never trust client-side role checks alone
   ✓ Every endpoint validates role
   ```

5. **Graceful Permission Denial**
   ```
   ✓ 403 Forbidden: "You don't have permission to access this resource"
   ✓ NOT: "You are FINANCE, can't do this admin action" (leaks info)
   ✓ Log all denied access attempts
   ```

### ✗ DON'T:

1. ❌ Hardcode roles in frontend
   ```
   ❌ const role = localStorage.getItem('role')
        if (role === 'LEGAL_COUNSEL') show_button()
   
   ✓ Always server-validate first
   ```

2. ❌ Store sensitive tokens in localStorage unencrypted
   ```
   ❌ localStorage.setItem('token', token)
   
   ✓ Use HttpOnly cookies (in production)
   ✓ Or encrypted localStorage with rotation
   ```

3. ❌ Trust client-side role checks for sensitive actions
   ```
   ❌ POST /contracts/{id}/approve (no server-side check)
   
   ✓ Always server-validate role before executing
   ```

4. ❌ Mix authentication and authorization
   ```
   ❌ User authenticated? → Can do anything
   
   ✓ User authenticated? → Check role
              → Check specific permission
              → Check resource ownership
   ```

5. ❌ Log tokens or sensitive credentials
   ```
   ❌ audit_log.record(event="auth", token=token)
   
   ✓ audit_log.record(event="auth", user_id=user_id, timestamp=...)
   ```

---

## Troubleshooting

### "401 Unauthorized"

**Problem:** Token invalid/expired/missing

**Solutions:**
```
1. Check token is set in frontend
   → Top bar Token field filled?

2. Check token value
   → console.log(localStorage.getItem('token'))
   
3. Verify token format
   → Should be "Bearer <token>" in header
   
4. Check token expiry
   → jwt.decode(token) → check "exp" claim
   
5. Restart backend
   → Token registration might be stale
```

### "403 Forbidden"

**Problem:** User authenticated but lacks permission

**Solutions:**
```
1. Verify user role
   → Backend logs: user.role = ?
   
2. Check endpoint requirements
   → This endpoint requires: ["LEGAL_COUNSEL"]
   → User role: "LEGAL"
   → Mismatch!
   
3. Use correct token
   → Using LEGAL token?
   → Switch to LEGAL_COUNSEL token
   
4. Check if action is role-restricted
   → Some actions are domain-scoped
   → E.g., FINANCE can't validate LEGAL findings
```

### "Role Not Found"

**Problem:** Development token not registered

**Solutions:**
```
1. Check .env file
   → APP_DEV_TOKEN_<ROLE>=<token> exists?
   
2. Restart backend
   → Tokens registered on startup
   
3. Check logs
   → Backend startup logs should show registered tokens
   
4. Verify APP_ENVIRONMENT
   → APP_ENVIRONMENT=development?
   → Dev tokens only in development mode
```

---

## Role Change Management (Production)

### How to Change User Role

```
Scenario: Promote user from LEGAL → LEGAL_COUNSEL

1. Update User in Auth System
   ├─ Cognito: Update "role" attribute
   ├─ SAML: Request IdP to update role
   └─ JWT: User must re-authenticate

2. User Sessions
   ├─ Old token still valid until expiry
   ├─ No immediate effect
   ├─ Next token refresh: New role active
   
3. Force Immediate Effect
   ├─ Option A: Revoke old tokens
   ├─ Option B: User logout + login
   └─ Option C: Wait for token refresh (24h)

4. Audit Trail
   ├─ Log role change: WHO, WHEN, NEW_ROLE
   ├─ All actions under old role stay as-is
   └─ New role takes effect next auth
```

---

**Dokumen ini dibuat:** November 4, 2026  
**Format:** Markdown Technical Documentation  
**Audience:** Developers, System Administrators, Team Leads  
**Versi:** 1.0
