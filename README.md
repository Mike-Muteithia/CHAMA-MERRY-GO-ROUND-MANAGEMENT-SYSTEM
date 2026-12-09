# Chama Merry-Go-Round Management System (Umoja Women's Chama)

A transparent, offline-capable, and accessible digital financial management platform designed around the needs of elderly rural Kenyan women participating in traditional merry-go-round Chamas.

## Key Capabilities
- **Elderly-First Accessibility:** High-contrast 3-card member self-check, >= 48px touch targets, English & Kiswahili switching (`SW | EN`), Web Speech API spoken balance/schedule announcements, and an interactive Basic-Phone USSD Simulator (`*384*10#`).
- **Financial & Shortfall Integrity:** Exact fixed-point `Decimal` KSh accounting, Cash-first + M-Pesa (with Daraja sandbox simulator), live expected vs. actual pool tracking, and strict locking of `Mark Completed` whenever a shortfall exists (Rule 19).
- **Governance & Security:** 5-role RBAC (`ADMIN`, `CHAIRPERSON`, `TREASURER`, `SECRETARY`, `MEMBER`), reversal-only immutable ledger corrections (Rule 15), Chairperson approval workflow for schedule swaps (Rule 13), anomaly alerts, bilingual simulated SMS outbox, and an immutable Audit Trail.
- **Offline-First Sync:** Service Worker caching with `localStorage` queueing and UUID-deduplicated `/api/contributions/sync` replay.

## Quick Setup (Ubuntu / WSL 2)
```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python seed.py
python run.py
```

Open `http://127.0.0.1:5000` (Web App) or `http://127.0.0.1:5000/ussd` (Basic-Phone USSD Simulator).

## Running Automated Tests (26 Tests Covering TC-01 through TC-18)
```bash
pytest -v
```

## Demo Credentials
| Role | Sample User | Member Number | Password / PIN |
| :--- | :--- | :--- | :--- |
| System Admin | System Administrator | `ADM-001` | `admin123` |
| Chairperson | Mama Wambui | `M-001` | `chair123` |
| Treasurer | Mama Rose Akinyi | `M-002` | `treas123` |
| Secretary | Mama Chebet | `M-003` | `sec123` |
| Ordinary Members | Mama Achieng – Mama Muthoni (M-004–M-010) | e.g. `M-005` | `1234` |
