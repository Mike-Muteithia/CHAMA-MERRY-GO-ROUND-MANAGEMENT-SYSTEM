import csv
import io

from flask import Blueprint, Response, flash, redirect, render_template, url_for
from flask_login import current_user, login_required

from app.decorators import official_required, role_required
from app.models import AuditLog, Notification, User
from app.services.finance import get_active_cycle, get_group_financial_report

reports_bp = Blueprint("reports", __name__, url_prefix="/reports")


@reports_bp.route("/summary")
@official_required
def summary():
    cycle = get_active_cycle(current_user.chama_id)
    if not cycle:
        flash("No active cycle found for reporting.", "warning")
        return redirect(url_for("group.dashboard"))
    report = get_group_financial_report(cycle.cycle_id)
    return render_template("reports.html", report=report)


@reports_bp.route("/export/csv")
@official_required
def export_csv():
    cycle = get_active_cycle(current_user.chama_id)
    if not cycle:
        flash("No active cycle found.", "warning")
        return redirect(url_for("group.dashboard"))

    report = get_group_financial_report(cycle.cycle_id)
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "Week",
            "Scheduled Date",
            "Member No",
            "Beneficiary",
            "Expected Pool (KSh)",
            "Actual Collected (KSh)",
            "Shortfall (KSh)",
            "Paid Members",
            "Unpaid Members",
            "Payout Status",
            "Payout Disbursed (KSh)",
        ]
    )
    for row in report["period_breakdown"]:
        writer.writerow(
            [
                row["period"],
                row["scheduled_date"].isoformat(),
                row["member_number"],
                row["beneficiary"],
                f"{row['expected']:.2f}",
                f"{row['actual']:.2f}",
                f"{row['shortfall']:.2f}",
                row["paid_count"],
                row["unpaid_count"],
                row["payout_status"],
                f"{row['payout_disbursed']:.2f}",
            ]
        )

    csv_data = output.getvalue()
    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=chama_financial_report.csv"},
    )


@reports_bp.route("/audit")
@role_required("CHAIRPERSON", "ADMIN")
def audit():
    logs = (
        AuditLog.query.join(User, AuditLog.actor_id == User.user_id)
        .filter(User.chama_id == current_user.chama_id)
        .order_by(AuditLog.timestamp.desc())
        .limit(150)
        .all()
    )
    return render_template("audit.html", logs=logs)


@reports_bp.route("/notifications")
@login_required
def notifications():
    query = Notification.query.join(User, Notification.member_id == User.user_id).filter(
        User.chama_id == current_user.chama_id
    )
    if current_user.role == "MEMBER":
        query = query.filter(Notification.member_id == current_user.user_id)

    sms_list = query.order_by(Notification.created_at.desc()).limit(100).all()
    return render_template("notifications.html", notifications=sms_list)
