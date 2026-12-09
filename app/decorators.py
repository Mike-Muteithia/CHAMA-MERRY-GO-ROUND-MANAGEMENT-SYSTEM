from functools import wraps

from flask import abort, jsonify, redirect, request, url_for
from flask_login import current_user


def role_required(*allowed_roles):
    """Restrict access to users whose role is in allowed_roles."""

    def decorator(view_func):
        @wraps(view_func)
        def wrapped(*args, **kwargs):
            if not current_user.is_authenticated:
                if request.path.startswith("/api/"):
                    return jsonify({"error": "Authentication required"}), 401
                return redirect(url_for("auth.login", next=request.url))

            if not current_user.is_active:
                if request.path.startswith("/api/"):
                    return jsonify({"error": "Account is deactivated"}), 403
                abort(403)

            if current_user.role not in allowed_roles:
                if request.path.startswith("/api/"):
                    return (
                        jsonify(
                            {
                                "error": "Access denied for your role",
                                "required_roles": list(allowed_roles),
                                "your_role": current_user.role,
                            }
                        ),
                        403,
                    )
                abort(403)

            return view_func(*args, **kwargs)

        return wrapped

    return decorator


def official_required(view_func):
    """Shortcut for any Chama official or System Admin."""
    return role_required("ADMIN", "CHAIRPERSON", "TREASURER", "SECRETARY")(view_func)
