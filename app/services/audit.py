import json
from datetime import timedelta
from typing import Any, Dict, List, Optional

from app import db
from app.models import AuditLog, Contribution, PayoutSchedule, utc_now


def log_audit(
    actor_id: int,
    action: str,
    entity_type: str,
    entity_id: int,
    old_value: Optional[Dict[str, Any]] = None,
    new_value: Optional[Dict[str, Any]] = None,
    reason: Optional[str] = None,
) -> AuditLog:
    """Stage an immutable AuditLog entry inside the active transaction."""
    entry = AuditLog(
        actor_id=actor_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        old_value_json=json.dumps(old_value, default=str) if old_value is not None else None,
        new_value_json=json.dumps(new_value, default=str) if new_value is not None else None,
        reason=reason,
    )
    db.session.add(entry)
    return entry


def detect_anomalies(chama_id: int) -> List[Dict[str, str]]:
    """Return Chairperson dashboard alerts for unusual financial activity."""
    alerts: List[Dict[str, str]] = []
    since_24h = utc_now() - timedelta(hours=24)

    # 1. Multiple reversals within 24 hours
    recent_reversals = (
        Contribution.query.filter(
            Contribution.chama_id == chama_id,
            Contribution.entry_type == "REVERSAL",
            Contribution.recorded_at >= since_24h,
        ).count()
    )
    if recent_reversals >= 2:
        alerts.append(
            {
                "level": "danger",
                "code": "FREQUENT_REVERSALS",
                "message_en": f"{recent_reversals} contribution reversals recorded in the last 24 hours. Please review the audit trail.",
                "message_sw": f"Marekebisho (reversals) {recent_reversals} yamerekodiwa ndani ya saa 24 zilizopita. Tafadhali kagua kumbukumbu za ukaguzi.",
            }
        )

    # 2. Active partially funded payouts (shortfalls)
    partial_slots = (
        PayoutSchedule.query.join(PayoutSchedule.cycle)
        .filter(
            PayoutSchedule.status == "PARTIALLY_FUNDED",
            PayoutSchedule.cycle.has(chama_id=chama_id, status="ACTIVE"),
        )
        .all()
    )
    for slot in partial_slots:
        alerts.append(
            {
                "level": "warning",
                "code": "PAYOUT_SHORTFALL",
                "message_en": (
                    f"Week {slot.position_number} payout for {slot.member.full_name} "
                    f"is partially funded and locked from completion until arrears are cleared."
                ),
                "message_sw": (
                    f"Malipo ya Wiki {slot.position_number} ya {slot.member.full_name} "
                    f"hayajakamilika na yamefungwa hadi madeni yalipwe."
                ),
            }
        )

    return alerts
