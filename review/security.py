import secrets
import time
from contextlib import closing
from functools import wraps

from flask import (
    abort,
    current_app,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import generate_password_hash

from .store import database

ROLES = {"admin": "系统管理员", "operator": "校验人员", "reviewer": "复核确认人员"}


def token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(32)
    return session["_csrf"]


def install(app):
    app.jinja_env.globals.update(csrf=token, roles=ROLES)

    @app.before_request
    def authenticate():
        if request.endpoint == "static":
            return
        g.user = None
        with closing(database()) as db:
            user = db.execute(
                "SELECT * FROM users WHERE code=? AND active=1", (session.get("user"),)
            ).fetchone()
            timeout = (
                int(
                    db.execute(
                        "SELECT value FROM settings WHERE name='timeout'"
                    ).fetchone()[0]
                )
                * 60
            )
        if (
            user
            and session.get("epoch") == user["epoch"]
            and time.time() - session.get("last", 0) < timeout
        ):
            g.user = user
            session["last"] = int(time.time())
        elif session.get("user"):
            session.clear()
        if request.endpoint != "login" and not g.user:
            return redirect(url_for("login"))
        if request.method == "POST" and (
            not session.get("_csrf")
            or not secrets.compare_digest(
                session["_csrf"].encode(),
                (
                    request.form.get("_csrf", "")
                    or request.headers.get("X-CSRF-Token", "")
                ).encode(),
            )
        ):
            abort(400, "页面已失效，请刷新后重试")


def allow(*roles):
    def decorate(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            if g.user["role"] not in roles:
                abort(403, "当前角色无权执行这项操作")
            return fn(*args, **kwargs)

        return wrapped

    return decorate


def create_user(db, code, name, role, password):
    if role not in ROLES or len(password) < 10:
        raise ValueError("角色无效或密码少于 10 位")
    db.execute(
        "INSERT INTO users(code,name,role,password,active) VALUES(?,?,?,?,1)",
        (code, name, role, generate_password_hash(password)),
    )


def confirmation(message):
    """把二次确认绑定到账号、操作、版本和待提交的字段。"""
    import hashlib
    import json

    from itsdangerous import BadSignature, URLSafeTimedSerializer

    fields = {
        k: v for k, v in request.form.items() if k not in ("_csrf", "confirmation")
    }
    digest = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
    signer = URLSafeTimedSerializer(current_app.secret_key, salt="confirm-action-v1")
    action = [g.user["code"], session["_csrf"], request.path, digest]
    submitted = request.form.get("confirmation")
    if submitted:
        try:
            if signer.loads(submitted, max_age=600) == action:
                return None
        except BadSignature:
            pass
        abort(409, "确认已失效，请返回原页面核对后重试")
    return render_template(
        "confirm.html", message=message, fields=fields, challenge=signer.dumps(action)
    )
