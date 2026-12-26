"""Authentication layer.

Supports two modes:

* **Enabled** (default): JWT bearer tokens issued at login. Requests must send
  ``Authorization: Bearer <token>``.
* **Disabled** (``MYMEAL_DISABLE_AUTH=true``): every request is transparently
  bound to a default user/group. This is intended for running behind Home
  Assistant ingress, which already authenticates the user.
"""
import contextlib
import fcntl
import functools
import os
import secrets
from datetime import datetime, timezone

import jwt
from flask import current_app, g, request, jsonify
from passlib.hash import bcrypt
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from .extensions import db
from .models import User, Group, ApiToken, hash_token
from .models.api_token import TOKEN_PREFIX

DEFAULT_EMAIL = "local@mymeal"
DEFAULT_GROUP = "Home"

# Stable app-wide key for the Postgres advisory lock guarding household creation.
_HOUSEHOLD_ADVISORY_KEY = 0x6D796D6C  # 'myml'


@contextlib.contextmanager
def _household_bootstrap_lock():
    """Serialize the create-the-first-household step across workers/processes.

    Without it, two *different* users hitting a fresh install concurrently would
    each read "no group" and each mint a household (the existing IntegrityError
    guard only catches the SAME user racing itself). Postgres: a
    transaction-scoped advisory lock. SQLite (single-host): an fcntl file lock.
    """
    bind = db.session.get_bind()
    if bind.dialect.name == "postgresql":
        db.session.execute(text("SELECT pg_advisory_xact_lock(:k)"),
                           {"k": _HOUSEHOLD_ADVISORY_KEY})
        yield  # released when this transaction ends (the commit below)
        return
    data_dir = current_app.config["SETTINGS"].data_dir
    fh = open(os.path.join(data_dir, ".household.lock"), "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def _get_or_create_household() -> Group:
    """The shared household: the earliest-created group. If the install is still
    empty, create it under a lock and COMMIT inside the lock so a concurrent
    bootstrapper sees it before the lock releases (correct on Postgres and, given
    WAL cross-connection isolation, on SQLite too)."""
    group = db.session.query(Group).order_by(Group.created_at.asc()).first()
    if group is not None:
        return group
    with _household_bootstrap_lock():
        group = db.session.query(Group).order_by(Group.created_at.asc()).first()
        if group is None:
            group = Group(name=DEFAULT_GROUP)
            db.session.add(group)
            db.session.commit()
    return group


def hash_password(password: str) -> str:
    return bcrypt.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.verify(password, hashed)
    except (ValueError, TypeError):
        return False


def create_token(user: User) -> str:
    exp = datetime.now(timezone.utc) + current_app.config["JWT_EXPIRES"]
    payload = {"sub": user.id, "exp": exp}
    return jwt.encode(payload, current_app.config["SECRET_KEY"], algorithm="HS256")


def decode_token(token: str):
    try:
        payload = jwt.decode(
            token, current_app.config["SECRET_KEY"], algorithms=["HS256"]
        )
        return payload.get("sub")
    except jwt.PyJWTError:
        return None


# Versions before this fix minted synthetic users with this literal password,
# which /users/login's ungated email+password check made a public, guessable
# owner-login backdoor — on every install, including hardened ones, because the
# integration-token mint runs _default_user() at startup regardless. Randomizing
# only the CREATE branches would leave every already-provisioned install exposed
# forever (the row exists, so those branches never run again); detect and rotate
# the known literal on every read, so an upgrade closes the door with no
# migration. Same fix as Edibl (c410dce) and HomeHoard — myMeal was the missed
# third sibling.
_KNOWN_BACKDOOR_PASSWORD = "unused"


def is_builtin_account(user: User) -> bool:
    """The shared local account or a Home Assistant one: neither signs in with a
    password of its own."""
    return bool(user.email == DEFAULT_EMAIL or user.ha_user_id)


def is_known_backdoor_login(user: User, password: str) -> bool:
    """A sign-in to a built-in account with the literal password old versions gave
    it. Login refuses it whether or not the stored password was replaced yet."""
    return password == _KNOWN_BACKDOOR_PASSWORD and is_builtin_account(user)


def rotate_known_backdoor_passwords() -> None:
    """Replace the old literal password on every built-in account. Runs at startup:
    the per-read rotation below needs something to load the account first."""
    for user in db.session.query(User).filter(
            db.or_(User.email == DEFAULT_EMAIL, User.ha_user_id.isnot(None))).all():
        _rotate_known_backdoor_password(user)


def _rotate_known_backdoor_password(user: User) -> None:
    if verify_password(_KNOWN_BACKDOOR_PASSWORD, user.password_hash):
        user.password_hash = hash_password(secrets.token_urlsafe(32))
        db.session.commit()


def _default_user() -> User:
    """Return (creating if needed) the single local user for no-auth mode.

    The local user JOINS the shared household — the earliest-created group, the
    same one ingress users are provisioned into — rather than minting its own.
    Otherwise a machine client bound to this user (the HA integration token)
    would read a different, empty household than the real HA users populate.
    Only when the install is still empty do we create the household group.
    """
    user = db.session.query(User).filter_by(email=DEFAULT_EMAIL).first()
    if user:
        _rotate_known_backdoor_password(user)
        return user
    try:
        group = _get_or_create_household()
        user = User(
            name="Local User",
            email=DEFAULT_EMAIL,
            # Random, discarded: this account is never meant to be reachable via
            # /users/login — it exists as the DISABLE_AUTH fallback identity and
            # the anchor the integration token binds to.
            password_hash=hash_password(secrets.token_urlsafe(32)),
            is_owner=True,
            group_id=group.id,
        )
        db.session.add(user)
        db.session.commit()
        return user
    except IntegrityError:
        # A parallel first-load request created it; the UNIQUE(email) collision
        # means someone won the race — roll back and re-read the winner's row.
        db.session.rollback()
        return db.session.query(User).filter_by(email=DEFAULT_EMAIL).first()


# Ingress requests reach the add-on FROM the Home Assistant Supervisor, whose
# address on the hassio network is 172.30.32.2. We trust the X-Remote-User-*
# identity headers ONLY from that exact peer:
#   * NOT the whole 172.30.32.0/23 — the bridge gateway (.1) is in that range,
#     and traffic to a host-PUBLISHED add-on port is SNAT'd to the gateway, so
#     a /23 check would trust forged headers from a directly-exposed port. The
#     specific-host check excludes the gateway (and every sibling add-on).
#   * We read the UNPROXIED peer, so ProxyFix rewriting remote_addr from a
#     client-supplied X-Forwarded-For (when TRUSTED_PROXY_COUNT is set) can't be
#     used to spoof the Supervisor address.
# Fail-closed: an unrecognised peer just falls back to the shared local user.
_INGRESS_SOURCE = "172.30.32.2"


def _raw_peer():
    """The true TCP peer, read BEFORE ProxyFix may have rewritten remote_addr
    from a client-supplied X-Forwarded-For.

    ProxyFix stashes the pre-rewrite originals in ``werkzeug.proxy_fix.orig``
    (verified against the installed werkzeug 3.1.x: it writes that dict's
    ``REMOTE_ADDR`` before applying XFF). When ProxyFix isn't installed
    (TRUSTED_PROXY_COUNT=0) the key is absent and ``remote_addr`` is already the
    real peer — so this is correct with or without a trusted proxy.
    """
    orig = request.environ.get("werkzeug.proxy_fix.orig")
    if orig and orig.get("REMOTE_ADDR"):
        return orig["REMOTE_ADDR"]
    return request.remote_addr


def _request_from_ingress() -> bool:
    # Compare the UNPROXIED peer to the Supervisor address, so a client-supplied
    # X-Forwarded-For can never spoof it — even with ProxyFix active. This lets
    # the add-on run ingress AND a trusted proxy simultaneously (for correct
    # client IP / X-Forwarded-Proto) without the old footgun where setting
    # TRUSTED_PROXY_COUNT silently disabled per-user ingress identity.
    return _raw_peer() == _INGRESS_SOURCE


def _ingress_user():
    """Resolve (provisioning if needed) the myMeal user for the Home Assistant
    user behind an ingress request.

    Trust boundary: only consult X-Remote-User-* when the request actually came
    from the Supervisor ingress proxy — otherwise a forged header could
    impersonate. Returns None when there is no trusted ingress identity, so the
    caller falls back to the shared local user.

    All HA users share one household (group); the FIRST one seen becomes owner.
    """
    if not _request_from_ingress():
        return None
    ha_id = (request.headers.get("X-Remote-User-Id") or "").strip()
    if not ha_id:
        return None

    user = db.session.query(User).filter_by(ha_user_id=ha_id).first()
    # Only a REAL name header refreshes the stored name — never let the fallback
    # literal overwrite a good name on a request that happens to omit the header
    # (that would flap the name and write on every toggle).
    real_name = (request.headers.get("X-Remote-User-Display-Name")
                 or request.headers.get("X-Remote-User-Name") or "").strip()
    if user:
        _rotate_known_backdoor_password(user)
        if real_name and user.name != real_name:
            user.name = real_name
            db.session.commit()
        return user
    display = real_name or "Home Assistant user"

    # Provision into the shared household. First user in the group = owner.
    group = _get_or_create_household()
    # Count owners among REAL HA users only — a legacy synthetic local user
    # (ha_user_id NULL, is_owner=True from single-user mode) must not lock the
    # first real HA user out of owner on a migrated install.
    has_owner = db.session.query(User).filter(
        User.group_id == group.id,
        User.is_owner.is_(True),
        User.ha_user_id.isnot(None),
    ).count() > 0
    user = User(
        name=display or "Home Assistant user",
        email=f"ha:{ha_id}",              # synthetic, unique; not a login email
        # Random, discarded — authenticates only via the trusted ingress header.
        password_hash=hash_password(secrets.token_urlsafe(32)),
        is_owner=not has_owner,
        ha_user_id=ha_id,
        group_id=group.id,
    )
    db.session.add(user)
    try:
        db.session.commit()
        return user
    except IntegrityError:
        # Parallel first requests from the same HA user race to provision it;
        # the loser rolls back and re-reads the winner's row.
        db.session.rollback()
        return db.session.query(User).filter_by(ha_user_id=ha_id).first()


def load_current_user():
    """Resolve the current user from three independent sources, in order.

    The order matters: it lets a machine client (the Home Assistant integration,
    the MCP server) authenticate by token whether or not ``DISABLE_AUTH`` is set,
    while the browser keeps working behind ingress. ``DISABLE_AUTH`` then only
    controls the open fallback (step 3), not whether tokens/ingress are honored.

      1. An explicit ``Authorization: Bearer`` token — a long-lived API key or a
         login JWT. A present-but-INVALID token is a 401, never a silent
         downgrade to the shared user.
      2. A trusted Home Assistant ingress identity (``X-Remote-User-*`` from the
         Supervisor peer), provisioning the per-HA-user account.
      3. In open mode (``DISABLE_AUTH``) only: the shared local user — covering
         both a standalone open deployment and an ingress request that arrived
         without identity headers.
    """
    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        token = header[len("Bearer "):].strip()
        # Long-lived API keys are prefixed so we can route them without a JWT
        # decode; either way an invalid token resolves to None (→ 401).
        if token.startswith(TOKEN_PREFIX):
            return _user_from_api_token(token)
        user_id = decode_token(token)
        return db.session.get(User, user_id) if user_id else None

    ingress = _ingress_user()
    if ingress is not None:
        return ingress

    if current_app.config["DISABLE_AUTH"]:
        return _default_user()

    return None


def _user_from_api_token(raw: str):
    record = (
        db.session.query(ApiToken).filter_by(token_hash=hash_token(raw)).first()
    )
    if record is None:
        return None
    # Scope gate: an MCP-only key must not authenticate the REST API (it is issued
    # for the MCP server alone). full/rest (and legacy NULL → "full") pass.
    # `mcp` keys are for the MCP transport alone and `debug` keys for the MCP
    # debug tools alone — neither authenticates the REST API. This is the one
    # place the scope is checked for REST, so a new scope is denied here or
    # nowhere.
    if (record.scope or "full") in ("mcp", "debug"):
        return None
    # Access class: a read-only key may authenticate but only for safe methods —
    # the decorators below 403 a mutating request. Legacy NULL → "write".
    g.token_access = record.access or "write"
    # Record usage, but at most once a minute to avoid a write on every request.
    now = datetime.utcnow()
    if record.last_used_at is None or (now - record.last_used_at).total_seconds() > 60:
        record.last_used_at = now
        db.session.commit()
    return db.session.get(User, record.user_id)


def _read_only_blocked():
    """A read-only API key may only make safe (GET/HEAD/OPTIONS) requests. Returns a
    403 response when the authenticated token is read-only and the method mutates,
    else None. Non-token users (JWT/ingress/default) have no `token_access` → allowed."""
    if (getattr(g, "token_access", "write") == "read"
            and request.method not in ("GET", "HEAD", "OPTIONS")):
        return jsonify({"error": "this API key is read-only"}), 403
    return None


def login_required(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        user = load_current_user()
        if user is None:
            return jsonify({"error": "unauthorized"}), 401
        blocked = _read_only_blocked()
        if blocked is not None:
            return blocked
        g.current_user = user
        g.current_group = user.group
        return fn(*args, **kwargs)

    return wrapper


def instance_admin_or_403():
    """Gate whole-INSTANCE operations that span every household.

    ``is_owner`` is only a per-group role — any self-registered user owns their
    own group — so it is not enough for something that reads across households.
    Require the owner of the primary (first-created) group: the operator who set
    the add-on up. A single-household install passes unchanged; a
    later-registered household cannot reach the whole instance.

    Returns a response tuple when denied, else None. Modelled on Edibl's
    ``instance_admin_required``; the three apps share this authorization model.
    """
    user = load_current_user()
    if user is None:
        return jsonify({"error": "unauthorized"}), 401
    primary = db.session.query(Group).order_by(Group.created_at.asc()).first()
    if not user.is_owner or primary is None or user.group_id != primary.id:
        return jsonify({"error": "instance administrator privileges required"}), 403
    blocked = _read_only_blocked()
    if blocked is not None:
        return blocked
    g.current_user = user
    g.current_group = user.group
    return None


def owner_required(fn):
    """Like login_required, but 403s a non-owner. For household config that
    members shouldn't change (AI provider, Edibl connection, user management)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        user = load_current_user()
        if user is None:
            return jsonify({"error": "unauthorized"}), 401
        if not user.is_owner:
            return jsonify({"error": "owner privileges required"}), 403
        blocked = _read_only_blocked()
        if blocked is not None:
            return blocked
        g.current_user = user
        g.current_group = user.group
        return fn(*args, **kwargs)

    return wrapper


def current_user() -> User:
    return g.current_user


def current_group() -> Group:
    return g.current_group
