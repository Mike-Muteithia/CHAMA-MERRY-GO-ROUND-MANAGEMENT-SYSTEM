from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user
from sqlalchemy.exc import IntegrityError

from app import db
from app.decorators import official_required, role_required
from app.models import Chama, Meeting, ScheduleChangeRequest, User
from app.services.audit import detect_anomalies, log_audit
from app.services.finance import (
    FinanceRuleError,
    deactivate_member,
    get_active_cycle,
    get_active_members,
    get_current_period_number,
    get_group_financial_report,
    get_period_summary,
)
from app.services.notifications import (
    send_meeting_reminders,
    send_missed_contribution_alerts,
)

group_bp = Blueprint("group", __name__, url_prefix="/group")


@group_bp.route("/dashboard")
@official_required
def dashboard():
    chama = current_user.chama
    cycle = get_active_cycle(chama.chama_id)
    period_summary = None
    group_report = None
    pending_swaps = []

    if cycle:
        cur_period = get_current_period_number(cycle)
        period_summary = get_period_summary(cycle.cycle_id, cur_period)
        group_report = get_group_financial_report(cycle.cycle_id)
        pending_swaps = ScheduleChangeRequest.query.filter_by(
            cycle_id=cycle.cycle_id, status="PENDING"
        ).all()

    anomalies = detect_anomalies(chama.chama_id)
    active_count = len(get_active_members(chama.chama_id))
    next_meeting = (
        Meeting.query.filter_by(chama_id=chama.chama_id)
        .order_by(Meeting.meeting_date.desc())
        .first()
    )

    return render_template(
        "dashboard.html",
        chama=chama,
        cycle=cycle,
        period_summary=period_summary,
        group_report=group_report,
        pending_swaps=pending_swaps,
        anomalies=anomalies,
        active_count=active_count,
        next_meeting=next_meeting,
    )


@group_bp.route("/members")
@official_required
def members():
    all_users = (
        User.query.filter_by(chama_id=current_user.chama_id)
        .order_by(User.is_active.desc(), User.member_number.asc())
        .all()
    )
    return render_template("members.html", members=all_users, chama=current_user.chama)


@group_bp.route("/members/add", methods=["POST"])
@role_required("SECRETARY", "ADMIN")
def register_member():
    member_no = (request.form.get("member_number") or "").strip().upper()
    full_name = (request.form.get("full_name") or "").strip()
    phone = (request.form.get("phone_number") or "").strip()
    village = (request.form.get("village") or "").strip()
    role = (request.form.get("role") or "MEMBER").strip().upper()
    pin = (request.form.get("credential") or "1234").strip()
    joined_str = (request.form.get("joined_date") or "").strip()

    if not member_no or not full_name or not phone or not village:
        flash("All member fields are required.", "danger")
        return redirect(url_for("group.members"))

    if role not in ("MEMBER", "SECRETARY", "TREASURER", "CHAIRPERSON"):
        role = "MEMBER"

    try:
        joined = datetime.strptime(joined_str, "%Y-%m-%d").date() if joined_str else date.today()
    except ValueError:
        joined = date.today()

    new_user = User(
        chama_id=current_user.chama_id,
        member_number=member_no,
        full_name=full_name,
        phone_number=phone,
        village=village,
        role=role,
        preferred_lang="sw",
        joined_date=joined,
        is_active=True,
    )
    new_user.set_credential(pin)

    try:
        db.session.add(new_user)
        db.session.flush()
        log_audit(
            actor_id=current_user.user_id,
            action="REGISTER_MEMBER",
            entity_type="User",
            entity_id=new_user.user_id,
            new_value={
                "member_number": member_no,
                "full_name": full_name,
                "role": role,
                "village": village,
            },
            reason="New member registered",
        )
        db.session.commit()
        flash(f"Member {full_name} ({member_no}) registered successfully.", "success")
    except IntegrityError:
        db.session.rollback()
        flash(
            f"Rule 10 Error: Membership number '{member_no}' already exists in this Chama.",
            "danger",
        )

    return redirect(url_for("group.members"))


@group_bp.route("/members/<int:user_id>/role", methods=["POST"])
@role_required("CHAIRPERSON", "ADMIN")
def update_role(user_id):
    target = db.session.get(User, user_id)
    new_role = (request.form.get("role") or "").strip().upper()
    if not target or target.chama_id != current_user.chama_id:
        flash("Member not found.", "danger")
        return redirect(url_for("group.members"))

    if new_role not in ("MEMBER", "SECRETARY", "TREASURER", "CHAIRPERSON"):
        flash("Invalid role selected.", "danger")
        return redirect(url_for("group.members"))

    old_role = target.role
    target.role = new_role
    log_audit(
        actor_id=current_user.user_id,
        action="CHANGE_OFFICIAL_ROLE",
        entity_type="User",
        entity_id=target.user_id,
        old_value={"role": old_role},
        new_value={"role": new_role},
        reason="Official assignment updated",
    )
    db.session.commit()
    flash(f"Updated {target.full_name}'s role to {new_role}.", "success")
    return redirect(url_for("group.members"))


@group_bp.route("/members/<int:user_id>/deactivate", methods=["POST"])
@role_required("CHAIRPERSON", "ADMIN")
def remove_member(user_id):
    reason = request.form.get("reason") or ""
    try:
        member = deactivate_member(current_user, user_id, reason)
        flash(
            f"Member {member.full_name} deactivated. All financial history retained (Rule 16).",
            "warning",
        )
    except FinanceRuleError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("group.members"))


@group_bp.route("/chamas", methods=["GET", "POST"])
@role_required("SECRETARY", "ADMIN")
def chamas():
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        village_area = (request.form.get("village_area") or "").strip()
        freq = (request.form.get("frequency") or "WEEKLY").strip().upper()
        raw_amt = request.form.get("contribution_amount") or ""

        try:
            amt = Decimal(raw_amt).quantize(Decimal("0.01"))
            if amt <= 0:
                raise InvalidOperation()
        except InvalidOperation:
            flash("Enter a valid positive contribution amount.", "danger")
            return redirect(url_for("group.chamas"))

        if not name or not village_area or freq not in ("DAILY", "WEEKLY", "MONTHLY"):
            flash("Provide valid Chama name, village area, and frequency.", "danger")
            return redirect(url_for("group.chamas"))

        chama = Chama(
            name=name,
            village_area=village_area,
            contribution_amount=amt,
            frequency=freq,
        )
        db.session.add(chama)
        db.session.flush()
        log_audit(
            actor_id=current_user.user_id,
            action="CREATE_CHAMA",
            entity_type="Chama",
            entity_id=chama.chama_id,
            new_value={"name": name, "amount": str(amt), "frequency": freq},
            reason="Registered new Chama",
        )
        db.session.commit()
        flash(f"Chama '{name}' registered successfully.", "success")
        return redirect(url_for("group.chamas"))

    all_chamas = Chama.query.order_by(Chama.chama_id.asc()).all()
    return render_template("chamas.html", chamas=all_chamas)


@group_bp.route("/meetings", methods=["GET", "POST"])
@official_required
def meetings():
    if request.method == "POST":
        if current_user.role not in ("SECRETARY", "ADMIN"):
            flash("Only the Secretary or Admin can schedule meetings.", "danger")
            return redirect(url_for("group.meetings"))

        dt_str = (request.form.get("meeting_date") or "").strip()
        venue = (request.form.get("venue") or "").strip()
        agenda = (request.form.get("agenda") or "").strip()

        try:
            m_dt = datetime.strptime(dt_str, "%Y-%m-%dT%H:%M")
        except ValueError:
            flash("Select a valid meeting date and time.", "danger")
            return redirect(url_for("group.meetings"))

        if not venue or not agenda:
            flash("Venue and agenda are required.", "danger")
            return redirect(url_for("group.meetings"))

        meeting = Meeting(
            chama_id=current_user.chama_id,
            meeting_date=m_dt,
            venue=venue,
            agenda=agenda,
            created_by_id=current_user.user_id,
        )
        db.session.add(meeting)
        db.session.flush()

        members = get_active_members(current_user.chama_id)
        sent = send_meeting_reminders(meeting, members)
        log_audit(
            actor_id=current_user.user_id,
            action="SCHEDULE_MEETING",
            entity_type="Meeting",
            entity_id=meeting.meeting_id,
            new_value={"venue": venue, "date": str(m_dt), "reminders_sent": sent},
            reason="Village meeting scheduled",
        )
        db.session.commit()
        flash(f"Meeting scheduled and {sent} bilingual SMS reminders queued.", "success")
        return redirect(url_for("group.meetings"))

    all_meetings = (
        Meeting.query.filter_by(chama_id=current_user.chama_id)
        .order_by(Meeting.meeting_date.desc())
        .all()
    )
    cycle = get_active_cycle(current_user.chama_id)
    cur_period = get_current_period_number(cycle) if cycle else 1
    return render_template(
        "meetings.html", meetings=all_meetings, cycle=cycle, cur_period=cur_period
    )


@group_bp.route("/reminders/arrears", methods=["POST"])
@role_required("SECRETARY", "TREASURER", "ADMIN")
def send_arrears_reminders():
    cycle = get_active_cycle(current_user.chama_id)
    if not cycle:
        flash("No active cycle found.", "warning")
        return redirect(url_for("group.meetings"))

    period = get_current_period_number(cycle)
    summary = get_period_summary(cycle.cycle_id, period)
    unpaid_objs = [item["member"] for item in summary["unpaid_members"] + summary["partial_members"]]

    if not unpaid_objs:
        flash(f"All members have paid in full for Week {period}!", "success")
        return redirect(url_for("group.meetings"))

    count = send_missed_contribution_alerts(unpaid_objs, period, summary["agreed_amount"])
    log_audit(
        actor_id=current_user.user_id,
        action="SEND_ARREARS_REMINDERS",
        entity_type="Cycle",
        entity_id=cycle.cycle_id,
        new_value={"period": period, "count": count},
        reason="Missed contribution reminder blast",
    )
    db.session.commit()
    flash(f"Sent {count} bilingual arrears SMS alerts for Week {period}.", "info")
    return redirect(url_for("group.meetings"))
