from datetime import date, datetime, timezone
from decimal import Decimal

from flask_login import UserMixin
from sqlalchemy import CheckConstraint, UniqueConstraint
from werkzeug.security import check_password_hash, generate_password_hash

from app import db


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Chama(db.Model):
    __tablename__ = "chamas"
    __table_args__ = (
        CheckConstraint(
            "frequency IN ('DAILY', 'WEEKLY', 'MONTHLY')",
            name="ck_chama_frequency",
        ),
        CheckConstraint("contribution_amount > 0", name="ck_chama_contrib_pos"),
    )

    chama_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    name = db.Column(db.String(120), nullable=False)
    village_area = db.Column(db.String(100), nullable=False)
    contribution_amount = db.Column(db.Numeric(12, 2), nullable=False)
    frequency = db.Column(db.String(10), nullable=False, default="WEEKLY")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    users = db.relationship("User", back_populates="chama", lazy="dynamic")
    cycles = db.relationship("Cycle", back_populates="chama", lazy="dynamic")
    meetings = db.relationship("Meeting", back_populates="chama", lazy="dynamic")

    def __repr__(self):
        return f"<Chama {self.chama_id}: {self.name}>"


class User(UserMixin, db.Model):
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("chama_id", "member_number", name="uq_chama_member_number"),
        CheckConstraint(
            "role IN ('ADMIN', 'CHAIRPERSON', 'TREASURER', 'SECRETARY', 'MEMBER')",
            name="ck_user_role",
        ),
        CheckConstraint("preferred_lang IN ('en', 'sw')", name="ck_user_lang"),
    )

    user_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    chama_id = db.Column(
        db.Integer, db.ForeignKey("chamas.chama_id"), nullable=False
    )
    member_number = db.Column(db.String(20), nullable=False)
    full_name = db.Column(db.String(120), nullable=False)
    phone_number = db.Column(db.String(20), nullable=False)
    village = db.Column(db.String(80), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="MEMBER")
    pin_password_hash = db.Column(db.String(255), nullable=False)
    preferred_lang = db.Column(db.String(5), nullable=False, default="sw")
    joined_date = db.Column(db.Date, nullable=False, default=date.today)
    is_active = db.Column(db.Boolean, nullable=False, default=True)

    chama = db.relationship("Chama", back_populates="users")
    notifications = db.relationship(
        "Notification", back_populates="member", lazy="dynamic"
    )

    def get_id(self):
        """Required by Flask-Login because the primary key is user_id."""
        return str(self.user_id)

    def set_credential(self, raw_secret: str):
        """Hash either a staff password or a 4-digit member PIN (Python 3.8 safe)."""
        self.pin_password_hash = generate_password_hash(
            raw_secret, method="pbkdf2:sha256"
        )

    def check_credential(self, raw_secret: str) -> bool:
        return check_password_hash(self.pin_password_hash, raw_secret)

    def __repr__(self):
        return f"<User {self.member_number}: {self.full_name} ({self.role})>"


class Cycle(db.Model):
    __tablename__ = "cycles"
    __table_args__ = (
        CheckConstraint(
            "status IN ('ACTIVE', 'COMPLETED')", name="ck_cycle_status"
        ),
        CheckConstraint("expected_pool_amt > 0", name="ck_cycle_expected_pos"),
    )

    cycle_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    chama_id = db.Column(
        db.Integer, db.ForeignKey("chamas.chama_id"), nullable=False
    )
    cycle_name = db.Column(db.String(80), nullable=False)
    start_date = db.Column(db.Date, nullable=False)
    expected_pool_amt = db.Column(db.Numeric(12, 2), nullable=False)
    status = db.Column(db.String(15), nullable=False, default="ACTIVE")

    chama = db.relationship("Chama", back_populates="cycles")
    schedules = db.relationship(
        "PayoutSchedule",
        back_populates="cycle",
        order_by="PayoutSchedule.position_number",
    )
    contributions = db.relationship(
        "Contribution", back_populates="cycle", lazy="dynamic"
    )

    def __repr__(self):
        return f"<Cycle {self.cycle_id}: {self.cycle_name} ({self.status})>"


class PayoutSchedule(db.Model):
    __tablename__ = "payout_schedules"
    __table_args__ = (
        UniqueConstraint("cycle_id", "member_id", name="uq_cycle_member_payout"),
        CheckConstraint("position_number >= 1", name="ck_payout_position_pos"),
        CheckConstraint(
            "status IN ('UPCOMING', 'PARTIALLY_FUNDED', 'READY', 'COMPLETED')",
            name="ck_payout_status",
        ),
    )

    schedule_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    cycle_id = db.Column(
        db.Integer, db.ForeignKey("cycles.cycle_id"), nullable=False
    )
    member_id = db.Column(
        db.Integer, db.ForeignKey("users.user_id"), nullable=False
    )
    position_number = db.Column(db.Integer, nullable=False)
    scheduled_date = db.Column(db.Date, nullable=False)
    expected_amount = db.Column(db.Numeric(12, 2), nullable=False)
    actual_paid_amount = db.Column(
        db.Numeric(12, 2), nullable=False, default=Decimal("0.00")
    )
    status = db.Column(db.String(20), nullable=False, default="UPCOMING")
    paid_at = db.Column(db.DateTime, nullable=True)
    recorded_by_id = db.Column(
        db.Integer, db.ForeignKey("users.user_id"), nullable=True
    )

    cycle = db.relationship("Cycle", back_populates="schedules")
    member = db.relationship("User", foreign_keys=[member_id])
    recorded_by = db.relationship("User", foreign_keys=[recorded_by_id])

    def __repr__(self):
        return (
            f"<PayoutSchedule Wk {self.position_number}: "
            f"member_id={self.member_id} ({self.status})>"
        )


class ScheduleChangeRequest(db.Model):
    __tablename__ = "schedule_change_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED')",
            name="ck_swap_status",
        ),
        CheckConstraint(
            "schedule_a_id <> schedule_b_id", name="ck_swap_distinct_slots"
        ),
    )

    request_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    cycle_id = db.Column(
        db.Integer, db.ForeignKey("cycles.cycle_id"), nullable=False
    )
    schedule_a_id = db.Column(
        db.Integer, db.ForeignKey("payout_schedules.schedule_id"), nullable=False
    )
    schedule_b_id = db.Column(
        db.Integer, db.ForeignKey("payout_schedules.schedule_id"), nullable=False
    )
    reason = db.Column(db.Text, nullable=False)
    requested_by_id = db.Column(
        db.Integer, db.ForeignKey("users.user_id"), nullable=False
    )
    approved_by_id = db.Column(
        db.Integer, db.ForeignKey("users.user_id"), nullable=True
    )
    status = db.Column(db.String(15), nullable=False, default="PENDING")
    decided_at = db.Column(db.DateTime, nullable=True)

    schedule_a = db.relationship("PayoutSchedule", foreign_keys=[schedule_a_id])
    schedule_b = db.relationship("PayoutSchedule", foreign_keys=[schedule_b_id])
    requested_by = db.relationship("User", foreign_keys=[requested_by_id])
    approved_by = db.relationship("User", foreign_keys=[approved_by_id])


class Contribution(db.Model):
    __tablename__ = "contributions"
    __table_args__ = (
        CheckConstraint("period_number >= 1", name="ck_contrib_period_pos"),
        CheckConstraint("amount <> 0", name="ck_contrib_nonzero"),
        CheckConstraint(
            "payment_method IN ('CASH', 'MPESA')", name="ck_contrib_method"
        ),
        CheckConstraint(
            "entry_type IN ('PAYMENT', 'REVERSAL')", name="ck_contrib_entry_type"
        ),
    )

    contribution_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    chama_id = db.Column(
        db.Integer, db.ForeignKey("chamas.chama_id"), nullable=False
    )
    cycle_id = db.Column(
        db.Integer, db.ForeignKey("cycles.cycle_id"), nullable=False
    )
    period_number = db.Column(db.Integer, nullable=False)
    member_id = db.Column(
        db.Integer, db.ForeignKey("users.user_id"), nullable=False
    )
    amount = db.Column(db.Numeric(12, 2), nullable=False)
    payment_method = db.Column(db.String(10), nullable=False, default="CASH")
    reference_code = db.Column(db.String(40), nullable=False, unique=True)
    entry_type = db.Column(db.String(12), nullable=False, default="PAYMENT")
    reverses_id = db.Column(
        db.Integer, db.ForeignKey("contributions.contribution_id"), nullable=True
    )
    client_offline_uuid = db.Column(db.String(36), nullable=True, unique=True)
    recorded_by_id = db.Column(
        db.Integer, db.ForeignKey("users.user_id"), nullable=False
    )
    recorded_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    cycle = db.relationship("Cycle", back_populates="contributions")
    member = db.relationship("User", foreign_keys=[member_id])
    recorded_by = db.relationship("User", foreign_keys=[recorded_by_id])
    reversed_entry = db.relationship(
        "Contribution",
        remote_side=[contribution_id],
        backref="reversals",
    )

    def __repr__(self):
        return (
            f"<Contribution {self.reference_code}: "
            f"KSh {self.amount} ({self.payment_method}/{self.entry_type})>"
        )


class Notification(db.Model):
    __tablename__ = "notifications"
    __table_args__ = (
        CheckConstraint(
            "channel IN ('SMS_SIM', 'IN_APP')", name="ck_notif_channel"
        ),
        CheckConstraint(
            "category IN ('RECEIPT', 'REMINDER', 'PAYOUT_ALERT', 'MISSED', 'MEETING')",
            name="ck_notif_category",
        ),
    )

    notification_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    member_id = db.Column(
        db.Integer, db.ForeignKey("users.user_id"), nullable=False
    )
    channel = db.Column(db.String(15), nullable=False, default="SMS_SIM")
    category = db.Column(db.String(20), nullable=False)
    message_en = db.Column(db.Text, nullable=False)
    message_sw = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(15), nullable=False, default="SENT")
    created_at = db.Column(db.DateTime, nullable=False, default=utc_now)

    member = db.relationship("User", back_populates="notifications")


class Meeting(db.Model):
    __tablename__ = "meetings"

    meeting_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    chama_id = db.Column(
        db.Integer, db.ForeignKey("chamas.chama_id"), nullable=False
    )
    meeting_date = db.Column(db.DateTime, nullable=False)
    venue = db.Column(db.String(120), nullable=False)
    agenda = db.Column(db.Text, nullable=False)
    created_by_id = db.Column(
        db.Integer, db.ForeignKey("users.user_id"), nullable=False
    )

    chama = db.relationship("Chama", back_populates="meetings")
    created_by = db.relationship("User", foreign_keys=[created_by_id])


class AuditLog(db.Model):
    __tablename__ = "audit_logs"

    audit_id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    actor_id = db.Column(
        db.Integer, db.ForeignKey("users.user_id"), nullable=False
    )
    action = db.Column(db.String(60), nullable=False)
    entity_type = db.Column(db.String(40), nullable=False)
    entity_id = db.Column(db.Integer, nullable=False)
    old_value_json = db.Column(db.Text, nullable=True)
    new_value_json = db.Column(db.Text, nullable=True)
    reason = db.Column(db.Text, nullable=True)
    timestamp = db.Column(db.DateTime, nullable=False, default=utc_now)

    actor = db.relationship("User", foreign_keys=[actor_id])

    def __repr__(self):
        return f"<AuditLog {self.audit_id}: {self.action} on {self.entity_type}#{self.entity_id}>"
