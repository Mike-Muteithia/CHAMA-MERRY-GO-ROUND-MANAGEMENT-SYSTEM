from decimal import Decimal
from typing import List

from app import db
from app.models import Meeting, Notification, PayoutSchedule, User


def queue_notification(
    member_id: int,
    category: str,
    message_en: str,
    message_sw: str,
    channel: str = "SMS_SIM",
) -> Notification:
    """Stage a bilingual notification inside the current DB transaction."""
    notif = Notification(
        member_id=member_id,
        channel=channel,
        category=category,
        message_en=message_en,
        message_sw=message_sw,
        status="SENT",
    )
    db.session.add(notif)
    return notif


def notify_contribution_receipt(
    member: User,
    amount: Decimal,
    method: str,
    period_number: int,
    reference_code: str,
    cumulative_total: Decimal,
) -> Notification:
    msg_en = (
        f"{member.chama.name}: Received KSh {amount:,.2f} ({method}) for Week {period_number}. "
        f"Receipt: {reference_code}. Total contributed: KSh {cumulative_total:,.2f}."
    )
    msg_sw = (
        f"{member.chama.name}: Tumepokea KSh {amount:,.2f} ({method}) ya Wiki {period_number}. "
        f"Risiti: {reference_code}. Jumla uliyochanga: KSh {cumulative_total:,.2f}."
    )
    return queue_notification(member.user_id, "RECEIPT", msg_en, msg_sw)


def notify_payout_disbursed(
    schedule: PayoutSchedule, actual_amount: Decimal, is_partial: bool
) -> Notification:
    member = schedule.member
    if is_partial:
        shortfall = schedule.expected_amount - actual_amount
        msg_en = (
            f"{member.chama.name}: Partial payout of KSh {actual_amount:,.2f} recorded for Week "
            f"{schedule.position_number}. Outstanding shortfall balance: KSh {shortfall:,.2f}."
        )
        msg_sw = (
            f"{member.chama.name}: Sehemu ya malipo ya KSh {actual_amount:,.2f} ya Wiki "
            f"{schedule.position_number} imerekodiwa. Salio linalobaki: KSh {shortfall:,.2f}."
        )
    else:
        msg_en = (
            f"Congratulations {member.full_name}! Your Week {schedule.position_number} "
            f"payout of KSh {actual_amount:,.2f} has been completed."
        )
        msg_sw = (
            f"Hongera {member.full_name}! Malipo yako ya Wiki {schedule.position_number} "
            f"ya KSh {actual_amount:,.2f} yamekamilika."
        )
    return queue_notification(member.user_id, "PAYOUT_ALERT", msg_en, msg_sw)


def notify_schedule_swap(slot_a: PayoutSchedule, slot_b: PayoutSchedule) -> List[Notification]:
    created = []
    for slot in (slot_a, slot_b):
        date_str = slot.scheduled_date.strftime("%d %b %Y")
        msg_en = (
            f"Schedule Update ({slot.member.chama.name}): Your payout turn has been updated "
            f"with Chairperson approval to Position #{slot.position_number} ({date_str})."
        )
        msg_sw = (
            f"Mabadiliko ya Ratiba ({slot.member.chama.name}): Zamu yako ya kupokea imebadilishwa "
            f"kwa idhini ya Mwenyekiti kuwa Nafasi #{slot.position_number} ({date_str})."
        )
        created.append(
            queue_notification(slot.member_id, "PAYOUT_ALERT", msg_en, msg_sw)
        )
    return created


def send_missed_contribution_alerts(
    unpaid_members: List[User], period_number: int, agreed_amount: Decimal
) -> int:
    count = 0
    for member in unpaid_members:
        msg_en = (
            f"Reminder {member.full_name}: Your Week {period_number} contribution of "
            f"KSh {agreed_amount:,.2f} is still outstanding."
        )
        msg_sw = (
            f"Ukumbusho {member.full_name}: Mchango wako wa Wiki {period_number} wa "
            f"KSh {agreed_amount:,.2f} bado haujapokelewa."
        )
        queue_notification(member.user_id, "MISSED", msg_en, msg_sw)
        count += 1
    return count


def send_meeting_reminders(meeting: Meeting, members: List[User]) -> int:
    dt_str = meeting.meeting_date.strftime("%a, %d %b %Y at %H:%M")
    count = 0
    for member in members:
        msg_en = f"Meeting Reminder ({meeting.chama.name}): {dt_str} at {meeting.venue}. Agenda: {meeting.agenda}"
        msg_sw = f"Ukumbusho wa Mkutano ({meeting.chama.name}): {dt_str}, mahali: {meeting.venue}. Ajenda: {meeting.agenda}"
        queue_notification(member.user_id, "MEETING", msg_en, msg_sw)
        count += 1
    return count
