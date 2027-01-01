"""Friendly error pages (400, 403, 404, 405, 500) for the whole app.

Browser page requests get a styled page that matches the login screens. Requests that expect JSON
(API routes, fetch calls, Accept: application/json) get a small JSON body instead, so scripts on the
pages can still read a clear error. Server errors never show internals; they are logged with the URL.
"""
from flask import current_app, jsonify, render_template, request
from flask_login import current_user
from flask_wtf.csrf import CSRFError
from werkzeug.exceptions import HTTPException

_PAGES = {
    400: ("Bad request", "We couldn't process that request. Go back, reload the page and try again."),
    403: ("Access denied", "You don't have permission to open this page."),
    404: ("Page not found", "The page you're looking for doesn't exist or has moved."),
    405: ("Method not allowed", "That action isn't allowed on this page. Go back and try again."),
    500: ("Something went wrong", "An error occurred on our side. It has been logged. Please try again in a moment."),
}
_CSRF_MESSAGE = "Your session expired or the form was already submitted. Go back, reload the page and try again."


def _wants_json():
    if request.is_json or request.path.startswith("/api/"):
        return True
    best = request.accept_mimetypes.best_match(["application/json", "text/html"])
    if best == "application/json" and request.accept_mimetypes[best] > request.accept_mimetypes["text/html"]:
        return True
    return request.headers.get("X-Requested-With") == "XMLHttpRequest"


def _respond(code, message=None):
    title, default_msg = _PAGES.get(code, ("Error", "Something went wrong."))
    message = message or default_msg
    if _wants_json():
        resp = jsonify({"ok": False, "error": title, "message": message, "status": code})
        resp.status_code = code
        return resp
    try:
        signed_in = bool(current_user.is_authenticated)
    except Exception:
        signed_in = False
    try:
        return render_template("error.html", code=code, title=title, message=message, signed_in=signed_in), code
    except Exception:
        # Last resort: never let the error page itself raise.
        return f"<h1>{code} {title}</h1><p>{message}</p>", code


def register_error_handlers(app):
    @app.errorhandler(CSRFError)
    def _csrf(e):
        return _respond(400, _CSRF_MESSAGE)

    @app.errorhandler(HTTPException)
    def _http(e):
        code = e.code or 500
        if code >= 500:
            return _server_error(e)
        if code not in _PAGES:
            return e                      # leave other statuses (301/302/429/...) to Flask's default handling
        return _respond(code)

    @app.errorhandler(Exception)
    def _unhandled(e):
        current_app.logger.exception("Unhandled error on %s %s", request.method, request.path)
        return _server_error(e)

    def _server_error(e):
        try:
            from app.extensions import db
            db.session.rollback()         # a failed DB call must not poison the next request
        except Exception:
            pass
        current_app.logger.error("Server error %s on %s %s", getattr(e, "code", 500), request.method, request.path)
        return _respond(500)
