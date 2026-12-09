from datetime import date
from decimal import Decimal

import pytest

from app import create_app, db
from app.models import Chama, User
from app.services.finance import create_cycle_with_schedule, record_contribution
from config import TestingConfig


@pytest.fixture
def web_client():
    app = create_app(TestingConfig)
    with app.app_context():
        db.create_all()

        chama = Chama(
            name="Umoja Women's Chama",
            village_area="Kutus",
            contribution_amount=Decimal("500.00"),
            frequency="WEEKLY",
        )
        db.session.add(chama)
        db.session.flush()

        specs = [
            ("M-001", "Mama Wambui", "CHAIRPERSON", "chair123"),
            ("M-002", "Mama Rose", "TREASURER", "treas123"),
            ("M-003", "Mama Chebet", "SECRETARY", "sec123"),
            ("M-004", "Mama Achieng", "MEMBER", "1234"),
            ("M-005", "Mama Wanjiku", "MEMBER", "1234"),
        ]
        users = []
        for mno, name, role, secret in specs:
            u = User(
                chama_id=chama.chama_id,
                member_number=mno,
                full_name=name,
                phone_number="0712000100",
                village="Kutus",
                role=role,
                preferred_lang="sw",
                joined_date=date(2026, 1, 15),
                is_active=True,
            )
            u.set_credential(secret)
            db.session.add(u)
            users.append(u)
        db.session.commit()

        cycle = create_cycle_with_schedule(
            actor=users[1],
            chama_id=chama.chama_id,
            cycle_name="Cycle 1 - 2026",
            start_date=date(2026, 3, 27),
        )
        # M-005 pays Week 1 (KSh 500 Cash)
        record_contribution(users[1], cycle.cycle_id, 1, users[4].user_id, "500.00", "CASH")

        yield {"client": app.test_client(), "cycle_id": cycle.cycle_id, "m5_id": users[4].user_id}

        db.session.remove()
        db.drop_all()


def test_ussd_full_member_self_check_flow(web_client):
    client = web_client["client"]

    # 1. Load simulator page without web login
    assert client.get("/ussd").status_code == 200

    # 2. Dial *384*10#
    r1 = client.post("/api/ussd", json={"input": "*384*10#"}).get_json()
    assert r1["active"] is True
    assert "Nambari ya Uanachama" in r1["screen"]

    # 3. Enter Member Number M-005
    r2 = client.post("/api/ussd", json={"input": "M-005"}).get_json()
    assert "Mama Wanjiku" in r2["screen"]

    # 4. Enter valid PIN 1234 -> Kiswahili balance & payout date
    r3 = client.post("/api/ussd", json={"input": "1234"}).get_json()
    assert "Umechanga: KSh 500" in r3["screen"]
    assert "Utapokea: KSh 2,500" in r3["screen"]

    # 5. Option 1 -> Receipts
    r4 = client.post("/api/ussd", json={"input": "1"}).get_json()
    assert "CHM-" in r4["screen"]

    # 6. Option 2 -> Group Shortfall Status
    r5 = client.post("/api/ussd", json={"input": "2"}).get_json()
    assert "Upungufu: KSh 2,000" in r5["screen"]

    # 7. Option 3 -> Switch language to English
    r6 = client.post("/api/ussd", json={"input": "3"}).get_json()
    assert "Paid: KSh 500" in r6["screen"]

    # 8. Option 0 -> Exit
    r7 = client.post("/api/ussd", json={"input": "0"}).get_json()
    assert r7["active"] is False


def test_ussd_rejects_wrong_pin(web_client):
    client = web_client["client"]
    client.post("/api/ussd", json={"input": "*384*10#"})
    client.post("/api/ussd", json={"input": "M-005"})
    res = client.post("/api/ussd", json={"input": "9999"}).get_json()
    assert res["active"] is False
    assert "INVALID PIN" in res["screen"]


def test_web_rbac_language_sync_and_csv_export(web_client):
    client = web_client["client"]

    # Login as Ordinary Member M-005 -> sees Member Home, blocked from Treasurer page
    resp = client.post("/login", data={"member_number": "M-005", "credential": "1234"}, follow_redirects=True)
    assert resp.status_code == 200
    assert b"Mama Wanjiku" in resp.data
    assert client.get("/finance/contributions").status_code == 403

    # Toggle English language
    client.get("/lang/en", follow_redirects=True)
    home_en = client.get("/member/").data
    assert b"Total You Have Contributed" in home_en

    # Logout and login as Treasurer M-002
    client.get("/logout")
    client.post("/login", data={"member_number": "M-002", "credential": "treas123"}, follow_redirects=True)

    # Test offline sync endpoint idempotency (same UUID posted twice)
    payload = {
        "items": [
            {
                "client_offline_uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
                "cycle_id": web_client["cycle_id"],
                "period_number": 2,
                "member_id": web_client["m5_id"],
                "amount": "500.00",
                "payment_method": "CASH",
            }
        ]
    }
    sync1 = client.post("/api/contributions/sync", json=payload).get_json()
    sync2 = client.post("/api/contributions/sync", json=payload).get_json()
    assert len(sync1["synced"]) == 1
    assert len(sync2["duplicates"]) == 1

    # Test CSV report export
    csv_resp = client.get("/reports/export/csv")
    assert csv_resp.status_code == 200
    assert "text/csv" in csv_resp.content_type
    assert b"Expected Pool (KSh)" in csv_resp.data
