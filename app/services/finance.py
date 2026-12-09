from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func

from app import db
from app.models import (
    Chama,
    Contribution,
    Cycle,
    PayoutSchedule,
    ScheduleChangeRequest,
    User,
    utc_now,
)
from app.services.audit import log_audit
from app.services.notifications import (
    notify_contribution_receipt,
    notify_payout_disbursed,
    notify_schedule_swap,
)

ZERO = Decimal("0.00")
PARTICIPANT_ROLES = ("CHAIRPERSON", "TREASURER", "SECRETARY", "MEMBER")


class FinanceRuleError(ValueError):
    """Raised when an operation violates a Chama financial or governance rule."""


def _to_decimal(raw_amount: Any) -> Decimal:
    try:
        val = Decimal(str(raw_amount)).quantize(Decimal("0.01"))
    except (InvalidOperation, TypeError, ValueError):
        raise FinanceRuleError("Invalid monetary amount.")
    return val


def get_active_members(chama_id: int) -> List[User]:
    """Return active participating Chama members (excludes System Admin)."""
    return (
        User.query.filter(
            User.chama_id == chama_id,
            User.is_active.is_(True),
            User.role.in_(PARTICIPANT_ROLES),
        )
        .order_by(User.member_number.asc())
        .all()
    )


def get_active_cycle(chama_id: int) -> Optional[Cycle]:
    return (
        Cycle.query.filter_by(chama_id=chama_id, status="ACTIVE")
        .order_by(Cycle.cycle_id.desc())
        .first()
    )


def get_current_period_number(cycle: Cycle) -> int:
    """Return the lowest period number that is not yet COMPLETED (or last period)."""
    pending_slot = (
        PayoutSchedule.query.filter(
            PayoutSchedule.cycle_id == cycle.cycle_id,
            PayoutSchedule.status != "COMPLETED",
        )
        .order_by(PayoutSchedule.position_number.asc())
        .first()
    )
    if pending_slot:
        return pending_slot.position_number
    last_slot = (
        PayoutSchedule.query.filter_by(cycle_id=cycle.cycle_id)
        .order_by(PayoutSchedule.position_number.desc())
        .first()
    )
    return last_slot.position_number if last_slot else 1


def generate_receipt_code(prefix: str = "CHM") -> str:
    """Generate a unique sequential receipt code such as CHM-2026-0039."""
    year = utc_now().year
    seq = Contribution.query.count() + 1
    while True:
        candidate = f"{prefix}-{year}-{seq:04d}"
        if not Contribution.query.filter_by(reference_code=candidate).first():
            return candidate
        seq += 1


def get_period_summary(cycle_id: int, period_number: int) -> Dict[str, Any]:
    """Calculate expected pool, actual collected, shortfall, and member payment status."""
    cycle = db.session.get(Cycle, cycle_id)
    if not cycle:
        raise FinanceRuleError("Cycle not found.")

    chama = cycle.chama
    agreed_amt = Decimal(str(chama.contribution_amount))
    expected_pool = Decimal(str(cycle.expected_pool_amt))

    # Sum all PAYMENT (+amount) and REVERSAL (-amount) rows for this period
    raw_actual = (
        db.session.query(func.coalesce(func.sum(Contribution.amount), 0))
        .filter_by(cycle_id=cycle_id, period_number=period_number)
        .scalar()
    )
    actual_collected = Decimal(str(raw_actual)).quantize(Decimal("0.01"))
    shortfall = max(ZERO, expected_pool - actual_collected)

    # Per-member net paid in this period
    per_member_rows = (
        db.session.query(
            Contribution.member_id,
            func.coalesce(func.sum(Contribution.amount), 0).label("net_paid"),
        )
        .filter_by(cycle_id=cycle_id, period_number=period_number)
        .group_by(Contribution.member_id)
        .all()
    )
    paid_map = {
        row.member_id: Decimal(str(row.net_paid)).quantize(Decimal("0.01"))
        for row in per_member_rows
    }

    members = get_active_members(chama.chama_id)
    paid_members = []
    partial_members = []
    unpaid_members = []

    for m in members:
        net = paid_map.get(m.user_id, ZERO)
        if net >= agreed_amt:
            paid_members.append({"member": m, "paid": net, "balance": ZERO})
        elif net > ZERO:
            partial_members.append(
                {"member": m, "paid": net, "balance": agreed_amt - net}
            )
        else:
            unpaid_members.append({"member": m, "paid": ZERO, "balance": agreed_amt})

    schedule = PayoutSchedule.query.filter_by(
        cycle_id=cycle_id, position_number=period_number
    ).first()

    return {
        "cycle": cycle,
        "period_number": period_number,
        "agreed_amount": agreed_amt,
        "expected_pool": expected_pool,
        "actual_collected": actual_collected,
        "shortfall": shortfall,
        "is_fully_funded": actual_collected >= expected_pool,
        "paid_members": paid_members,
        "partial_members": partial_members,
        "unpaid_members": unpaid_members,
        "beneficiary_schedule": schedule,
    }


def get_member_summary(user_id: int, cycle_id: Optional[int] = None) -> Dict[str, Any]:
    """Return the exact numbers answering the core elderly-member design question."""
    member = db.session.get(User, user_id)
    if not member:
        raise FinanceRuleError("Member not found.")

    chama = member.chama
    agreed_amt = Decimal(str(chama.contribution_amount))
    cycle = db.session.get(Cycle, cycle_id) if cycle_id else get_active_cycle(chama.chama_id)

    if not cycle:
        return {
            "member": member,
            "chama": chama,
            "cycle": None,
            "total_contributed": ZERO,
            "expected_to_date": ZERO,
            "arrears": ZERO,
            "expected_payout": ZERO,
            "payout_schedule": None,
            "current_period": 0,
            "weeks_remaining": None,
            "weekly_statuses": [],
            "contributions": [],
            "past_payouts": [],
        }

    current_period = get_current_period_number(cycle)

    # Net contributed in this cycle
    raw_total = (
        db.session.query(func.coalesce(func.sum(Contribution.amount), 0))
        .filter_by(cycle_id=cycle.cycle_id, member_id=member.user_id)
        .scalar()
    )
    total_contributed = Decimal(str(raw_total)).quantize(Decimal("0.01"))

    # Per-period totals for visual W1..WN tracker
    period_rows = (
        db.session.query(
            Contribution.period_number,
            func.coalesce(func.sum(Contribution.amount), 0).label("net"),
        )
        .filter_by(cycle_id=cycle.cycle_id, member_id=member.user_id)
        .group_by(Contribution.period_number)
        .all()
    )
    period_map = {
        r.period_number: Decimal(str(r.net)).quantize(Decimal("0.01"))
        for r in period_rows
    }

    expected_to_date = agreed_amt * Decimal(current_period)
    arrears = max(ZERO, expected_to_date - total_contributed)

    my_slot = PayoutSchedule.query.filter_by(
        cycle_id=cycle.cycle_id, member_id=member.user_id
    ).first()

    weeks_remaining = None
    if my_slot and my_slot.status != "COMPLETED":
        weeks_remaining = max(0, my_slot.position_number - current_period)

    total_periods = PayoutSchedule.query.filter_by(cycle_id=cycle.cycle_id).count()
    weekly_statuses = []
    for wk in range(1, total_periods + 1):
        net = period_map.get(wk, ZERO)
        is_my_payout_wk = bool(my_slot and my_slot.position_number == wk)
        if net >= agreed_amt:
            state = "PAID"
        elif net > ZERO:
            state = "PARTIAL"
        elif wk <= current_period:
            state = "MISSED"
        else:
            state = "UPCOMING"
        weekly_statuses.append(
            {
                "period": wk,
                "paid": net,
                "state": state,
                "is_my_payout": is_my_payout_wk,
            }
        )

    history = (
        Contribution.query.filter_by(cycle_id=cycle.cycle_id, member_id=member.user_id)
        .order_by(Contribution.recorded_at.desc())
        .all()
    )

    past_payouts = (
        PayoutSchedule.query.filter(
            PayoutSchedule.member_id == member.user_id,
            PayoutSchedule.status.in_(("COMPLETED", "PARTIALLY_FUNDED")),
            PayoutSchedule.actual_paid_amount > 0,
        )
        .order_by(PayoutSchedule.scheduled_date.desc())
        .all()
    )

    return {
        "member": member,
        "chama": chama,
        "cycle": cycle,
        "agreed_amount": agreed_amt,
        "total_contributed": total_contributed,
        "expected_to_date": expected_to_date,
        "arrears": arrears,
        "expected_payout": (
            Decimal(str(my_slot.expected_amount)) if my_slot else Decimal(str(cycle.expected_pool_amt))
        ),
        "payout_schedule": my_slot,
        "current_period": current_period,
        "weeks_remaining": weeks_remaining,
        "weekly_statuses": weekly_statuses,
        "contributions": history,
        "past_payouts": past_payouts,
    }


def _refresh_schedule_readiness(cycle_id: int, period_number: int) -> None:
    """Sync non-completed payout slot status with actual collected funds."""
    slot = PayoutSchedule.query.filter_by(
        cycle_id=cycle_id, position_number=period_number
    ).first()
    if not slot or slot.status == "COMPLETED":
        return

    raw_actual = (
        db.session.query(func.coalesce(func.sum(Contribution.amount), 0))
        .filter_by(cycle_id=cycle_id, period_number=period_number)
        .scalar()
    )
    actual = Decimal(str(raw_actual)).quantize(Decimal("0.01"))
    expected = Decimal(str(slot.expected_amount))

    if actual <= ZERO:
        slot.status = "UPCOMING"
    elif actual < expected:
        slot.status = "PARTIALLY_FUNDED"
    else:
        slot.status = "READY"


def record_contribution(
    actor: User,
    cycle_id: int,
    period_number: int,
    member_id: int,
    amount: Any,
    payment_method: str = "CASH",
    mpesa_ref: Optional[str] = None,
    client_offline_uuid: Optional[str] = None,
) -> Tuple[Contribution, bool]:
    """
    Record a CASH or MPESA contribution atomically with receipt, SMS, and audit log.
    Returns (contribution, is_duplicate_offline_sync).
    """
    if actor.role not in ("TREASURER", "ADMIN"):
        raise FinanceRuleError("Only the Treasurer or System Admin can record contributions.")

    # Offline sync idempotency check
    if client_offline_uuid:
        existing = Contribution.query.filter_by(
            client_offline_uuid=client_offline_uuid
        ).first()
        if existing:
            return existing, True

    dec_amount = _to_decimal(amount)
    if dec_amount <= ZERO:
        raise FinanceRuleError("Contribution amount must be greater than zero.")

    method = (payment_method or "CASH").strip().upper()
    if method not in ("CASH", "MPESA"):
        raise FinanceRuleError("Payment method must be CASH or MPESA.")

    cycle = db.session.get(Cycle, cycle_id)
    member = db.session.get(User, member_id)
    if not cycle or not member or member.chama_id != cycle.chama_id:
        raise FinanceRuleError("Invalid cycle or member selection.")

    if method == "MPESA":
        clean_ref = (mpesa_ref or "").strip().upper()
        if not clean_ref:
            raise FinanceRuleError("An M-Pesa transaction reference code is required.")
        if Contribution.query.filter_by(reference_code=clean_ref).first():
            raise FinanceRuleError(f"M-Pesa reference '{clean_ref}' has already been recorded.")
        ref_code = clean_ref
    else:
        ref_code = generate_receipt_code("CHM")

    contrib = Contribution(
        chama_id=cycle.chama_id,
        cycle_id=cycle.cycle_id,
        period_number=int(period_number),
        member_id=member.user_id,
        amount=dec_amount,
        payment_method=method,
        reference_code=ref_code,
        entry_type="PAYMENT",
        client_offline_uuid=client_offline_uuid or None,
        recorded_by_id=actor.user_id,
    )
    db.session.add(contrib)
    db.session.flush()

    _refresh_schedule_readiness(cycle.cycle_id, int(period_number))

    # Cumulative paid for bilingual SMS receipt
    raw_cum = (
        db.session.query(func.coalesce(func.sum(Contribution.amount), 0))
        .filter_by(cycle_id=cycle.cycle_id, member_id=member.user_id)
        .scalar()
    )
    cum_total = Decimal(str(raw_cum)).quantize(Decimal("0.01"))

    notify_contribution_receipt(
        member=member,
        amount=dec_amount,
        method=method,
        period_number=int(period_number),
        reference_code=ref_code,
        cumulative_total=cum_total,
    )

    log_audit(
        actor_id=actor.user_id,
        action="RECORD_CONTRIBUTION",
        entity_type="Contribution",
        entity_id=contrib.contribution_id,
        new_value={
            "member_number": member.member_number,
            "period": int(period_number),
            "amount": str(dec_amount),
            "method": method,
            "reference": ref_code,
            "offline_uuid": client_offline_uuid,
        },
        reason="Offline sync" if client_offline_uuid else "Direct entry",
    )

    db.session.commit()
    return contrib, False


def reverse_contribution(
    actor: User, contribution_id: int, reason: str
) -> Contribution:
    """Enforce Rule 15: post a linked negative REVERSAL instead of deleting or editing."""
    if actor.role not in ("TREASURER", "ADMIN"):
        raise FinanceRuleError("Only the Treasurer can post a contribution reversal.")

    clean_reason = (reason or "").strip()
    if len(clean_reason) < 5:
        raise FinanceRuleError("A clear reason (at least 5 characters) is required for reversals.")

    original = db.session.get(Contribution, contribution_id)
    if not original:
        raise FinanceRuleError("Original contribution record not found.")

    if original.entry_type != "PAYMENT":
        raise FinanceRuleError("Only PAYMENT records can be reversed.")

    already_reversed = Contribution.query.filter_by(
        reverses_id=original.contribution_id
    ).first()
    if already_reversed:
        raise FinanceRuleError("This contribution has already been reversed.")

    rev_code = generate_receipt_code("REV")
    reversal = Contribution(
        chama_id=original.chama_id,
        cycle_id=original.cycle_id,
        period_number=original.period_number,
        member_id=original.member_id,
        amount=-Decimal(str(original.amount)),
        payment_method=original.payment_method,
        reference_code=rev_code,
        entry_type="REVERSAL",
        reverses_id=original.contribution_id,
        recorded_by_id=actor.user_id,
    )
    db.session.add(reversal)
    db.session.flush()

    _refresh_schedule_readiness(original.cycle_id, original.period_number)

    log_audit(
        actor_id=actor.user_id,
        action="REVERSE_CONTRIBUTION",
        entity_type="Contribution",
        entity_id=reversal.contribution_id,
        old_value={
            "original_id": original.contribution_id,
            "original_ref": original.reference_code,
            "amount": str(original.amount),
        },
        new_value={
            "reversal_ref": rev_code,
            "amount": str(reversal.amount),
            "reverses_id": original.contribution_id,
        },
        reason=clean_reason,
    )

    db.session.commit()
    return reversal


def disburse_payout(
    actor: User, schedule_id: int, allow_partial: bool = False
) -> PayoutSchedule:
    """
    Enforce Rules 14 & 19:
    - Never allow marking an unpaid or partially funded payout as COMPLETED.
    - If allow_partial=True when shortfall > 0, record actual_paid_amount while keeping status PARTIALLY_FUNDED.
    """
    if actor.role not in ("TREASURER", "ADMIN"):
        raise FinanceRuleError("Only the Treasurer can record payout disbursements.")

    slot = db.session.get(PayoutSchedule, schedule_id)
    if not slot:
        raise FinanceRuleError("Payout schedule entry not found.")

    if slot.status == "COMPLETED":
        raise FinanceRuleError("This payout has already been completed.")

    summary = get_period_summary(slot.cycle_id, slot.position_number)
    actual = summary["actual_collected"]
    expected = Decimal(str(slot.expected_amount))
    shortfall = summary["shortfall"]

    if actual <= ZERO:
        raise FinanceRuleError(
            "Cannot disburse payout: no contributions have been collected for this period."
        )

    old_snapshot = {
        "status": slot.status,
        "actual_paid_amount": str(slot.actual_paid_amount),
    }

    if actual < expected:
        if not allow_partial:
            raise FinanceRuleError(
                f"Shortfall of KSh {shortfall:,.2f} detected "
                f"(collected KSh {actual:,.2f} of KSh {expected:,.2f}). "
                f"Cannot mark payout as COMPLETED."
            )
        # Explicit partial disbursement — NEVER flips to COMPLETED
        slot.actual_paid_amount = actual
        slot.status = "PARTIALLY_FUNDED"
        slot.paid_at = utc_now()
        slot.recorded_by_id = actor.user_id
        action_name = "DISBURSE_PARTIAL_PAYOUT"
        notify_payout_disbursed(slot, actual, is_partial=True)
    else:
        slot.actual_paid_amount = actual
        slot.status = "COMPLETED"
        slot.paid_at = utc_now()
        slot.recorded_by_id = actor.user_id
        action_name = "DISBURSE_PAYOUT"
        notify_payout_disbursed(slot, actual, is_partial=False)

        # Close cycle automatically if every slot is now COMPLETED
        remaining = PayoutSchedule.query.filter(
            PayoutSchedule.cycle_id == slot.cycle_id,
            PayoutSchedule.status != "COMPLETED",
        ).count()
        if remaining == 0:
            slot.cycle.status = "COMPLETED"

    log_audit(
        actor_id=actor.user_id,
        action=action_name,
        entity_type="PayoutSchedule",
        entity_id=slot.schedule_id,
        old_value=old_snapshot,
        new_value={
            "status": slot.status,
            "actual_paid_amount": str(slot.actual_paid_amount),
            "expected_amount": str(expected),
            "shortfall": str(shortfall),
        },
        reason=f"Week {slot.position_number} payout to {slot.member.full_name}",
    )

    db.session.commit()
    return slot


def request_schedule_swap(
    actor: User,
    cycle_id: int,
    schedule_a_id: int,
    schedule_b_id: int,
    reason: str,
) -> ScheduleChangeRequest:
    """Create a PENDING swap request requiring Chairperson approval (Rule 13)."""
    if actor.role not in ("TREASURER", "SECRETARY", "CHAIRPERSON", "ADMIN"):
        raise FinanceRuleError("Only group officials can submit payout swap requests.")

    clean_reason = (reason or "").strip()
    if len(clean_reason) < 5:
        raise FinanceRuleError("A written reason is required to request a schedule swap.")

    if schedule_a_id == schedule_b_id:
        raise FinanceRuleError("Select two different payout positions to swap.")

    slot_a = db.session.get(PayoutSchedule, schedule_a_id)
    slot_b = db.session.get(PayoutSchedule, schedule_b_id)
    if not slot_a or not slot_b or slot_a.cycle_id != cycle_id or slot_b.cycle_id != cycle_id:
        raise FinanceRuleError("Both payout slots must belong to the selected cycle.")

    if slot_a.status != "UPCOMING" or slot_b.status != "UPCOMING":
        raise FinanceRuleError("Only UPCOMING (unpaid) payout positions can be swapped.")

    req = ScheduleChangeRequest(
        cycle_id=cycle_id,
        schedule_a_id=slot_a.schedule_id,
        schedule_b_id=slot_b.schedule_id,
        reason=clean_reason,
        requested_by_id=actor.user_id,
        status="PENDING",
    )
    db.session.add(req)
    db.session.flush()

    log_audit(
        actor_id=actor.user_id,
        action="REQUEST_SCHEDULE_SWAP",
        entity_type="ScheduleChangeRequest",
        entity_id=req.request_id,
        new_value={
            "member_a": slot_a.member.full_name,
            "pos_a": slot_a.position_number,
            "member_b": slot_b.member.full_name,
            "pos_b": slot_b.position_number,
        },
        reason=clean_reason,
    )

    db.session.commit()
    return req


def decide_schedule_swap(
    chairperson: User, request_id: int, approve: bool
) -> ScheduleChangeRequest:
    """Chairperson approves or rejects a pending swap request with full audit trail."""
    if chairperson.role != "CHAIRPERSON":
        raise FinanceRuleError("Only the Chairperson can approve or reject schedule swaps.")

    req = db.session.get(ScheduleChangeRequest, request_id)
    if not req:
        raise FinanceRuleError("Swap request not found.")
    if req.status != "PENDING":
        raise FinanceRuleError("This swap request has already been decided.")

    slot_a = req.schedule_a
    slot_b = req.schedule_b
    old_state = {
        "slot_a": {
            "member": slot_a.member.full_name,
            "position": slot_a.position_number,
            "date": str(slot_a.scheduled_date),
        },
        "slot_b": {
            "member": slot_b.member.full_name,
            "position": slot_b.position_number,
            "date": str(slot_b.scheduled_date),
        },
    }

    req.approved_by_id = chairperson.user_id
    req.decided_at = utc_now()

    if approve:
        if slot_a.status != "UPCOMING" or slot_b.status != "UPCOMING":
            raise FinanceRuleError("Cannot approve swap: one of the slots is no longer UPCOMING.")

        # Swap position_number and scheduled_date atomically
        slot_a.position_number, slot_b.position_number = (
            slot_b.position_number,
            slot_a.position_number,
        )
        slot_a.scheduled_date, slot_b.scheduled_date = (
            slot_b.scheduled_date,
            slot_a.scheduled_date,
        )
        req.status = "APPROVED"
        notify_schedule_swap(slot_a, slot_b)
        action = "APPROVE_SCHEDULE_SWAP"
    else:
        req.status = "REJECTED"
        action = "REJECT_SCHEDULE_SWAP"

    new_state = {
        "decision": req.status,
        "slot_a": {
            "member": slot_a.member.full_name,
            "position": slot_a.position_number,
            "date": str(slot_a.scheduled_date),
        },
        "slot_b": {
            "member": slot_b.member.full_name,
            "position": slot_b.position_number,
            "date": str(slot_b.scheduled_date),
        },
    }

    log_audit(
        actor_id=chairperson.user_id,
        action=action,
        entity_type="ScheduleChangeRequest",
        entity_id=req.request_id,
        old_value=old_state,
        new_value=new_state,
        reason=req.reason,
    )

    db.session.commit()
    return req


def create_cycle_with_schedule(
    actor: User, chama_id: int, cycle_name: str, start_date: date
) -> Cycle:
    """Create a new merry-go-round cycle and assign every active member one unique slot."""
    if actor.role not in ("TREASURER", "CHAIRPERSON", "ADMIN"):
        raise FinanceRuleError("Only the Treasurer, Chairperson, or Admin can start a cycle.")

    chama = db.session.get(Chama, chama_id)
    if not chama:
        raise FinanceRuleError("Chama not found.")

    members = get_active_members(chama_id)
    if len(members) < 2:
        raise FinanceRuleError("At least 2 active members are required to start a cycle.")

    expected_pool = Decimal(str(chama.contribution_amount)) * Decimal(len(members))
    cycle = Cycle(
        chama_id=chama_id,
        cycle_name=cycle_name.strip(),
        start_date=start_date,
        expected_pool_amt=expected_pool,
        status="ACTIVE",
    )
    db.session.add(cycle)
    db.session.flush()

    step_days = {"DAILY": 1, "WEEKLY": 7, "MONTHLY": 30}[chama.frequency]
    for pos, member in enumerate(members, start=1):
        slot = PayoutSchedule(
            cycle_id=cycle.cycle_id,
            member_id=member.user_id,
            position_number=pos,
            scheduled_date=start_date + timedelta(days=step_days * (pos - 1)),
            expected_amount=expected_pool,
            actual_paid_amount=ZERO,
            status="UPCOMING",
        )
        db.session.add(slot)

    log_audit(
        actor_id=actor.user_id,
        action="CREATE_CYCLE",
        entity_type="Cycle",
        entity_id=cycle.cycle_id,
        new_value={
            "cycle_name": cycle.cycle_name,
            "members_count": len(members),
            "expected_pool_amt": str(expected_pool),
        },
        reason="New merry-go-round cycle generated",
    )

    db.session.commit()
    return cycle


def deactivate_member(chairperson: User, member_id: int, reason: str) -> User:
    """Soft-delete a member with Chairperson approval while keeping all history (Rule 16)."""
    if chairperson.role not in ("CHAIRPERSON", "ADMIN"):
        raise FinanceRuleError("Member removal requires Chairperson or Admin authorization.")

    clean_reason = (reason or "").strip()
    if len(clean_reason) < 3:
        raise FinanceRuleError("A reason is required to deactivate a member.")

    member = db.session.get(User, member_id)
    if not member:
        raise FinanceRuleError("Member not found.")
    if member.user_id == chairperson.user_id:
        raise FinanceRuleError("You cannot deactivate your own active account.")

    member.is_active = False
    log_audit(
        actor_id=chairperson.user_id,
        action="DEACTIVATE_MEMBER",
        entity_type="User",
        entity_id=member.user_id,
        old_value={"is_active": True},
        new_value={"is_active": False, "member_number": member.member_number},
        reason=clean_reason,
    )
    db.session.commit()
    return member


def get_group_financial_report(cycle_id: int) -> Dict[str, Any]:
    """Aggregate expected vs. actual contributions, shortfalls, and payouts for the cycle."""
    cycle = db.session.get(Cycle, cycle_id)
    if not cycle:
        raise FinanceRuleError("Cycle not found.")

    schedules = (
        PayoutSchedule.query.filter_by(cycle_id=cycle_id)
        .order_by(PayoutSchedule.position_number.asc())
        .all()
    )
    current_period = get_current_period_number(cycle)

    period_breakdown = []
    total_expected_to_date = ZERO
    total_actual_collected = ZERO
    total_payouts_disbursed = ZERO

    for slot in schedules:
        p_sum = get_period_summary(cycle_id, slot.position_number)
        if slot.position_number <= current_period:
            total_expected_to_date += p_sum["expected_pool"]
        total_actual_collected += p_sum["actual_collected"]
        total_payouts_disbursed += Decimal(str(slot.actual_paid_amount))

        period_breakdown.append(
            {
                "period": slot.position_number,
                "scheduled_date": slot.scheduled_date,
                "beneficiary": slot.member.full_name,
                "member_number": slot.member.member_number,
                "expected": p_sum["expected_pool"],
                "actual": p_sum["actual_collected"],
                "shortfall": p_sum["shortfall"],
                "paid_count": len(p_sum["paid_members"]),
                "unpaid_count": len(p_sum["unpaid_members"]) + len(p_sum["partial_members"]),
                "payout_status": slot.status,
                "payout_disbursed": Decimal(str(slot.actual_paid_amount)),
            }
        )

    return {
        "cycle": cycle,
        "chama": cycle.chama,
        "current_period": current_period,
        "total_expected_to_date": total_expected_to_date,
        "total_actual_collected": total_actual_collected,
        "total_shortfall_to_date": max(ZERO, total_expected_to_date - total_actual_collected),
        "total_payouts_disbursed": total_payouts_disbursed,
        "period_breakdown": period_breakdown,
    }
