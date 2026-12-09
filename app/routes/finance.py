from datetime import date, datetime

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from app import db
from app.decorators import official_required, role_required
from app.models import Contribution, PayoutSchedule, ScheduleChangeRequest
from app.services.finance import (
    FinanceRuleError,
    create_cycle_with_schedule,
    decide_schedule_swap,
    disburse_payout,
    get_active_cycle,
    get_active_members,
    get_current_period_number,
    get_period_summary,
    record_contribution,
    request_schedule_swap,
    reverse_contribution,
)

finance_bp = Blueprint("finance", __name__)


@finance_bp.route("/finance/contributions", methods=["GET", "POST"])
@official_required
def contributions():
    chama = current_user.chama
    cycle = get_active_cycle(chama.chama_id)
    if not cycle:
        flash("No active cycle yet. Create a cycle on the Payout Schedule page.", "warning")
        return redirect(url_for("finance.schedule"))

    default_period = get_current_period_number(cycle)
    period = request.args.get("period", default=default_period, type=int)

    if request.method == "POST":
        if current_user.role not in ("TREASURER", "ADMIN"):
            abort(403)

        post_period = request.form.get("period_number", type=int) or default_period
        member_id = request.form.get("member_id", type=int)
        amount = request.form.get("amount")
        payment_method = request.form.get("payment_method", "CASH")
        mpesa_ref = request.form.get("mpesa_ref")

        try:
            contrib, _ = record_contribution(
                actor=current_user,
                cycle_id=cycle.cycle_id,
                period_number=post_period,
                member_id=member_id,
                amount=amount,
                payment_method=payment_method,
                mpesa_ref=mpesa_ref,
            )
            flash(
                f"Recorded KSh {contrib.amount:,.2f} ({contrib.payment_method}) for "
                f"{contrib.member.full_name}. Receipt: {contrib.reference_code}",
                "success",
            )
            return redirect(url_for("finance.receipt", contribution_id=contrib.contribution_id))
        except FinanceRuleError as exc:
            flash(str(exc), "danger")
            return redirect(url_for("finance.contributions", period=post_period))

    summary = get_period_summary(cycle.cycle_id, period)
    total_periods = PayoutSchedule.query.filter_by(cycle_id=cycle.cycle_id).count()
    all_members = get_active_members(chama.chama_id)
    recent_entries = (
        Contribution.query.filter_by(cycle_id=cycle.cycle_id, period_number=period)
        .order_by(Contribution.recorded_at.desc())
        .all()
    )
    reversed_ids = {
        c.reverses_id for c in recent_entries if c.reverses_id is not None
    }

    return render_template(
        "contributions.html",
        chama=chama,
        cycle=cycle,
        period=period,
        total_periods=total_periods,
        summary=summary,
        all_members=all_members,
        recent_entries=recent_entries,
        reversed_ids=reversed_ids,
    )


@finance_bp.route("/api/contributions/sync", methods=["POST"])
@role_required("TREASURER", "ADMIN")
def sync_offline_contributions():
    """Idempotent offline sync endpoint deduplicating by client_offline_uuid."""
    payload = request.get_json(silent=True) or {}
    items = payload.get("items", [])
    if not isinstance(items, list):
        return jsonify({"error": "Invalid sync payload"}), 400

    synced = []
    duplicates = []
    errors = []

    for item in items:
        try:
            contrib, is_dup = record_contribution(
                actor=current_user,
                cycle_id=int(item["cycle_id"]),
                period_number=int(item["period_number"]),
                member_id=int(item["member_id"]),
                amount=item["amount"],
                payment_method=item.get("payment_method", "CASH"),
                mpesa_ref=item.get("mpesa_ref"),
                client_offline_uuid=item.get("client_offline_uuid"),
            )
            record_info = {
                "client_offline_uuid": item.get("client_offline_uuid"),
                "reference_code": contrib.reference_code,
            }
            if is_dup:
                duplicates.append(record_info)
            else:
                synced.append(record_info)
        except Exception as exc:
            db.session.rollback()
            errors.append(
                {
                    "client_offline_uuid": item.get("client_offline_uuid"),
                    "error": str(exc),
                }
            )

    return jsonify({"synced": synced, "duplicates": duplicates, "errors": errors}), 200


@finance_bp.route("/finance/receipt/<int:contribution_id>")
@login_required
def receipt(contribution_id):
    contrib = db.session.get(Contribution, contribution_id)
    if not contrib or contrib.chama_id != current_user.chama_id:
        abort(404)
    if current_user.role == "MEMBER" and contrib.member_id != current_user.user_id:
        abort(403)
    return render_template("receipt.html", contrib=contrib)


@finance_bp.route("/finance/reverse/<int:contribution_id>", methods=["POST"])
@role_required("TREASURER", "ADMIN")
def reverse(contribution_id):
    reason = request.form.get("reason") or ""
    orig = db.session.get(Contribution, contribution_id)
    period = orig.period_number if orig else 1
    try:
        rev = reverse_contribution(current_user, contribution_id, reason)
        flash(
            f"Reversal {rev.reference_code} posted cleanly (-KSh {abs(rev.amount):,.2f}). "
            f"Original entry preserved in audit trail (Rule 15).",
            "warning",
        )
    except FinanceRuleError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("finance.contributions", period=period))


@finance_bp.route("/finance/schedule")
@login_required
def schedule():
    chama = current_user.chama
    cycle = get_active_cycle(chama.chama_id)
    rows = []
    upcoming_slots = []
    swap_requests = []
    current_period_summary = None

    if cycle:
        cur_period = get_current_period_number(cycle)
        current_period_summary = get_period_summary(cycle.cycle_id, cur_period)
        for slot in cycle.schedules:
            p_sum = get_period_summary(cycle.cycle_id, slot.position_number)
            rows.append({"slot": slot, "summary": p_sum})
            if slot.status == "UPCOMING":
                upcoming_slots.append(slot)
        swap_requests = (
            ScheduleChangeRequest.query.filter_by(cycle_id=cycle.cycle_id)
            .order_by(ScheduleChangeRequest.request_id.desc())
            .all()
        )

    return render_template(
        "schedule.html",
        chama=chama,
        cycle=cycle,
        rows=rows,
        upcoming_slots=upcoming_slots,
        swap_requests=swap_requests,
        current_period_summary=current_period_summary,
    )


@finance_bp.route("/finance/schedule/<int:schedule_id>/disburse", methods=["POST"])
@role_required("TREASURER", "ADMIN")
def disburse(schedule_id):
    allow_partial = request.form.get("allow_partial") == "1"
    try:
        slot = disburse_payout(current_user, schedule_id, allow_partial=allow_partial)
        if slot.status == "COMPLETED":
            flash(
                f"Week {slot.position_number} payout of KSh {slot.actual_paid_amount:,.2f} "
                f"to {slot.member.full_name} marked COMPLETED.",
                "success",
            )
        else:
            flash(
                f"Partial payout of KSh {slot.actual_paid_amount:,.2f} recorded. "
                f"Status remains PARTIALLY_FUNDED until shortfall is cleared.",
                "warning",
            )
    except FinanceRuleError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("finance.schedule"))


@finance_bp.route("/finance/schedule/swap", methods=["POST"])
@official_required
def request_swap():
    cycle = get_active_cycle(current_user.chama_id)
    if not cycle:
        flash("No active cycle found.", "danger")
        return redirect(url_for("finance.schedule"))

    slot_a = request.form.get("schedule_a_id", type=int)
    slot_b = request.form.get("schedule_b_id", type=int)
    reason = request.form.get("reason") or ""

    try:
        request_schedule_swap(current_user, cycle.cycle_id, slot_a, slot_b, reason)
        flash("Swap request submitted. Awaiting Chairperson approval (Rule 13).", "info")
    except FinanceRuleError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("finance.schedule"))


@finance_bp.route("/finance/schedule/swap/<int:request_id>/decide", methods=["POST"])
@role_required("CHAIRPERSON")
def decide_swap(request_id):
    decision = request.form.get("decision")
    approve = decision == "approve"
    try:
        req = decide_schedule_swap(current_user, request_id, approve=approve)
        flash(f"Swap request #{req.request_id} marked {req.status} and logged to audit trail.", "success")
    except FinanceRuleError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("finance.schedule"))


@finance_bp.route("/finance/cycles/new", methods=["POST"])
@role_required("TREASURER", "CHAIRPERSON", "ADMIN")
def new_cycle():
    name = (request.form.get("cycle_name") or "").strip()
    start_str = (request.form.get("start_date") or "").strip()
    try:
        start_dt = datetime.strptime(start_str, "%Y-%m-%d").date() if start_str else date.today()
        cycle = create_cycle_with_schedule(current_user, current_user.chama_id, name, start_dt)
        flash(f"Cycle '{cycle.cycle_name}' created with payout schedule.", "success")
    except (ValueError, FinanceRuleError) as exc:
        flash(str(exc), "danger")
    return redirect(url_for("finance.schedule"))
