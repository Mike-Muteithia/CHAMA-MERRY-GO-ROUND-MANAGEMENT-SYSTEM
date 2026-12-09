from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from app import create_app, db
from app.models import (
    AuditLog,
    Chama,
    Contribution,
    Cycle,
    Notification,
    PayoutSchedule,
    User,
)
from app.services.finance import (
    FinanceRuleError,
    deactivate_member,
    decide_schedule_swap,
    disburse_payout,
    get_period_summary,
    record_contribution,
    request_schedule_swap,
    reverse_contribution,
)
from config import TestingConfig


@pytest.fixture
def full_env():
    """Create the exact 10-member KSh 500/week Cycle 1 state (Week 4 has 8/10 paid)."""
    app = create_app(TestingConfig)
    with app.app_context():
        db.create_all()

        chama = Chama(
            name="Umoja Women's Chama",
            village_area="Kutus, Kirinyaga County",
            contribution_amount=Decimal("500.00"),
            frequency="WEEKLY",
        )
        db.session.add(chama)
        db.session.flush()

        specs = [
            ("M-001", "Mama Wambui", "CHAIRPERSON", "chair123"),
            ("M-002", "Mama Rose Akinyi", "TREASURER", "treas123"),
            ("M-003", "Mama Chebet", "SECRETARY", "sec123"),
            ("M-004", "Mama Achieng", "MEMBER", "1234"),
            ("M-005", "Mama Wanjiku", "MEMBER", "1234"),
            ("M-006", "Mama Atieno", "MEMBER", "1234"),
            ("M-007", "Mama Halima", "MEMBER", "1234"),
            ("M-008", "Mama Nyambura", "MEMBER", "1234"),
            ("M-009", "Mama Njeri", "MEMBER", "1234"),
            ("M-010", "Mama Muthoni", "MEMBER", "1234"),
        ]
        members = []
        for idx, (mno, name, role, secret) in enumerate(specs):
            u = User(
                chama_id=chama.chama_id,
                member_number=mno,
                full_name=name,
                phone_number=f"07120001{idx + 1:02d}",
                village="Kutus",
                role=role,
                preferred_lang="sw",
                joined_date=date(2026, 1, 15) + timedelta(days=idx),
                is_active=True,
            )
            u.set_credential(secret)
            db.session.add(u)
            members.append(u)
        db.session.flush()

        cycle_start = date(2026, 3, 27)  # Position #5 = Friday, 24 Apr 2026
        expected_pool = Decimal("5000.00")
        cycle = Cycle(
            chama_id=chama.chama_id,
            cycle_name="Cycle 1 - 2026 (Weekly KSh 500)",
            start_date=cycle_start,
            expected_pool_amt=expected_pool,
            status="ACTIVE",
        )
        db.session.add(cycle)
        db.session.flush()

        schedules = []
        for pos, m in enumerate(members, start=1):
            sched_dt = cycle_start + timedelta(weeks=pos - 1)
            slot = PayoutSchedule(
                cycle_id=cycle.cycle_id,
                member_id=m.user_id,
                position_number=pos,
                scheduled_date=sched_dt,
                expected_amount=expected_pool,
                actual_paid_amount=expected_pool if pos <= 3 else Decimal("0.00"),
                status="COMPLETED" if pos <= 3 else ("PARTIALLY_FUNDED" if pos == 4 else "UPCOMING"),
                paid_at=datetime(2026, 4, 10, 15, 0) if pos <= 3 else None,
                recorded_by_id=members[1].user_id if pos <= 3 else None,
            )
            db.session.add(slot)
            schedules.append(slot)
        db.session.flush()

        seq = 1
        for wk in range(1, 5):
            payers = members if wk <= 3 else members[:8]
            for m in payers:
                db.session.add(
                    Contribution(
                        chama_id=chama.chama_id,
                        cycle_id=cycle.cycle_id,
                        period_number=wk,
                        member_id=m.user_id,
                        amount=Decimal("500.00"),
                        payment_method="CASH",
                        reference_code=f"CHM-2026-{seq:04d}",
                        entry_type="PAYMENT",
                        recorded_by_id=members[1].user_id,
                    )
                )
                seq += 1
        db.session.commit()

        yield {
            "app": app,
            "client": app.test_client(),
            "chama": chama,
            "cycle": cycle,
            "chair": members[0],
            "treasurer": members[1],
            "secretary": members[2],
            "members": members,
            "schedules": schedules,
        }

        db.session.remove()
        db.drop_all()


def _login(client, member_number, credential):
    return client.post(
        "/login",
        data={"member_number": member_number, "credential": credential},
        follow_redirects=True,
    )


def test_tc01_unique_member_number_per_chama(full_env):
    client = full_env["client"]
    _login(client, "M-003", "sec123")
    resp = client.post(
        "/group/members/add",
        data={
            "member_number": "M-001",
            "full_name": "Duplicate Member",
            "phone_number": "0712999999",
            "village": "Kutus",
            "credential": "1234",
        },
        follow_redirects=True,
    )
    assert b"Rule 10 Error" in resp.data
    assert User.query.filter_by(member_number="M-001").count() == 1


def test_tc02_cash_contribution_receipt_and_sms(full_env):
    treasurer = full_env["treasurer"]
    cycle = full_env["cycle"]
    m9 = full_env["members"][8]
    c, is_dup = record_contribution(treasurer, cycle.cycle_id, 4, m9.user_id, "500.00", "CASH")
    assert not is_dup
    assert c.payment_method == "CASH"
    assert c.reference_code.startswith("CHM-")
    assert Notification.query.filter_by(member_id=m9.user_id, category="RECEIPT").count() == 1


def test_tc03_mpesa_contribution_reference_and_audit(full_env):
    treasurer = full_env["treasurer"]
    cycle = full_env["cycle"]
    m10 = full_env["members"][9]
    c, _ = record_contribution(
        treasurer, cycle.cycle_id, 4, m10.user_id, "500.00", "MPESA", mpesa_ref="UBK92X10P"
    )
    assert c.payment_method == "MPESA"
    assert c.reference_code == "UBK92X10P"
    assert AuditLog.query.filter_by(action="RECORD_CONTRIBUTION", entity_id=c.contribution_id).count() == 1


def test_tc04_week4_expected_actual_shortfall_math(full_env):
    summary = get_period_summary(full_env["cycle"].cycle_id, 4)
    assert summary["expected_pool"] == Decimal("5000.00")
    assert summary["actual_collected"] == Decimal("4000.00")
    assert summary["shortfall"] == Decimal("1000.00")


def test_tc05_block_marking_partial_payout_completed(full_env):
    treasurer = full_env["treasurer"]
    slot4 = full_env["schedules"][3]
    with pytest.raises(FinanceRuleError, match="Shortfall"):
        disburse_payout(treasurer, slot4.schedule_id, allow_partial=False)
    assert slot4.status == "PARTIALLY_FUNDED"


def test_tc06_block_duplicate_payout_in_same_cycle(full_env):
    dup = PayoutSchedule(
        cycle_id=full_env["cycle"].cycle_id,
        member_id=full_env["members"][0].user_id,
        position_number=11,
        scheduled_date=date(2026, 6, 12),
        expected_amount=Decimal("5000.00"),
    )
    db.session.add(dup)
    with pytest.raises(IntegrityError):
        db.session.commit()
    db.session.rollback()


def test_tc07_clear_shortfall_then_complete_payout(full_env):
    treasurer = full_env["treasurer"]
    cycle = full_env["cycle"]
    slot4 = full_env["schedules"][3]
    record_contribution(treasurer, cycle.cycle_id, 4, full_env["members"][8].user_id, "500.00", "CASH")
    record_contribution(treasurer, cycle.cycle_id, 4, full_env["members"][9].user_id, "500.00", "CASH")
    assert get_period_summary(cycle.cycle_id, 4)["shortfall"] == Decimal("0.00")
    disburse_payout(treasurer, slot4.schedule_id, allow_partial=False)
    assert slot4.status == "COMPLETED"
    assert slot4.actual_paid_amount == Decimal("5000.00")


def test_tc08_schedule_swap_requires_chairperson_approval(full_env):
    chair = full_env["chair"]
    treasurer = full_env["treasurer"]
    cycle = full_env["cycle"]
    slot5 = full_env["schedules"][4]
    slot7 = full_env["schedules"][6]

    req = request_schedule_swap(
        treasurer, cycle.cycle_id, slot5.schedule_id, slot7.schedule_id, "Medical hospital emergency"
    )
    assert req.status == "PENDING"
    assert slot5.position_number == 5  # Unchanged while PENDING

    decide_schedule_swap(chair, req.request_id, approve=True)
    assert req.status == "APPROVED"
    assert slot5.position_number == 7
    assert slot7.position_number == 5


def test_tc09_deny_direct_delete_or_put_on_contributions(full_env):
    client = full_env["client"]
    _login(client, "M-002", "treas123")
    before = Contribution.query.count()
    assert client.delete("/finance/contributions").status_code == 405
    assert client.put("/finance/contributions").status_code == 405
    assert client.delete("/finance/receipt/1").status_code == 405
    assert Contribution.query.count() == before


def test_tc10_traceable_reversal_with_reason_and_audit(full_env):
    treasurer = full_env["treasurer"]
    orig = Contribution.query.filter_by(period_number=4).first()
    rev = reverse_contribution(treasurer, orig.contribution_id, "Wrong member selected")
    assert rev.entry_type == "REVERSAL"
    assert rev.amount == Decimal("-500.00")
    assert rev.reverses_id == orig.contribution_id
    assert AuditLog.query.filter_by(action="REVERSE_CONTRIBUTION", entity_id=rev.contribution_id).count() == 1


def test_tc11_deactivation_retains_historical_records(full_env):
    chair = full_env["chair"]
    m8 = full_env["members"][7]
    deactivate_member(chair, m8.user_id, "Relocated out of county")
    assert m8.is_active is False
    assert Contribution.query.filter_by(member_id=m8.user_id).count() == 4


def test_tc12_rbac_blocks_ordinary_member_from_treasurer_route(full_env):
    client = full_env["client"]
    _login(client, "M-005", "1234")
    assert client.get("/finance/contributions").status_code == 403


def test_tc13_member_self_check_displays_exact_figures(full_env):
    client = full_env["client"]
    _login(client, "M-005", "1234")
    page = client.get("/member/").data
    assert b"KSh 2,000.00" in page
    assert b"KSh 5,000.00" in page
    assert b"24 Apr 2026" in page


def test_tc14_bilingual_toggle_sw_and_en(full_env):
    client = full_env["client"]
    _login(client, "M-005", "1234")
    client.get("/lang/sw", follow_redirects=True)
    assert b"Jumla Uliyochanga" in client.get("/member/").data
    client.get("/lang/en", follow_redirects=True)
    assert b"Total You Have Contributed" in client.get("/member/").data


def test_tc15_audio_assist_payload_in_kiswahili(full_env):
    client = full_env["client"]
    _login(client, "M-005", "1234")
    client.get("/lang/sw", follow_redirects=True)
    html = client.get("/member/").data.decode("utf-8")
    assert 'id="audio-summary-btn"' in html
    assert "Habari Mama Wanjiku" in html
    assert "2000" in html and "5000" in html


def test_tc16_ussd_basic_phone_matches_member_records(full_env):
    client = full_env["client"]
    client.post("/api/ussd", json={"input": "*384*10#"})
    client.post("/api/ussd", json={"input": "M-005"})
    res = client.post("/api/ussd", json={"input": "1234"}).get_json()
    assert "Umechanga: KSh 2,000" in res["screen"]
    assert "Deni (Arrears): KSh 0" in res["screen"]
    assert "Utapokea: KSh 5,000" in res["screen"]
    assert "24 Apr 2026 (#5)" in res["screen"]


def test_tc17_offline_sync_deduplicates_retries(full_env):
    client = full_env["client"]
    _login(client, "M-002", "treas123")
    payload = {
        "items": [
            {
                "client_offline_uuid": "11111111-aaaa-bbbb-cccc-000000000001",
                "cycle_id": full_env["cycle"].cycle_id,
                "period_number": 4,
                "member_id": full_env["members"][8].user_id,
                "amount": "500.00",
                "payment_method": "CASH",
            },
            {
                "client_offline_uuid": "11111111-aaaa-bbbb-cccc-000000000002",
                "cycle_id": full_env["cycle"].cycle_id,
                "period_number": 4,
                "member_id": full_env["members"][9].user_id,
                "amount": "500.00",
                "payment_method": "CASH",
            },
        ]
    }
    r1 = client.post("/api/contributions/sync", json=payload).get_json()
    r2 = client.post("/api/contributions/sync", json=payload).get_json()
    assert len(r1["synced"]) == 2 and len(r1["duplicates"]) == 0
    assert len(r2["synced"]) == 0 and len(r2["duplicates"]) == 2


def test_tc18_printable_statement_and_csv_export(full_env):
    client = full_env["client"]
    _login(client, "M-005", "1234")
    stmt = client.get("/member/statement").data
    assert b"KSh 2,000.00" in stmt

    client.get("/logout")
    _login(client, "M-002", "treas123")
    csv_resp = client.get("/reports/export/csv")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.content_type
    assert b"5000.00,4000.00,1000.00" in csv_resp.data

    css_resp = client.get("/static/css/accessible.css")
    assert b"@media print" in css_resp.data
