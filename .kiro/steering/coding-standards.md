---
inclusion: auto
name: coding-standards
description: Read before writing code to follow project conventions, timezone handling, and style guidelines
---

# Coding Standards for Legal Document Review

## Timezone Handling

**Critical**: All timestamps in the system must be timezone-aware and consistently handled across backend and frontend.

### Design Principle
- **Database**: All timestamps stored as UTC with `TIMESTAMP(timezone=True)` in PostgreSQL
- **Backend**: Process times in UTC internally, convert to UTC+7 for display/logging
- **Frontend**: Receive UTC ISO-8601 strings from API, convert to UTC+7 for display
- **Deployment**: UTC+7 (Asia/Jakarta, Indonesia timezone)

### Backend (Python)

#### Creating Timestamps
```python
import datetime
from app.timezone import get_utc_now, to_display_timezone, format_display

# ✅ CORRECT: Use UTC for storage
timestamp = datetime.datetime.now(datetime.UTC)

# ✅ CORRECT: Using utility function (recommended)
from app.timezone import get_utc_now
timestamp = get_utc_now()

# ❌ WRONG: No timezone
timestamp = datetime.datetime.now()  # naive datetime!

# ❌ WRONG: Using local timezone
import time
timestamp = datetime.datetime.fromtimestamp(time.time())  # OS-dependent!
```

#### Converting for Display
```python
from app.timezone import to_display_timezone, format_display

# In logs or debugging
timestamp_utc = datetime.datetime.now(datetime.UTC)
timestamp_display = to_display_timezone(timestamp_utc)
print(format_display(timestamp_utc))  # "15 Jan 2024, 17:30:45"
```

#### Database Operations
```python
# ✅ CORRECT: Using timezone-aware datetime
from sqlalchemy import func as sa_func
import datetime

class MyModel(Base):
    created_at: Mapped[datetime.datetime] = mapped_column(
        TIMESTAMP(timezone=True, precision=3),
        nullable=False,
        server_default=sa_func.now(),  # PostgreSQL now() returns UTC
    )
```

#### Accepting Timestamps from API
```python
from pydantic import Field
import datetime
from typing import Annotated

@router.get("/documents")
def list_documents(
    date_from: Annotated[
        datetime.datetime | None,
        Query(description="ISO-8601 UTC string (e.g., '2024-01-15T10:30:00Z')")
    ] = None,
):
    # Input is already UTC, no conversion needed
    # Comparison against database timestamps works directly
    pass
```

### Frontend (Vue 3 + TypeScript)

#### Using Timezone Utilities
```typescript
import { 
  formatUtcToDisplay,
  formatUtcToDisplayDate,
  formatUtcToDisplayTime,
  formatIsoToDateInput,
  parseLocalDateToUtcIso
} from '@/utils/timezone';

// ✅ CORRECT: Display UTC ISO strings from API
const isoString = "2024-01-15T10:30:45.123Z";
const displayText = formatUtcToDisplay(isoString);  // "15 Jan 2024, 17:30:45"

// ✅ CORRECT: Format for date picker input
const dateInput = formatIsoToDateInput(isoString);  // "2024-01-15"
```

#### Displaying Timestamps in Components
```vue
<template>
  <!-- ✅ CORRECT: Use formatUtcToDisplay for UTC strings from API -->
  <div>
    <p>Uploaded: {{ formatUtcToDisplay(document.upload_timestamp) }}</p>
    <p>Completed: {{ formatUtcToDisplay(document.completed_timestamp) }}</p>
  </div>
</template>

<script setup lang="ts">
import { formatUtcToDisplay, formatUtcToDisplayDate } from '@/utils/timezone';

interface Contract {
  id: string;
  upload_timestamp: string;  // ISO-8601 UTC from API
  completed_timestamp?: string;  // ISO-8601 UTC from API
}

const props = defineProps<{ document: Contract }>();
</script>
```

#### Date Input Fields (Ingestion, Precedents)
```vue
<template>
  <input 
    v-model="dateInput" 
    type="text" 
    placeholder="YYYY-MM-DD"
  />
  <button @click="submitDate">Submit</button>
</template>

<script setup lang="ts">
import { ref } from 'vue';
import { parseLocalDateToUtcIso, formatIsoToDateInput } from '@/utils/timezone';

const dateInput = ref<string>('');

// When loading existing date from API
onMounted(() => {
  if (regulation.tanggal_berlaku) {
    // Convert UTC ISO to input format (YYYY-MM-DD in display timezone)
    dateInput.value = formatIsoToDateInput(regulation.tanggal_berlaku) || '';
  }
});

// When submitting to API
async function submitDate() {
  // Convert input (YYYY-MM-DD) to UTC ISO string
  const utcIsoString = parseLocalDateToUtcIso(dateInput.value);
  
  await api.post('/regulations', {
    tanggal_berlaku: utcIsoString  // Send UTC ISO string to API
  });
}
</script>
```

#### ❌ DON'T DO THIS

```typescript
// ❌ WRONG: Using browser Date() without timezone handling
const now = new Date();  // Depends on browser's local timezone!
const isoString = now.toISOString();  // May be unexpected timezone

// ❌ WRONG: Manual string parsing without timezone library
const dateString = "2024-01-15";
const parts = dateString.split('-');
const date = new Date(parts[0], parts[1] - 1, parts[2]);  // Browser timezone!

// ❌ WRONG: Displaying UTC timestamps without conversion
<div>{{ apiResponse.timestamp }}</div>  // Shows UTC, not display timezone!
```

### Alembic Migrations

#### Migration Timestamps
```python
# In migration files, always use timezone-aware timestamps
sa.Column(
    "created_at",
    postgresql.TIMESTAMP(timezone=True, precision=3),
    server_default=sa.func.now(),  # PostgreSQL UTC
    nullable=False,
)
```

#### Configuration
- **alembic.ini**: `timezone = UTC` (line 18) ✅ Already set correctly
- This tells Alembic how to interpret timestamps when reading from DB

## Summary Table

| Context | Timezone | Library/Tool | Example |
|---------|----------|--------------|---------|
| **Backend Code** | UTC | `datetime.UTC` | `datetime.datetime.now(datetime.UTC)` |
| **Backend Display** | UTC+7 | `app.timezone` | `format_display(dt)` → "15 Jan 2024, 17:30:45" |
| **Database** | UTC | PostgreSQL | `TIMESTAMP(timezone=True)` + `now()` |
| **API Requests** | UTC (ISO-8601) | JSON | `"2024-01-15T10:30:45.123Z"` |
| **Frontend Display** | UTC+7 | `date-fns-tz` | `formatUtcToDisplay(iso)` → "15 Jan 2024, 17:30:45" |
| **Frontend Input** | UTC+7 (then UTC) | `date-fns-tz` | User enters "2024-01-15" → sends UTC ISO to API |

## Testing Timezone Code

### Backend Unit Tests
```python
import datetime
from app.timezone import to_display_timezone, format_display

def test_utc_to_display_timezone():
    utc_time = datetime.datetime(2024, 1, 15, 10, 30, 45, tzinfo=datetime.UTC)
    display_time = to_display_timezone(utc_time)
    
    assert display_time.hour == 17  # UTC+7 is 7 hours ahead
    assert display_time.day == 15
    assert display_time.month == 1
    
    formatted = format_display(utc_time)
    assert "15" in formatted and "17" in formatted
```

### Frontend Component Tests
```typescript
import { formatUtcToDisplay, parseLocalDateToUtcIso } from '@/utils/timezone';

describe('Timezone Utils', () => {
  it('should convert UTC to display timezone', () => {
    const utcString = '2024-01-15T10:30:45.123Z';
    const display = formatUtcToDisplay(utcString);
    
    expect(display).toContain('15 Jan 2024');
    expect(display).toContain('17:30:45');  // UTC+7
  });

  it('should parse local date to UTC ISO', () => {
    const localDate = '2024-01-15';
    const utcIso = parseLocalDateToUtcIso(localDate);
    
    expect(utcIso).toContain('2024-01-15T');
    expect(utcIso).toContain('Z');  // UTC
  });
});
```

## Troubleshooting

### "Timestamp shows wrong time in UI"
1. Check that the API is returning UTC ISO-8601 strings (ending with 'Z' or '+00:00')
2. Use `formatUtcToDisplay()` or similar utility, not manual formatting
3. Check browser console for timezone conversion errors

### "Database stores wrong timestamp"
1. Ensure backend code uses `datetime.datetime.now(datetime.UTC)`, not `datetime.datetime.now()`
2. Check that column is defined as `TIMESTAMP(timezone=True)`
3. Verify PostgreSQL server is in UTC: `SELECT now();`

### "Date input not working in ingestion form"
1. Ensure you're using `parseLocalDateToUtcIso()` when submitting
2. Ensure you're using `formatIsoToDateInput()` when loading existing dates
3. Check that date input format is YYYY-MM-DD (case-sensitive)
