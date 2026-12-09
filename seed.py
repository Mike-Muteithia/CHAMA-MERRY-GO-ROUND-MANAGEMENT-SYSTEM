import json
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func

from app import create_app, db
from app.models import (
    AuditLog,
    Chama,
    Contribution,
    Cycle,
    Meeting,
    Notification,
    PayoutSchedule,
    ScheduleChangeRequest,
    User,
)


def seed_database():
    app = create_app()
    with app.app_context():
        db.drop_all()
        db.create_all()

        # 1. Create Chama
        chama = Chama(
            name="Umoja Women's Chama",
            village_area="Kutus, Kirinyaga County",
            contribution_amount=Decimal("500.00"),
            frequency="WEEKLY",
        )
        db.session.add(chama)
        db.session.flush()

        # 2. Create System Admin + 10 Active Chama Members
        admin = User(
            chama_id=chama.chama_id,
            member_number="ADM-001",
            full_name="System Administrator",
            phone_number="0700000001",
            village="Kutus",
            role="ADMIN",
            preferred_lang="en",
            joined_date=date(2026, 1, 10),
            is_active=True,
        )
        admin.set_credential("admin123")
        db.session.add(admin)

        members_spec = [
            ("M-001", "Mama Wambui", "0712000101", "Kutus", "CHAIRPERSON", "chair123", "sw"),
            ("M-002", "Mama Rose Akinyi", "0712000102", "Kerugoya", "TREASURER", "treas123", "sw"),
            ("M-003", "Mama Chebet", "0712000103", "Sagana", "SECRETARY", "sec123", "sw"),
            ("M-004", "Mama Achieng", "0712000104", "Sagana", "MEMBER", "1234", "sw"),
            ("M-005", "Mama Wanjiku", "0712000105", "Kutus", "MEMBER", "1234", "sw"),
            ("M-006", "Mama Atieno", "0712000106", "Kagio", "MEMBER", "1234", "sw"),
            ("M-007", "Mama Halima", "0712000107", "Baricho", "MEMBER", "1234", "sw"),
            ("M-008", "Mama Nyambura", "0712000108", "Kianyaga", "MEMBER", "1234", "sw"),
            ("M-009", "Mama Njeri", "0712000109", "Kutus", "MEMBER", "1234", "sw"),
            ("M-010", "Mama Muthoni", "0712000110", "Kerugoya", "MEMBER", "1234", "sw"),
        ]

        chama_members = []
        for idx, (mno, name, phone, village, role, secret, lang) in enumerate(members_spec):
            user = User(
                chama_id=chama.chama_id,
                member_number=mno,
                full_name=name,
                phone_number=phone,
                village=village,
                role=role,
                preferred_lang=lang,
                joined_date=date(2026, 1, 15) + timedelta(days=idx),
                is_active=True,
            )
            user.set_credential(secret)
            db.session.add(user)
            chama_members.append(user)

        db.session.flush()

        treasurer = chama_members[1]
        secretary = chama_members[2]

        # 3. Create Cycle #1 (Week 5 lands on Friday, 24 Apr 2026)
        cycle_start = date(2026, 3, 27)
        expected_pool = Decimal("500.00") * len(chama_members)  # KSh 5,000.00

        cycle = Cycle(
            chama_id=chama.chama_id,
            cycle_name="Cycle 1 - 2026 (Weekly KSh 500)",
            start_date=cycle_start,
            expected_pool_amt=expected_pool,
            status="ACTIVE",
        )
        db.session.add(cycle)
        db.session.flush()

        # 4. Create 10 Payout Schedule Slots
        schedules = []
        for pos, member in enumerate(chama_members, start=1):
            sched_date = cycle_start + timedelta(weeks=pos - 1)
            if pos <= 3:
                status = "COMPLETED"
                paid_amt = expected_pool
                paid_at = datetime.combine(sched_date, datetime.min.time()) + timedelta(hours=15)
                rec_by = treasurer.user_id
            elif pos == 4:
                status = "PARTIALLY_FUNDED"
                paid_amt = Decimal("0.00")
                paid_at = None
                rec_by = None
            else:
                status = "UPCOMING"
                paid_amt = Decimal("0.00")
                paid_at = None
                rec_by = None

            slot = PayoutSchedule(
                cycle_id=cycle.cycle_id,
                member_id=member.user_id,
                position_number=pos,
                scheduled_date=sched_date,
                expected_amount=expected_pool,
                actual_paid_amount=paid_amt,
                status=status,
                paid_at=paid_at,
                recorded_by_id=rec_by,
            )
            db.session.add(slot)
            schedules.append(slot)

        db.session.flush()

        # 5. Seed Contributions (Weeks 1-3: 10/10 paid; Week 4: 8/10 paid)
        receipt_seq = 1
        for week in range(1, 5):
            paying_members = chama_members if week <= 3 else chama_members[:8]
            week_dt = datetime.combine(
                cycle_start + timedelta(weeks=week - 1), datetime.min.time()
            ) + timedelta(hours=11)

            for m_idx, member in enumerate(paying_members):
                is_mpesa = (week + m_idx) % 4 == 0
                method = "MPESA" if is_mpesa else "CASH"
                ref_code = (
                    f"UBK{week}M{m_idx + 1:02d}X{receipt_seq:02d}"
                    if is_mpesa
                    else f"CHM-2026-{receipt_seq:04d}"
                )

                contrib = Contribution(
                    chama_id=chama.chama_id,
                    cycle_id=cycle.cycle_id,
                    period_number=week,
                    member_id=member.user_id,
                    amount=Decimal("500.00"),
                    payment_method=method,
                    reference_code=ref_code,
                    entry_type="PAYMENT",
                    recorded_by_id=treasurer.user_id,
                    recorded_at=week_dt + timedelta(minutes=m_idx * 4),
                )
                db.session.add(contrib)

                if week == 4:
                    db.session.add(
                        Notification(
                            member_id=member.user_id,
                            channel="SMS_SIM",
                            category="RECEIPT",
                            message_en=(
                                f"Umoja Chama: Received KSh 500 ({method}) for Week 4. "
                                f"Receipt: {ref_code}. Total paid: KSh 2,000."
                            ),
                            message_sw=(
                                f"Umoja Chama: Tumepokea KSh 500 ({method}) ya Wiki 4. "
                                f"Risiti: {ref_code}. Jumla uliyochanga: KSh 2,000."
                            ),
                        )
                    )
                receipt_seq += 1

        # 6. Arrears Alerts for Unpaid Week 4 Members (M-009 & M-010)
        for unpaid_member in chama_members[8:]:
            db.session.add(
                Notification(
                    member_id=unpaid_member.user_id,
                    channel="SMS_SIM",
                    category="MISSED",
                    message_en=(
                        f"Reminder {unpaid_member.full_name}: Your Week 4 contribution of "
                        f"KSh 500 is outstanding. Please pay to complete Mama Achieng's payout."
                    ),
                    message_sw=(
                        f"Ukumbusho {unpaid_member.full_name}: Mchango wako wa Wiki 4 wa "
                        f"KSh 500 bado haujapokelewa. Tafadhali lipa kukamilisha malipo ya Mama Achieng."
                    ),
                )
            )

        # 7. Approaching Payout Alert for Mama Wanjiku (Position #5)
        db.session.add(
            Notification(
                member_id=chama_members[4].user_id,
                channel="SMS_SIM",
                category="PAYOUT_ALERT",
                message_en=(
                    "Good news Mama Wanjiku! You are next in line (Position #5) "
                    "to receive KSh 5,000 on Friday, 24 Apr 2026."
                ),
                message_sw=(
                    "Habari njema Mama Wanjiku! Wewe ndiwe unayefuata (Nafasi #5) "
                    "kupokea KSh 5,000 siku ya Ijumaa, 24 Apr 2026."
                ),
            )
        )

        # 8. Pending Swap Request (#5 Mama Wanjiku <-> #7 Mama Halima)
        swap_req = ScheduleChangeRequest(
            cycle_id=cycle.cycle_id,
            schedule_a_id=schedules[4].schedule_id,
            schedule_b_id=schedules[6].schedule_id,
            reason="Medical hospital bill emergency — agreed by both members",
            requested_by_id=treasurer.user_id,
            status="PENDING",
        )
        db.session.add(swap_req)
        db.session.flush()

        # 9. Upcoming Village Meeting
        meeting = Meeting(
            chama_id=chama.chama_id,
            meeting_date=datetime(2026, 4, 24, 14, 0),
            venue="Kutus Chief's Camp Shade",
            agenda="Week 5 contribution collection, Week 4 shortfall clearance, and Mama Halima swap approval.",
            created_by_id=secretary.user_id,
        )
        db.session.add(meeting)

        # 10. Initial Governance Audit Logs
        db.session.add_all(
            [
                AuditLog(
                    actor_id=secretary.user_id,
                    action="CREATE_CHAMA",
                    entity_type="Chama",
                    entity_id=chama.chama_id,
                    new_value_json=json.dumps(
                        {"name": chama.name, "amount": "500.00", "frequency": "WEEKLY"}
                    ),
                    reason="Initial Chama registration",
                ),
                AuditLog(
                    actor_id=treasurer.user_id,
                    action="DISBURSE_PAYOUT",
                    entity_type="PayoutSchedule",
                    entity_id=schedules[2].schedule_id,
                    new_value_json=json.dumps(
                        {"week": 3, "beneficiary": "Mama Chebet", "amount": "5000.00"}
                    ),
                    reason="Week 3 full pool collected (10/10 paid)",
                ),
                AuditLog(
                    actor_id=treasurer.user_id,
                    action="REQUEST_SCHEDULE_SWAP",
                    entity_type="ScheduleChangeRequest",
                    entity_id=swap_req.request_id,
                    new_value_json=json.dumps({"pos_a": 5, "pos_b": 7}),
                    reason=swap_req.reason,
                ),
            ]
        )

        db.session.commit()

        wk4_total = (
            db.session.query(func.coalesce(func.sum(Contribution.amount), 0))
            .filter_by(cycle_id=cycle.cycle_id, period_number=4)
            .scalar()
        )
        print("=== DATABASE SEEDED SUCCESSFULLY ===")
        print(f"Chama: {chama.name} (KSh {chama.contribution_amount}/week)")
        print(f"Users: {User.query.count()} (1 Admin + 10 Active Members)")
        print(f"Payout Schedules: {PayoutSchedule.query.count()} weeks")
        print(f"Contributions: {Contribution.query.count()} entries")
        print(
            f"Week 4 Check -> Expected: KSh {cycle.expected_pool_amt} | "
            f"Actual: KSh {wk4_total:.2f} | "
            f"Shortfall: KSh {cycle.expected_pool_amt - Decimal(str(wk4_total)):.2f}"
        )
        print(
            f"Pending Swap Requests: "
            f"{ScheduleChangeRequest.query.filter_by(status='PENDING').count()}"
        )
        print(f"SMS Notifications Queued: {Notification.query.count()}")
        print(f"Audit Logs: {AuditLog.query.count()}")


if __name__ == "__main__":
    seed_database()
