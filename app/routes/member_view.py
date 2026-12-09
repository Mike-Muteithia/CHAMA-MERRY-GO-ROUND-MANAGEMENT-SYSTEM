from flask import Blueprint, abort, render_template
from flask_login import current_user, login_required

from app import db
from app.decorators import official_required
from app.models import Notification, User
from app.services.finance import get_member_summary

member_bp = Blueprint("member_view", __name__, url_prefix="/member")


def _build_speech_scripts(summary):
    """Build clear spoken sentences in English and Kiswahili for Web Speech API."""
    member = summary["member"]
    paid = int(summary["total_contributed"])
    arrears = int(summary["arrears"])
    expected = int(summary["expected_payout"])
    slot = summary["payout_schedule"]

    if slot:
        date_en = slot.scheduled_date.strftime("%A, %d %B %Y")
        date_sw = slot.scheduled_date.strftime("%d %m %Y")
        pos = slot.position_number
        if slot.status == "COMPLETED":
            turn_en = f"Your payout of {expected} shillings was already completed on {date_en}."
            turn_sw = f"Malipo yako ya shilingi {expected} yalikamilika tarehe {date_sw}."
        else:
            turn_en = f"You are in position {pos}, expected to receive {expected} shillings on {date_en}."
            turn_sw = f"Uko nafasi ya {pos}, unatarajia kupokea shilingi {expected} tarehe {date_sw}."
    else:
        turn_en = "No active payout schedule is assigned yet."
        turn_sw = "Bado hakuna ratiba ya malipo iliyopangwa."

    arrears_en = f"You have arrears of {arrears} shillings." if arrears > 0 else "You have no arrears."
    arrears_sw = f"Una deni la shilingi {arrears}." if arrears > 0 else "Huna deni lolote."

    return {
        "en": f"Hello {member.full_name}. You have contributed a total of {paid} shillings. {arrears_en} {turn_en}",
        "sw": f"Habari {member.full_name}. Umechanga jumla ya shilingi {paid}. {arrears_sw} {turn_sw}",
    }


@member_bp.route("/")
@login_required
def home():
    summary = get_member_summary(current_user.user_id)
    speech = _build_speech_scripts(summary)
    my_sms = (
        Notification.query.filter_by(member_id=current_user.user_id)
        .order_by(Notification.created_at.desc())
        .limit(5)
        .all()
    )
    return render_template(
        "member_home.html", summary=summary, speech=speech, my_sms=my_sms
    )


@member_bp.route("/statement")
@login_required
def statement():
    summary = get_member_summary(current_user.user_id)
    return render_template("member_statement.html", summary=summary)


@member_bp.route("/<int:user_id>")
@official_required
def view_member_card(user_id):
    target = db.session.get(User, user_id)
    if not target or target.chama_id != current_user.chama_id:
        abort(404)
    summary = get_member_summary(target.user_id)
    speech = _build_speech_scripts(summary)
    my_sms = (
        Notification.query.filter_by(member_id=target.user_id)
        .order_by(Notification.created_at.desc())
        .limit(5)
        .all()
    )
    return render_template(
        "member_home.html",
        summary=summary,
        speech=speech,
        my_sms=my_sms,
        viewing_other=True,
    )
