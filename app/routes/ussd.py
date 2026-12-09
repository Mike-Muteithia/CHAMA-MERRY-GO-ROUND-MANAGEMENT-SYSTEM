from flask import Blueprint, jsonify, render_template, request, session

from app import db
from app.models import User
from app.services.finance import (
    get_active_cycle,
    get_current_period_number,
    get_member_summary,
    get_period_summary,
)

ussd_bp = Blueprint("ussd", __name__)


def _format_main_menu(user: User, lang: str) -> str:
    summary = get_member_summary(user.user_id)
    slot = summary["payout_schedule"]
    paid = summary["total_contributed"]
    arrears = summary["arrears"]
    expected = summary["expected_payout"]

    if slot:
        date_str = slot.scheduled_date.strftime("%d %b %Y")
        pos_str = f"#{slot.position_number}"
    else:
        date_str = "-"
        pos_str = "-"

    if lang == "sw":
        return (
            f"UMOJA CHAMA (*384*10#)\n"
            f"-------------------------\n"
            f"{user.full_name} ({user.member_number})\n"
            f"Umechanga: KSh {paid:,.0f}\n"
            f"Deni (Arrears): KSh {arrears:,.0f}\n"
            f"Utapokea: KSh {expected:,.0f}\n"
            f"Tarehe: {date_str} ({pos_str})\n"
            f"-------------------------\n"
            f"1. Risiti Zangu (Receipts)\n"
            f"2. Ratiba & Hali ya Kikundi\n"
            f"3. Badili Lugha (English)\n"
            f"0. Toka (Exit)"
        )
    return (
        f"UMOJA CHAMA (*384*10#)\n"
        f"-------------------------\n"
        f"{user.full_name} ({user.member_number})\n"
        f"Paid: KSh {paid:,.0f}\n"
        f"Arrears: KSh {arrears:,.0f}\n"
        f"Expected: KSh {expected:,.0f}\n"
        f"Payout Date: {date_str} ({pos_str})\n"
        f"-------------------------\n"
        f"1. My Recent Receipts\n"
        f"2. Group Schedule & Shortfall\n"
        f"3. Switch Language (Kiswahili)\n"
        f"0. Exit"
    )


def _format_receipts(user: User, lang: str) -> str:
    summary = get_member_summary(user.user_id)
    recent = summary["contributions"][:4]
    lines = ["RISITI ZANGU (RECENT):" if lang == "sw" else "MY RECENT RECEIPTS:"]
    lines.append("-------------------------")
    if not recent:
        lines.append("Hakuna risiti bado." if lang == "sw" else "No receipts yet.")
    else:
        for c in recent:
            lines.append(
                f"W{c.period_number}: KSh {c.amount:,.0f} {c.payment_method} ({c.reference_code})"
            )
    lines.append("-------------------------")
    lines.append("9. Rudi Nyuma (Back) | 0. Toka" if lang == "sw" else "9. Back | 0. Exit")
    return "\n".join(lines)


def _format_group_status(user: User, lang: str) -> str:
    cycle = get_active_cycle(user.chama_id)
    if not cycle:
        return "Hakuna mzunguko hai." if lang == "sw" else "No active cycle."

    cur = get_current_period_number(cycle)
    p_sum = get_period_summary(cycle.cycle_id, cur)
    ben = p_sum["beneficiary_schedule"].member.full_name if p_sum["beneficiary_schedule"] else "-"

    if lang == "sw":
        return (
            f"HALI YA KIKUNDI (WIKI {cur})\n"
            f"-------------------------\n"
            f"Mpokeaji: {ben}\n"
            f"Lengo: KSh {p_sum['expected_pool']:,.0f}\n"
            f"Imekusanywa: KSh {p_sum['actual_collected']:,.0f}\n"
            f"Upungufu: KSh {p_sum['shortfall']:,.0f}\n"
            f"Waliolipa: {len(p_sum['paid_members'])} | Bado: {len(p_sum['unpaid_members'])}\n"
            f"-------------------------\n"
            f"9. Rudi Nyuma | 0. Toka"
        )
    return (
        f"GROUP STATUS (WEEK {cur})\n"
        f"-------------------------\n"
        f"Next Beneficiary: {ben}\n"
        f"Expected: KSh {p_sum['expected_pool']:,.0f}\n"
        f"Collected: KSh {p_sum['actual_collected']:,.0f}\n"
        f"Shortfall: KSh {p_sum['shortfall']:,.0f}\n"
        f"Paid: {len(p_sum['paid_members'])} | Unpaid: {len(p_sum['unpaid_members'])}\n"
        f"-------------------------\n"
        f"9. Back | 0. Exit"
    )


@ussd_bp.route("/ussd")
def simulator():
    session.pop("ussd_state", None)
    return render_template("ussd.html")


@ussd_bp.route("/api/ussd", methods=["POST"])
def ussd_interact():
    """Stateful JSON USSD menu engine mirroring a feature-phone *384*10# session."""
    data = request.get_json(silent=True) or {}
    user_input = (data.get("input") or "").strip()

    state = session.get("ussd_state") or {"step": "IDLE", "lang": "sw"}

    # Reset / Redial shortcode at any time
    if user_input == "*384*10#" or (state["step"] == "IDLE" and user_input == "*384*10#"):
        state = {"step": "ENTER_MEMBER", "lang": "sw"}
        session["ussd_state"] = state
        return jsonify(
            {
                "screen": (
                    "KARIBU UMOJA CHAMA (*384*10#)\n"
                    "-----------------------------\n"
                    "Weka Nambari ya Uanachama:\n"
                    "Enter Membership Number:\n"
                    "(mfano / e.g. M-005)"
                ),
                "active": True,
                "prompt": "Member No (e.g. M-005)",
            }
        )

    if state["step"] == "IDLE":
        return jsonify(
            {
                "screen": (
                    "SIMU YA KAWAIDA (BASIC PHONE)\n"
                    "-----------------------------\n"
                    "Piga *384*10# kuanza.\n"
                    "Dial *384*10# to check your\n"
                    "Chama savings & payout date."
                ),
                "active": False,
                "prompt": "Dial *384*10#",
            }
        )

    if state["step"] == "ENTER_MEMBER":
        mno = user_input.upper()
        member = User.query.filter(db.func.upper(User.member_number) == mno).first()
        if not member or not member.is_active:
            return jsonify(
                {
                    "screen": (
                        f"Nambari '{mno}' haijapatikana.\n"
                        f"Member '{mno}' not found.\n\n"
                        f"Jaribu tena (mfano M-005):"
                    ),
                    "active": True,
                    "prompt": "Member No (e.g. M-005)",
                }
            )
        state["step"] = "ENTER_PIN"
        state["user_id"] = member.user_id
        state["lang"] = member.preferred_lang
        session["ussd_state"] = state
        return jsonify(
            {
                "screen": (
                    f"Habari {member.full_name}\n"
                    f"-----------------------------\n"
                    f"Weka PIN yako (tarakimu 4):\n"
                    f"Enter your 4-digit PIN:"
                ),
                "active": True,
                "prompt": "Enter PIN (e.g. 1234)",
            }
        )

    if state["step"] == "ENTER_PIN":
        member = db.session.get(User, state.get("user_id"))
        if not member or not member.check_credential(user_input):
            session.pop("ussd_state", None)
            return jsonify(
                {
                    "screen": (
                        "PIN SI SAHIHI / INVALID PIN\n"
                        "-----------------------------\n"
                        "Kipindi kimefungwa kwa usalama.\n"
                        "Session ended. Dial *384*10#."
                    ),
                    "active": False,
                    "prompt": "Dial *384*10#",
                }
            )
        state["step"] = "MENU"
        session["ussd_state"] = state
        return jsonify(
            {
                "screen": _format_main_menu(member, state["lang"]),
                "active": True,
                "prompt": "Reply 1, 2, 3 or 0",
            }
        )

    if state["step"] == "MENU":
        member = db.session.get(User, state.get("user_id"))
        lang = state.get("lang", "sw")

        if user_input == "0":
            session.pop("ussd_state", None)
            msg = (
                "Asante kwa kutumia Umoja Chama.\nKwaheri!"
                if lang == "sw"
                else "Thank you for using Umoja Chama.\nGoodbye!"
            )
            return jsonify({"screen": msg, "active": False, "prompt": "Dial *384*10#"})

        if user_input == "1":
            return jsonify(
                {
                    "screen": _format_receipts(member, lang),
                    "active": True,
                    "prompt": "Reply 9 (Back) or 0 (Exit)",
                }
            )

        if user_input == "2":
            return jsonify(
                {
                    "screen": _format_group_status(member, lang),
                    "active": True,
                    "prompt": "Reply 9 (Back) or 0 (Exit)",
                }
            )

        if user_input == "3":
            state["lang"] = "en" if lang == "sw" else "sw"
            session["ussd_state"] = state
            return jsonify(
                {
                    "screen": _format_main_menu(member, state["lang"]),
                    "active": True,
                    "prompt": "Reply 1, 2, 3 or 0",
                }
            )

        return jsonify(
            {
                "screen": _format_main_menu(member, lang),
                "active": True,
                "prompt": "Reply 1, 2, 3 or 0",
            }
        )

    session.pop("ussd_state", None)
    return jsonify({"screen": "Session expired. Dial *384*10#.", "active": False, "prompt": "Dial *384*10#"})
