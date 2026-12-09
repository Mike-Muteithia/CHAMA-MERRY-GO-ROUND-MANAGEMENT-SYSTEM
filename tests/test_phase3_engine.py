from datetime import date, timedelta
from decimal import Decimal

import pytest
from flask import jsonify
from flask_login import login_user

from app import create_app, db
from app.decorators import role_required
from app.models import (
    AuditLog,
    Chama,
    Contribution,
    Cycle,
    Notification,
    PayoutSchedule,
    User,
)
from app.services.audit import detect_anomalies
from app.services.finance import (
    FinanceRuleError,
    create_cycle_with_schedule,
    deactivate_member,
    decide_schedule_swap,
    disburse_payout,
    get_group_financial_report,
    get_member_summary,
    get_period_summary,
    record_contribution,
    request_schedule_swap,
    reverse_contribution,
)
from config import TestingConfig


@pytest.fixture
def app_ctx():
    app = create_app(TestingConfig)

    # Register minimal test routes to verify @role_required RBAC isolation
    @app.route("/test-login/<int:uid>")
    def _test_login(uid):
        user = db.session.get(User, uid)
        login_user(user)
        return jsonify({"logged_in": user.member_number})

    @app.route("/api/treasurer-only")
    @role_required("TREASURER")
    def _treasurer_only():
        return jsonify({"ok": True})

    with app.app_context():
        db.create_all()

        chama = Chama(
            name="Umoja Test Chama",
            village_area="Kutus",
            contribution_amount=Decimal("500.00"),
            frequency="WEEKLY",
        )
        db.session.add(chama)
        db.session.flush()

        specs = [
            ("M-001", "Mama Wambui", "CHAIRPERSON"),
            ("M-002", "Mama Rose", "TREASURER"),
            ("M-003", "Mama Chebet", "SECRETARY"),
            ("M-004", "Mama Achieng", "MEMBER"),
            ("M-005", "Mama Wanjiku", "MEMBER"),
            ("M-006", "Mama Atieno", "MEMBER"),
            ("M-007", "Mama Halima", "MEMBER"),
            ("M-008", "Mama Nyambura", "MEMBER"),
            ("M-009", "Mama Njeri", "MEMBER"),
            ("M-010", "Mama Muthoni", "MEMBER"),
        ]
        members = []
        for mno, name, role in specs:
            u = User(
                chama_id=chama.chama_id,
                member_number=mno,
                full_name=name,
                phone_number="0712000000",
                village="Kutus",
                role=role,
                preferred_lang="sw",
                joined_date=date(2026, 1, 15),
                is_active=True,
            )
            u.set_credential("1234")
            db.session.add(u)
            members.append(u)
        db.session.commit()

        cycle = create_cycle_with_schedule(
            actor=members[1],
            chama_id=chama.chama_id,
            cycle_name="Test Cycle 1",
            start_date=date(2026, 3, 27),
        )

        yield {
            "app": app,
            "chama": chama,
            "cycle": cycle,
            "chair": members[0],
            "treasurer": members[1],
            "secretary": members[2],
            "members": members,
        }

        db.session.remove()
        db.drop_all()


def test_cash_mpesa_and_offline_dedup(app_ctx):
    treasurer = app_ctx["treasurer"]
    cycle = app_ctx["cycle"]
    m5 = app_ctx["members"][4]

    # Cash contribution (Rule 17)
    c1, dup1 = record_contribution(treasurer, cycle.cycle_id, 1, m5.user_id, "500.00", "CASH")
    assert not dup1
    assert c1.payment_method == "CASH"
    assert c1.reference_code.startswith("CHM-")

    # M-Pesa contribution (Rule 11)
    c2, dup2 = record_contribution(
        treasurer, cycle.cycle_id, 2, m5.user_id, "500.00", "MPESA", mpesa_ref="UBK92X10P"
    )
    assert not dup2
    assert c2.payment_method == "MPESA"
    assert c2.reference_code == "UBK92X10P"

    # Offline UUID deduplication (Module G)
    uuid_val = "11111111-2222-3333-4444-555555555555"
    c3, dup3 = record_contribution(
        treasurer, cycle.cycle_id, 3, m5.user_id, "500.00", "CASH", client_offline_uuid=uuid_val
    )
    c3_retry, dup3_retry = record_contribution(
        treasurer, cycle.cycle_id, 3, m5.user_id, "500.00", "CASH", client_offline_uuid=uuid_val
    )
    assert not dup3 and dup3_retry
    assert c3.contribution_id == c3_retry.contribution_id
    assert Notification.query.filter_by(member_id=m5.user_id, category="RECEIPT").count() == 3


def test_shortfall_blocks_false_completion_then_allows_full_payout(app_ctx):
    treasurer = app_ctx["treasurer"]
    cycle = app_ctx["cycle"]
    members = app_ctx["members"]

    # Only 8 of 10 pay for Week 1 -> KSh 4,000 actual vs KSh 5,000 expected
    for m in members[:8]:
        record_contribution(treasurer, cycle.cycle_id, 1, m.user_id, "500.00", "CASH")

    summary = get_period_summary(cycle.cycle_id, 1)
    assert summary["expected_pool"] == Decimal("5000.00")
    assert summary["actual_collected"] == Decimal("4000.00")
    assert summary["shortfall"] == Decimal("1000.00")
    assert len(summary["unpaid_members"]) == 2

    slot_wk1 = summary["beneficiary_schedule"]
    assert slot_wk1.status == "PARTIALLY_FUNDED"

    # Rule 19: must block marking partially funded payout as COMPLETED
    with pytest.raises(FinanceRuleError, match="Shortfall"):
        disburse_payout(treasurer, slot_wk1.schedule_id, allow_partial=False)

    # Explicit partial disbursement keeps status PARTIALLY_FUNDED (never COMPLETED)
    disburse_payout(treasurer, slot_wk1.schedule_id, allow_partial=True)
    assert slot_wk1.status == "PARTIALLY_FUNDED"
    assert slot_wk1.actual_paid_amount == Decimal("4000.00")

    # Record final 2 payments -> shortfall drops to 0 -> payout completes cleanly
    for m in members[8:]:
        record_contribution(treasurer, cycle.cycle_id, 1, m.user_id, "500.00", "CASH")

    disburse_payout(treasurer, slot_wk1.schedule_id, allow_partial=False)
    assert slot_wk1.status == "COMPLETED"
    assert slot_wk1.actual_paid_amount == Decimal("5000.00")


def test_immutable_reversal_and_anomaly_alert(app_ctx):
    treasurer = app_ctx["treasurer"]
    cycle = app_ctx["cycle"]
    m4, m5 = app_ctx["members"][3], app_ctx["members"][4]

    c1, _ = record_contribution(treasurer, cycle.cycle_id, 1, m4.user_id, "500.00", "CASH")
    c2, _ = record_contribution(treasurer, cycle.cycle_id, 1, m5.user_id, "500.00", "CASH")

    # Reversal requires a clear reason
    with pytest.raises(FinanceRuleError):
        reverse_contribution(treasurer, c1.contribution_id, "")

    rev1 = reverse_contribution(treasurer, c1.contribution_id, "Recorded under wrong member")
    assert rev1.entry_type == "REVERSAL"
    assert rev1.amount == Decimal("-500.00")
    assert rev1.reverses_id == c1.contribution_id

    # Cannot reverse the same entry twice
    with pytest.raises(FinanceRuleError, match="already been reversed"):
        reverse_contribution(treasurer, c1.contribution_id, "Second attempt")

    # Second reversal within 24h triggers Chairperson anomaly alert
    reverse_contribution(treasurer, c2.contribution_id, "Duplicate cash entry error")
    alerts = detect_anomalies(app_ctx["chama"].chama_id)
    assert any(a["code"] == "FREQUENT_REVERSALS" for a in alerts)
    assert AuditLog.query.filter_by(action="REVERSE_CONTRIBUTION").count() == 2


def test_schedule_swap_requires_chairperson_approval(app_ctx):
    chair = app_ctx["chair"]
    treasurer = app_ctx["treasurer"]
    cycle = app_ctx["cycle"]

    slot_5 = PayoutSchedule.query.filter_by(cycle_id=cycle.cycle_id, position_number=5).first()
    slot_7 = PayoutSchedule.query.filter_by(cycle_id=cycle.cycle_id, position_number=7).first()
    orig_m5, orig_m7 = slot_5.member_id, slot_7.member_id

    req = request_schedule_swap(
        treasurer, cycle.cycle_id, slot_5.schedule_id, slot_7.schedule_id, "Hospital bill emergency"
    )
    assert req.status == "PENDING"
    assert slot_5.position_number == 5  # Unchanged before approval

    # Treasurer cannot self-approve
    with pytest.raises(FinanceRuleError, match="Only the Chairperson"):
        decide_schedule_swap(treasurer, req.request_id, approve=True)

    # Chairperson approves -> positions & dates swap atomically
    decide_schedule_swap(chair, req.request_id, approve=True)
    assert req.status == "APPROVED"
    assert slot_5.position_number == 7 and slot_5.member_id == orig_m5
    assert slot_7.position_number == 5 and slot_7.member_id == orig_m7


def test_member_summary_deactivation_and_rbac_isolation(app_ctx):
    app = app_ctx["app"]
    chair = app_ctx["chair"]
    treasurer = app_ctx["treasurer"]
    cycle = app_ctx["cycle"]
    m5 = app_ctx["members"][4]

    record_contribution(treasurer, cycle.cycle_id, 1, m5.user_id, "500.00", "CASH")
    msum = get_member_summary(m5.user_id, cycle.cycle_id)
    assert msum["total_contributed"] == Decimal("500.00")
    assert msum["arrears"] == Decimal("0.00")
    assert msum["expected_payout"] == Decimal("5000.00")

    # Rule 16: Soft-delete preserves past contributions
    deactivate_member(chair, m5.user_id, "Relocated to another county")
    assert m5.is_active is False
    assert Contribution.query.filter_by(member_id=m5.user_id).count() == 1

    # RBAC test: Ordinary Member blocked (403), Treasurer allowed (200)
    client = app.test_client()
    m6 = app_ctx["members"][5]
    client.get(f"/test-login/{m6.user_id}")
    assert client.get("/api/treasurer-only").status_code == 403

    client.get(f"/test-login/{treasurer.user_id}")
    assert client.get("/api/treasurer-only").status_code == 200

    # Group report math check
    report = get_group_financial_report(cycle.cycle_id)
    assert report["total_actual_collected"] == Decimal("500.00")
