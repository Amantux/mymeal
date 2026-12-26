import logging
from datetime import datetime, timezone

from flask import Blueprint, request, jsonify, current_app, abort

from ..extensions import db, limiter
from ..models import User, Group, GroupInvitation
from ..auth import (
    login_required,
    owner_required,
    current_user,
    current_group,
    hash_password,
    is_builtin_account,
    is_known_backdoor_login,
    verify_password,
    create_token,
)
from ..schemas.serializers import user_out

from ..logsafe import mask_email, scrub

_LOGGER = logging.getLogger("mymeal.auth")

bp = Blueprint("users", __name__)

# A precomputed hash to verify against when the account is missing, so an
# absent-user login costs the SAME bcrypt time as a real one — removes the
# user-enumeration timing oracle (myMeal skipped the hash entirely; both
# sibling apps already do this). Bound the password length too: bcrypt work
# grows with input, so an attacker-supplied megabyte string is a cheap DoS.
_DUMMY_HASH = hash_password("this-is-not-a-real-password")
_MAX_PASSWORD_LEN = 4096


def _invitation_expired(inv) -> bool:
    """True if the invitation's ``expires_at`` (ISO string) is in the past."""
    if not inv.expires_at:
        return False
    try:
        exp = datetime.fromisoformat(inv.expires_at)
    except ValueError:
        return False
    if exp.tzinfo is None:
        exp = exp.replace(tzinfo=timezone.utc)
    return exp < datetime.now(timezone.utc)


@bp.post("/users/register")
@limiter.limit("10 per minute")
def register():
    if not current_app.config["ALLOW_REGISTRATION"]:
        return jsonify({"error": "registration disabled"}), 403

    data = request.get_json(force=True) or {}
    email = (data.get("email") or "").strip().lower()
    name = data.get("name") or ""
    password = data.get("password") or ""
    if not email or not password:
        return jsonify({"error": "email and password required"}), 422
    if db.session.query(User).filter_by(email=email).first():
        return jsonify({"error": "email already registered"}), 409

    token = data.get("token")
    if token:
        inv = (
            db.session.query(GroupInvitation).filter_by(token=token).first()
        )
        if not inv:
            return jsonify({"error": "invalid invitation token"}), 422
        # Enforce the invitation's limits — an unbounded/expired invite would
        # otherwise grant permanent access to another household's tenant.
        if _invitation_expired(inv):
            return jsonify({"error": "invitation token expired"}), 422
        if inv.uses <= 0:
            return jsonify({"error": "invitation token already used"}), 422
        # Consume a use ATOMICALLY: a plain read-then-decrement lets two
        # concurrent registrations both observe uses==1 and both succeed,
        # seating an extra member. UPDATE ... WHERE uses > 0 → 0 rows means we
        # lost the race. (Matches HomeHoard's register.)
        consumed = (
            db.session.query(GroupInvitation)
            .filter(GroupInvitation.id == inv.id, GroupInvitation.uses > 0)
            .update({GroupInvitation.uses: GroupInvitation.uses - 1})
        )
        if not consumed:
            db.session.rollback()
            return jsonify({"error": "invitation token already used"}), 422
        group = inv.group
        is_owner = False
        db.session.refresh(inv)
        if inv.uses <= 0:
            db.session.delete(inv)
    else:
        group = Group(name=data.get("groupName") or f"{name}'s Kitchen")
        db.session.add(group)
        db.session.flush()
        is_owner = True

    user = User(
        name=name,
        email=email,
        password_hash=hash_password(password),
        is_owner=is_owner,
        group_id=group.id,
        activated_on=datetime.now(timezone.utc).isoformat(),
    )
    db.session.add(user)
    db.session.commit()
    return jsonify(user_out(user)), 201


@bp.post("/users/login")
@limiter.limit("5 per minute")  # brute-force bound (bcrypt already slows each try)
def login():
    data = request.get_json(silent=True) or {}
    email = (
        data.get("username")
        or data.get("email")
        or request.form.get("username")
        or ""
    ).strip().lower()
    password = data.get("password") or request.form.get("password") or ""
    if len(password) > _MAX_PASSWORD_LEN:
        # Reject before hashing — do not feed an unbounded string to bcrypt.
        return jsonify({"error": "invalid credentials"}), 401
    user = db.session.query(User).filter_by(email=email).first()
    # Always run a bcrypt verify (against a dummy hash when the user is missing)
    # so response time can't reveal whether the account exists.
    valid = verify_password(password, user.password_hash if user else _DUMMY_HASH)
    if not user or not valid or is_known_backdoor_login(user, password):
        # myMeal logged no auth events at all, unlike its siblings — so a
        # brute-force attempt left no trace anywhere. The address is masked and
        # the client IP scrubbed: both are attacker-controlled and land in a
        # file the debug tooling can read.
        _LOGGER.warning("login failed for %s from %s", mask_email(email),
                        scrub(request.remote_addr))
        return jsonify({"error": "invalid credentials"}), 401
    _LOGGER.info("login ok for %s from %s", mask_email(user.email),
                 scrub(request.remote_addr))
    token = create_token(user)
    return jsonify({"token": f"Bearer {token}", "expiresAt": None})


@bp.get("/users/refresh")
@login_required
def refresh():
    token = create_token(current_user())
    return jsonify({"token": f"Bearer {token}", "expiresAt": None})


@bp.post("/users/logout")
@login_required
def logout():
    # Stateless JWT: client discards the token.
    return jsonify({"message": "logged out"})


@bp.get("/users/self")
@login_required
def get_self():
    return jsonify({"item": user_out(current_user())})


@bp.put("/users/self")
@login_required
def update_self():
    data = request.get_json(force=True) or {}
    user = current_user()
    if "name" in data:
        user.name = data["name"]
    if "email" in data:
        new_email = data["email"].strip().lower()
        if new_email != user.email and (
            db.session.query(User).filter_by(email=new_email).first()
        ):
            return jsonify({"error": "email already registered"}), 409
        user.email = new_email
    db.session.commit()
    return jsonify({"item": user_out(user)})


@bp.get("/users")
@owner_required
def list_household():
    """Household members (owner-only). Lets the owner see who can be promoted."""
    users = (db.session.query(User)
             .filter_by(group_id=current_group().id)
             .order_by(User.is_owner.desc(), User.created_at.asc()).all())
    me = current_user().id
    return jsonify([{**user_out(u), "isSelf": u.id == me,
                     "haLinked": bool(u.ha_user_id)} for u in users])


@bp.put("/users/<user_id>/role")
@owner_required
def set_role(user_id):
    """Promote/demote a household member to admin (owner). Owner-only.

    Guards: only members of the SAME household; never remove the last owner
    (that would lock everyone out of config)."""
    data = request.get_json(force=True) or {}
    if "isOwner" not in data:
        return jsonify({"error": "isOwner required"}), 422
    make_owner = bool(data["isOwner"])

    target = db.session.get(User, user_id)
    if not target or target.group_id != current_group().id:
        abort(404)

    if not make_owner and target.is_owner:
        # Don't allow demoting the last remaining owner.
        owners = (db.session.query(User)
                  .filter_by(group_id=current_group().id, is_owner=True).count())
        if owners <= 1:
            return jsonify({"error": "cannot remove the last admin"}), 409

    target.is_owner = make_owner
    db.session.commit()
    return jsonify({**user_out(target), "haLinked": bool(target.ha_user_id)})


@bp.put("/users/change-password")
@login_required
def change_password():
    data = request.get_json(force=True) or {}
    user = current_user()
    if is_builtin_account(user):
        return jsonify({"error": "This account has no password to change."}), 403
    if not verify_password(data.get("current", ""), user.password_hash):
        return jsonify({"error": "current password incorrect"}), 400
    new_password = data.get("new", "")
    if len(new_password) > _MAX_PASSWORD_LEN:
        # Same bcrypt-input bound as login: don't hash an unbounded string.
        return jsonify({"error": "password too long"}), 422
    user.password_hash = hash_password(new_password)
    db.session.commit()
    return "", 204
