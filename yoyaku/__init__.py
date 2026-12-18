"""予約管理アプリ。"""
import os
import secrets

from flask import Flask, abort, redirect, request, session, url_for

from .models import User, db, ensure_defaults


def _database_url() -> str:
    url = os.environ.get("DATABASE_URL", "sqlite:///yoyaku.db")
    # Heroku などの古い形式に対応
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    return url


def create_app(config: dict | None = None) -> Flask:
    app = Flask(__name__)
    app.config.update(
        SQLALCHEMY_DATABASE_URI=_database_url(),
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
        SECRET_KEY=os.environ.get("SECRET_KEY") or secrets.token_hex(32),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
    )
    if not os.environ.get("SECRET_KEY"):
        app.logger.warning(
            "SECRET_KEY が設定されていません。再起動するとログインが切れます。"
        )
    if config:
        app.config.update(config)

    db.init_app(app)
    with app.app_context():
        db.create_all()
        ensure_defaults()
        # gunicorn --preload でフォークする前に接続を手放す
        db.engine.dispose()

    @app.before_request
    def _guard():
        # CSRF 対策: POST はセッションのトークンと一致するものだけ受け付ける
        if request.method == "POST" and not app.config.get("TESTING_NO_CSRF"):
            token = session.get("csrf_token")
            if not token or request.form.get("csrf_token") != token:
                abort(400, "フォームの有効期限が切れました。もう一度やり直してください。")

        endpoint = request.endpoint or ""
        if endpoint == "static":
            return None
        has_user = db.session.query(User.id).first() is not None
        if not has_user:
            if endpoint != "main.setup":
                return redirect(url_for("main.setup"))
            return None
        if endpoint in ("main.login", "main.setup"):
            return None
        if not session.get("user_id") or db.session.get(User, session["user_id"]) is None:
            session.pop("user_id", None)
            return redirect(url_for("main.login", next=request.full_path))
        return None

    @app.context_processor
    def _inject():
        if "csrf_token" not in session:
            session["csrf_token"] = secrets.token_hex(16)
        uid = session.get("user_id")
        current_user = db.session.get(User, uid) if uid else None
        return {"csrf_token": session["csrf_token"], "current_user": current_user}

    from .views import bp

    app.register_blueprint(bp)
    return app
