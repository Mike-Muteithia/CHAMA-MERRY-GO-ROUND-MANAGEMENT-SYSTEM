from flask import Flask, jsonify, render_template
from flask_login import LoginManager
from flask_sqlalchemy import SQLAlchemy
from flask_wtf.csrf import CSRFProtect
from sqlalchemy import event
from sqlalchemy.engine import Engine

from config import Config

db = SQLAlchemy()
login_manager = LoginManager()
csrf = CSRFProtect()


@event.listens_for(Engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record):
    """Force SQLite to enforce FOREIGN KEY constraints on every connection."""
    if dbapi_connection.__class__.__module__.startswith("sqlite3"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def create_app(config_class=Config):
    app = Flask(__name__)
    app.config.from_object(config_class)

    db.init_app(app)
    login_manager.init_app(app)
    csrf.init_app(app)

    login_manager.login_view = "auth.login"
    login_manager.login_message_category = "warning"

    from app.i18n import get_current_lang, translate
    from app.models import User

    @login_manager.user_loader
    def load_user(user_id):
        return db.session.get(User, int(user_id))

    @app.context_processor
    def inject_i18n():
        return {"t": translate, "current_lang": get_current_lang()}

    @app.errorhandler(403)
    def forbidden_error(_error):
        return render_template("errors/403.html"), 403

    # Register Phase 4 Blueprints
    from app.routes.auth import auth_bp
    from app.routes.finance import finance_bp
    from app.routes.group import group_bp
    from app.routes.member_view import member_bp
    from app.routes.reports import reports_bp
    from app.routes.ussd import ussd_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(member_bp)
    app.register_blueprint(group_bp)
    app.register_blueprint(finance_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(ussd_bp)

    @app.route("/health")
    def health_check():
        from app.models import Chama, Contribution, Cycle, PayoutSchedule

        return jsonify(
            {
                "status": "ok",
                "chamas": Chama.query.count(),
                "users": User.query.count(),
                "cycles": Cycle.query.count(),
                "schedules": PayoutSchedule.query.count(),
                "contributions": Contribution.query.count(),
            }
        )

    return app
