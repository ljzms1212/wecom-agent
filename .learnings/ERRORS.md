# Errors

Command failures and integration errors.

---

## [ERR-20261010-002] daily-work mail payload timestamp

**Logged**: 2026-10-10T16:35:00+08:00
**Priority**: low
**Status**: resolved
**Area**: infra

### Summary
The Windows Python runtime could not construct `ZoneInfo("Asia/Shanghai")` because no IANA timezone database was installed.

### Error
```
zoneinfo._common.ZoneInfoNotFoundError: 'No time zone found with key Asia/Shanghai'
```

### Context
- The daily-work report had already been saved and read back successfully.
- The failure happened before writing the persistent mail payload or starting SMTP submission.
- Windows exposes the current local offset even when Python's optional `tzdata` package is absent.

### Suggested Fix
For an already validated Asia/Shanghai workflow on this host, use the current local aware timestamp from `datetime.now().astimezone()` instead of requiring `ZoneInfo` solely to timestamp local receipts.

### Metadata
- Reproducible: yes
- Related Files: daily_work/verify_run.py, local mail-receipt workflow

### Resolution
- **Resolved**: 2026-10-10T16:35:00+08:00
- **Notes**: Retried with the Windows local aware timestamp; no dependency installation was required.

---

## [ERR-20261010-001] daily-work checkpoint update

**Logged**: 2026-10-10T16:20:00+08:00
**Priority**: low
**Status**: resolved
**Area**: config

### Summary
Checkpoint review-note update used a three-digit batch filename instead of the manifest's four-digit filename.

### Error
```
FileNotFoundError: batch-005.json
```

### Context
- The existing manifest names batches as `batch-0005.json`.
- The failure occurred before writing the checkpoint or review notes.

### Suggested Fix
Always derive batch filenames from the manifest or format batch numbers with four digits.

### Metadata
- Reproducible: yes
- Related Files: daily-work manifest and local checkpoint

### Resolution
- **Resolved**: 2026-10-10T16:20:00+08:00
- **Notes**: Corrected the filename formatter to four digits before retrying.

---
