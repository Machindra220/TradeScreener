from flask import Blueprint, render_template
from flask_login import login_required

minervini_guide_bp = Blueprint("minervini_guide", __name__)


@minervini_guide_bp.route("/minervini-vcp-techfund-guide")
@login_required
def minervini_vcp_techfund_guide():
    return render_template("minervini_vcp_techfund_guide.html")
