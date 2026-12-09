import os

from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user

from app import db
from app.models import User

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/")
def index():
    if current_user.is_authenticated:
        if current_user.role == "MEMBER":
            return redirect(url_for("member_view.home"))
        return redirect(url_for("group.dashboard"))
    return redirect(url_for("auth.login"))


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("auth.index"))

    if request.method == "POST":
        member_no = (request.form.get("member_number") or "").strip().upper()
        secret = (request.form.get("credential") or "").strip()

        user = User.query.filter(
            db.func.upper(User.member_number) == member_no
        ).first()

        if not user or not user.check_credential(secret):
            flash("Invalid Membership Number or PIN/Password. / Nambari au PIN si sahihi.", "danger")
            return render_template("login.html")

        if not user.is_active:
            flash("This account has been deactivated. Contact the Chairperson.", "danger")
            return render_template("login.html")

        login_user(user)
        session["lang"] = user.preferred_lang
        flash(f"Welcome, {user.full_name}!", "success")

        next_page = request.args.get("next")
        if next_page and next_page.startswith("/"):
            return redirect(next_page)
        if user.role == "MEMBER":
            return redirect(url_for("member_view.home"))
        return redirect(url_for("group.dashboard"))

    return render_template("login.html")


@auth_bp.route("/logout")
@login_required
def logout():
    logout_user()
    flash("You have safely signed out. / Umetoka salama.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/lang/<lang_code>")
def set_language(lang_code):
    if lang_code in ("en", "sw"):
        session["lang"] = lang_code
        if current_user.is_authenticated:
            current_user.preferred_lang = lang_code
            db.session.commit()
    referrer = request.referrer
    if referrer:
        return redirect(referrer)
    return redirect(url_for("auth.index"))


@auth_bp.route("/sw.js")
def service_worker():
    """Serve Service Worker from root scope '/' so it can cache offline routes."""
    js_dir = os.path.join(current_app.root_path, "static", "js")
    response = send_from_directory(js_dir, "sw.js", mimetype="application/javascript")
    response.headers["Cache-Control"] = "no-cache"
    return response
