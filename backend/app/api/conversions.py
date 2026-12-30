"""Learned unit→weight conversions: see them, accept them, forget them.

Every number this app looked up on the internet is listed here with its source,
so a household can check the app's working. That is the point of the screen: a
conversion nobody can inspect is a conversion nobody should trust.
"""
from flask import Blueprint, request, jsonify, abort
from sqlalchemy import case

from ..auth import login_required, current_group
from ..extensions import db
from ..models.unit_conversion import UnitConversion
from ..services.conversions import reject, remember_miss

bp = Blueprint("conversions", __name__)


def _out(row):
    return {
        "id": row.id,
        "unit": row.unit,
        "foodTerm": row.food_term,
        "gramsPerUnit": row.grams_per_unit,
        "source": row.source,
        "sourceUrl": row.source_url,
        "confidence": row.confidence,
        "status": row.status,
    }


def _get(conversion_id):
    row = db.session.get(UnitConversion, conversion_id)
    # Scope check, not just a primary-key lookup: a bare get() by id is how one
    # household ends up editing another's data.
    if not row or row.group_id != current_group().id:
        abort(404)
    return row


@bp.get("/conversions")
@login_required
def list_conversions():
    rows = (
        db.session.query(UnitConversion)
        .filter_by(group_id=current_group().id)
        # Pending first: the ones needing a decision are the reason to open this.
        .order_by(case({"pending": 0, "confirmed": 1}, value=UnitConversion.status, else_=2),
                  UnitConversion.food_term.asc(),
                  UnitConversion.unit.asc())
        .all()
    )
    return jsonify([_out(r) for r in rows])


@bp.put("/conversions/<conversion_id>")
@login_required
def update_conversion(conversion_id):
    """Accept or reject a pending conversion, or correct its weight. An accepted one is
    the household's weight for that food in every recipe.

    A human-set weight becomes ``source="user"`` — it must not keep claiming the
    web said something it did not.
    """
    row = _get(conversion_id)
    data = request.get_json(force=True) or {}

    if "gramsPerUnit" in data:
        try:
            grams = float(data["gramsPerUnit"])
        except (TypeError, ValueError):
            return jsonify({"error": "the weight must be a number"}), 422
        if not 0 < grams <= 5000:
            return jsonify({"error": "that weight is outside the plausible range "
                                     "(0–5000 g per unit)"}), 422
        if grams != row.grams_per_unit:
            row.grams_per_unit = grams
            row.source = "user"
            row.source_url = ""
            row.confidence = 1.0
            # Correcting a number IS accepting it. Leaving it pending meant the
            # user typed the right answer and the app carried on ignoring it.
            row.status = "confirmed"

    if data.get("status") == "rejected":
        reject(row)
    elif data.get("status") in ("confirmed", "pending"):
        row.status = data["status"]

    db.session.commit()
    return jsonify(_out(row))


@bp.delete("/conversions/<conversion_id>")
@login_required
def delete_conversion(conversion_id):
    """Forget a conversion. The next import that needs it looks it up again; a recipe
    that is only opened does not, or a wrong find would come straight back."""
    row = _get(conversion_id)
    remember_miss(row.group_id, row.unit, row.food_term)
    db.session.delete(row)
    db.session.commit()
    return "", 204
