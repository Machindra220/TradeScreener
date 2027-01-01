"""Screener Hub: one page that lists every available screener (see services/screener_registry.py)."""
from flask import Blueprint, render_template
from flask_login import login_required

from app.services import screener_registry

screeners_hub_bp = Blueprint("screeners_hub", __name__)


@screeners_hub_bp.route("/screeners")
@login_required
def screeners_hub():
    items = screener_registry.get_hub_items()
    return render_template(
        "screeners_hub.html",
        items=items,
        categories=screener_registry.get_categories(items),
    )
