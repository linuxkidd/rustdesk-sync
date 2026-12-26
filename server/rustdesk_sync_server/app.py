"""HTTP app. Two separate worlds share it:

  /api/v1/*         PCs, authenticated by a bearer machine token
  /auth/*, /dash/*  the dashboard, authenticated by passkey + session cookie

A machine token can't reach the dashboard and a dashboard session can't reach
the machine API. The server never holds the sync key: envelopes, attestations
and record blobs are opaque to it (see rdvault.py in the client).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from urllib.parse import urlsplit

import webauthn
from starlette.applications import Starlette
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Route
from webauthn.helpers import base64url_to_bytes, options_to_json
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria, PublicKeyCredentialDescriptor,
    ResidentKeyRequirement, UserVerificationRequirement)

from .db import DB, sha

STATIC = os.path.join(os.path.dirname(__file__), "static")
SMALL, LARGE = 64 * 1024, 32 * 1024 * 1024  # request sizes; a key change sends every record at once
MAX_RECORDS = 20000  # far more peers than one person has; about what fits in LARGE
CHALLENGE_TTL = 300
SESSION_MAX, SESSION_IDLE = 12 * 3600, 2 * 3600
RECENT = 600  # sensitive dashboard actions need a passkey check this fresh
HEX64, HEX32 = re.compile(r"[0-9a-f]{64}"), re.compile(r"[0-9a-f]{32}")
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                               "connect-src 'self'; img-src 'self'; base-uri 'none'; "
                               "form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin",
    "Cache-Control": "no-store",
}


class Err(Exception):
    def __init__(self, status, code, message):
        self.status, self.code, self.message = status, code, message


def bad(message):
    return Err(400, "bad_request", message)


async def read_json(request, limit=SMALL) -> dict:
    if request.headers.get("content-type", "").split(";")[0].strip() != "application/json":
        raise bad("expected JSON")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise Err(413, "too_large", "request too large")
    try:
        data = json.loads(bytes(body))
    except (ValueError, RecursionError):
        raise bad("invalid JSON") from None
    if not isinstance(data, dict):
        raise bad("expected a JSON object")
    return data


def text(d, key, limit=200, pattern=None) -> str:
    v = d.get(key)
    if not isinstance(v, str) or not 0 < len(v) <= limit or pattern and not pattern.fullmatch(v):
        raise bad(f"invalid {key}")
    return v


def number(d, key, low=0) -> int:
    v = d.get(key)
    if type(v) is not int or not low <= v < 2 ** 53:
        raise bad(f"invalid {key}")
    return v


def label(d, key="name") -> str:
    v = " ".join(text(d, key, 60).split())
    if not v or not v.isprintable():
        raise bad(f"invalid {key}")
    return v


def b64_text(d, key, limit, exact=None) -> str:
    v = text(d, key, limit)
    try:
        raw = base64.b64decode(v, validate=True)
    except ValueError:
        raise bad(f"invalid {key}") from None
    if exact and len(raw) != exact:
        raise bad(f"invalid {key}")
    return v


def envelope(d, epoch, kind) -> str:
    e = d.get("envelope")
    if not isinstance(e, dict) or e.get("epoch") != epoch or e.get("kind") != kind:
        raise bad("invalid envelope")
    return json.dumps({"kind": kind, "epoch": epoch, "sealed": b64_text(e, "sealed", 1024),
                       "auth": text(e, "auth", 64, HEX64)})


class Limiter:
    """At most n calls per minute per key."""

    def __init__(self, n):
        self.n, self.minute, self.hits = n, 0, {}

    def check(self, key):
        now = int(time.time() // 60)
        if now != self.minute:
            self.minute, self.hits = now, {}
        self.hits[key] = self.hits.get(key, 0) + 1
        if self.hits[key] > self.n:
            raise Err(429, "slow_down", "too many attempts; wait a minute")


class Server:
    def __init__(self, db: DB, origin: str):
        u = urlsplit(origin)
        if u.scheme != "https" and not (u.scheme == "http" and u.hostname == "localhost"):
            raise SystemExit("RUSTDESK_SYNC_ORIGIN must be https://… (passkeys require it)")
        if u.path or u.query or u.fragment or not u.hostname:
            raise SystemExit("RUSTDESK_SYNC_ORIGIN must be just https://hostname, with no path")
        self.db, self.origin, self.rp_id = db, origin, u.hostname
        secure = u.scheme == "https"
        self.cookie = "__Host-rustdesk-sync" if secure else "rustdesk-sync"
        self.secure = secure
        self.challenges = {}
        self.auth_limit, self.token_limit = Limiter(30), Limiter(60)
        if db.get("user_id") is None:
            db.set("user_id", secrets.token_hex(32))

    # ------------------------------------------------------------------
    # sessions and passkeys
    # ------------------------------------------------------------------
    def session(self, request, recent=False):
        raw = request.cookies.get(self.cookie, "")
        s = self.db.one("SELECT * FROM sessions WHERE hash=?", sha(raw)) if raw else None
        now = time.time()
        if not s or now - s["created"] > SESSION_MAX or now - s["last_seen"] > SESSION_IDLE:
            raise Err(401, "signed_out", "sign in first")
        if recent and now - s["created"] > RECENT:
            raise Err(403, "reauth", "confirm with your passkey")
        if now - s["last_seen"] > 60:
            self.db.run("UPDATE sessions SET last_seen=? WHERE hash=?", now, s["hash"])
        return s

    def start_session(self, passkey_id, old=None) -> Response:
        raw, now = secrets.token_urlsafe(32), time.time()
        self.db.run("DELETE FROM sessions WHERE created<? OR last_seen<? OR hash=?",
                    now - SESSION_MAX, now - SESSION_IDLE, sha(old or ""))
        self.db.run("INSERT INTO sessions VALUES (?,?,?,?)", sha(raw), passkey_id, now, now)
        r = JSONResponse({"ok": True})
        r.set_cookie(self.cookie, raw, max_age=SESSION_MAX, path="/", secure=self.secure,
                     httponly=True, samesite="strict")
        return r

    def challenge(self, purpose) -> tuple[str, bytes]:
        now = time.time()
        self.challenges = {k: v for k, v in self.challenges.items() if v[2] > now}
        if len(self.challenges) >= 1000:
            raise Err(429, "slow_down", "too many sign-ins in progress")
        cid, ch = secrets.token_urlsafe(16), secrets.token_bytes(32)
        self.challenges[cid] = (purpose, ch, now + CHALLENGE_TTL)
        return cid, ch

    def take_challenge(self, d, purpose) -> bytes:
        c = self.challenges.pop(text(d, "challenge_id"), None)  # single use
        if not c or c[0] != purpose or c[2] < time.time():
            raise bad("that attempt expired; try again")
        return c[1]

    def registration_options(self, purpose):
        cid, ch = self.challenge(purpose)
        opts = webauthn.generate_registration_options(
            rp_id=self.rp_id, rp_name="rustdesk-sync", user_name="rustdesk-sync admin",
            user_id=bytes.fromhex(self.db.get("user_id")), challenge=ch,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED),
            exclude_credentials=[PublicKeyCredentialDescriptor(id=r["cred_id"])
                                 for r in self.db.all("SELECT cred_id FROM passkeys")])
        return JSONResponse({"challenge_id": cid, "options": json.loads(options_to_json(opts))})

    def add_passkey(self, d, challenge, name) -> int:
        try:
            v = webauthn.verify_registration_response(
                credential=d.get("credential"), expected_challenge=challenge,
                expected_rp_id=self.rp_id, expected_origin=self.origin,
                require_user_verification=True)
        except Exception:
            raise bad("that passkey could not be verified") from None
        return self.db.c.execute(
            "INSERT INTO passkeys (cred_id,public_key,sign_count,name,created) VALUES (?,?,?,?,?)",
            (v.credential_id, v.credential_public_key, v.sign_count, name, time.time())).lastrowid

    def check_setup_code(self, d) -> str:
        h = sha(text(d, "code"))
        if not self.db.one("SELECT 1 FROM setup_codes WHERE hash=? AND expires>?", h, time.time()):
            raise Err(403, "bad_code", "this setup link is invalid, used or expired")
        return h

    async def setup_begin(self, request):
        self.auth_limit.check(request.client.host)
        h = self.check_setup_code(await read_json(request))
        return self.registration_options("setup:" + h)

    async def setup_finish(self, request):
        d = await read_json(request)
        h, name = self.check_setup_code(d), label(d)
        ch = self.take_challenge(d, "setup:" + h)
        with self.db.tx():
            pid = self.add_passkey(d, ch, name)
            self.db.run("DELETE FROM setup_codes WHERE hash=?", h)
            self.db.audit("setup link", "passkey added", name, request.client.host)
        return self.start_session(pid)

    async def login_begin(self, request):
        self.auth_limit.check(request.client.host)
        cid, ch = self.challenge("login")
        opts = webauthn.generate_authentication_options(
            rp_id=self.rp_id, challenge=ch, user_verification=UserVerificationRequirement.REQUIRED)
        return JSONResponse({"challenge_id": cid, "options": json.loads(options_to_json(opts))})

    async def login_finish(self, request):
        d = await read_json(request)
        ch, cred = self.take_challenge(d, "login"), d.get("credential")
        try:
            row = self.db.one("SELECT * FROM passkeys WHERE cred_id=?",
                              base64url_to_bytes(cred["rawId"]))
            v = webauthn.verify_authentication_response(
                credential=cred, expected_challenge=ch, expected_rp_id=self.rp_id,
                expected_origin=self.origin, credential_public_key=row["public_key"],
                credential_current_sign_count=row["sign_count"], require_user_verification=True)
        except Exception:
            self.db.audit("unknown", "sign-in failed", "", request.client.host)
            raise Err(401, "bad_passkey", "that passkey was not accepted") from None
        self.db.run("UPDATE passkeys SET sign_count=?, last_used=? WHERE id=?",
                    v.new_sign_count, time.time(), row["id"])
        self.db.audit(row["name"], "signed in", "", request.client.host)
        return self.start_session(row["id"], request.cookies.get(self.cookie))

    async def logout(self, request):
        s, d = self.session(request), await read_json(request)
        if d.get("everywhere"):
            self.db.run("DELETE FROM sessions")
        self.db.run("DELETE FROM sessions WHERE hash=?", s["hash"])
        r = JSONResponse({"ok": True})
        r.delete_cookie(self.cookie, path="/", secure=self.secure, httponly=True, samesite="strict")
        return r

    async def passkey_begin(self, request):
        self.session(request, recent=True)
        return self.registration_options("add")

    async def passkey_finish(self, request):
        s, d = self.session(request, recent=True), await read_json(request)
        name = label(d)
        self.add_passkey(d, self.take_challenge(d, "add"), name)
        self.db.audit(self.who(s), "passkey added", name, request.client.host)
        return JSONResponse({"ok": True})

    async def passkey_delete(self, request):
        s, pid = self.session(request, recent=True), request.path_params["id"]
        actor = self.who(s)
        with self.db.tx():
            row = self.db.one("SELECT name FROM passkeys WHERE id=?", pid)
            if not row:
                raise Err(404, "not_found", "no such passkey")
            if self.db.one("SELECT COUNT(*) n FROM passkeys")["n"] < 2:
                raise Err(409, "last_passkey", "you can't remove your only passkey")
            self.db.run("DELETE FROM passkeys WHERE id=?", pid)
            self.db.audit(actor, "passkey removed", row["name"], request.client.host)
        return JSONResponse({"ok": True})

    def who(self, s) -> str:
        return self.db.one("SELECT name FROM passkeys WHERE id=?", s["passkey_id"])["name"]

    # ------------------------------------------------------------------
    # dashboard
    # ------------------------------------------------------------------
    async def dash_state(self, request):
        s = self.session(request)
        rec = self.db.one("SELECT * FROM machines WHERE kind='recovery'")
        return JSONResponse({
            "now": time.time(), "this_passkey": s["passkey_id"],
            "epoch": self.db.get("epoch", 0), "rotate": self.db.get("rotate", False),
            "records": self.db.one("SELECT COUNT(*) n FROM records")["n"],
            "recovery": rec["created"] if rec else None,
            "machines": [dict(r) for r in self.db.all(
                "SELECT id,name,created,expires,last_used,last_ip,revoked,enrolled,"
                "public_key IS NOT NULL AS connected FROM machines WHERE kind='pc' "
                "ORDER BY revoked IS NOT NULL, name COLLATE NOCASE")],
            "passkeys": [dict(r) for r in self.db.all(
                "SELECT id,name,created,last_used FROM passkeys ORDER BY id")],
            "audit": [dict(r) for r in self.db.all(
                "SELECT at,actor,event,detail,ip FROM (SELECT *, ROW_NUMBER() OVER "
                "(PARTITION BY event ORDER BY id DESC) n FROM audit) WHERE n <= 30 ORDER BY id DESC LIMIT 200")]})

    async def machine_create(self, request):
        s, d = self.session(request, recent=True), await read_json(request)
        name, days = label(d), d.get("expires_days")
        if days is not None and (type(days) is not int or not 1 <= days <= 3650):
            raise bad("invalid expires_days")
        token, now = "rds_" + secrets.token_urlsafe(32), time.time()
        with self.db.tx():
            if self.db.one("SELECT 1 FROM machines WHERE revoked IS NULL AND name=?", name):
                raise Err(409, "name_taken", "there is already a machine with that name")
            self.db.run("INSERT INTO machines (id,name,token_hash,created,expires) VALUES (?,?,?,?,?)",
                        secrets.token_hex(16), name, sha(token), now,
                        now + days * 86400 if days else None)
            self.db.audit(self.who(s), "token created", name, request.client.host)
        return JSONResponse({"token": token})

    def machine_row(self, request):
        m = self.db.one("SELECT * FROM machines WHERE kind='pc' AND id=?", request.path_params["id"])
        if not m:
            raise Err(404, "not_found", "no such machine")
        return m

    async def machine_token(self, request):
        """Replace a machine's token; it keeps its name and approval."""
        s, token = self.session(request, recent=True), "rds_" + secrets.token_urlsafe(32)
        d = await read_json(request)
        days = d.get("expires_days")
        if days is not None and (type(days) is not int or not 1 <= days <= 3650):
            raise bad("invalid expires_days")
        with self.db.tx():
            m = self.machine_row(request)
            if m["revoked"]:
                raise Err(409, "revoked", "that machine is revoked; create a new token")
            self.db.run("UPDATE machines SET token_hash=?, expires=? WHERE id=?", sha(token),
                        time.time() + days * 86400 if days else None, m["id"])
            self.db.audit(self.who(s), "token replaced", m["name"], request.client.host)
        return JSONResponse({"token": token})

    async def machine_revoke(self, request):
        s = self.session(request)  # deliberately no re-check: revoking must be quick
        with self.db.tx():
            m = self.machine_row(request)
            if not m["revoked"]:
                if self.db.one("SELECT 1 FROM envelopes WHERE machine_id=?", m["id"]):
                    self.db.set("rotate", True)
                self.db.run("DELETE FROM envelopes WHERE machine_id=?", m["id"])
                self.db.run("UPDATE machines SET revoked=?, token_hash=NULL, enrolled=0, "
                            "attest=NULL, pair_proof=NULL WHERE id=?", time.time(), m["id"])
                self.db.audit(self.who(s), "machine revoked", m["name"], request.client.host)
        return JSONResponse({"ok": True})

    async def machine_forget(self, request):
        self.session(request)
        if not self.db.run("DELETE FROM machines WHERE kind='pc' AND revoked IS NOT NULL AND id=?",
                           request.path_params["id"]):
            raise Err(409, "not_revoked", "revoke the machine first")
        return JSONResponse({"ok": True})

    # ------------------------------------------------------------------
    # machine API
    # ------------------------------------------------------------------
    def machine(self, request, enrolled=True):
        kind, _, token = request.headers.get("authorization", "").partition(" ")
        m = self.db.one("SELECT * FROM machines WHERE token_hash=? AND revoked IS NULL",
                        sha(token)) if kind == "Bearer" and token else None
        now = time.time()
        if not m:
            self.token_limit.check(request.client.host)
            raise Err(401, "bad_token", "this machine token is not valid (revoked?)")
        if m["expires"] and m["expires"] < now:
            raise Err(401, "expired", "this machine token has expired; replace it in the dashboard")
        if now - (m["last_used"] or 0) > 30 or m["last_ip"] != request.client.host:
            self.db.run("UPDATE machines SET last_used=?, last_ip=? WHERE id=?",
                        now, request.client.host, m["id"])
        if enrolled and not m["enrolled"]:
            raise Err(403, "not_approved", "this PC has not been approved yet")
        return m

    def grant(self, mid, d, epoch, kind):
        """Store one key holder's sealed sync key."""
        env, att = envelope(d, epoch, kind), text(d, "attest", 64, HEX64)
        if kind == "pair":
            self.db.run("DELETE FROM envelopes WHERE machine_id=?", mid)
        self.db.run("INSERT INTO envelopes VALUES (?,?,?)", mid, epoch, env)
        self.db.run("UPDATE machines SET enrolled=1, attest=?, pair_proof=NULL WHERE id=?", att, mid)

    def envelopes(self, mid):
        return [json.loads(r["body"]) for r in
                self.db.all("SELECT body FROM envelopes WHERE machine_id=? ORDER BY epoch", mid)]

    async def enroll(self, request):
        d = await read_json(request)
        pk = b64_text(d, "public_key", 64, exact=32)
        proof = text(d, "pair_proof", 64, HEX64) if d.get("pair_proof") is not None else None
        with self.db.tx():
            m = self.machine(request, enrolled=False)
            if m["public_key"] and m["public_key"] != pk:
                raise Err(409, "token_in_use", "this token already belongs to another "
                                               "installation; create a new one")
            if not m["public_key"]:
                self.db.audit(m["name"], "machine connected", "", request.client.host)
            self.db.run("UPDATE machines SET public_key=? WHERE id=?", pk, m["id"])
            if proof and not m["enrolled"]:
                self.db.run("UPDATE machines SET pair_proof=? WHERE id=?", proof, m["id"])
        return JSONResponse({"machine_id": m["id"], "name": m["name"],
                             "epoch": self.db.get("epoch", 0), "enrolled": bool(m["enrolled"])})

    async def init(self, request):
        d = await read_json(request)
        with self.db.tx():
            m = self.machine(request, enrolled=False)
            if self.db.get("epoch", 0) or not m["public_key"]:
                raise Err(409, "conflict", "another PC set up the vault first; run connect again")
            self.db.set("epoch", 1)
            self.db.set("proof_hash", text(d, "proof_hash", 64, HEX64))
            self.grant(m["id"], d, 1, "pair")
            self.db.audit(m["name"], "sync key created", "", request.client.host)
        return JSONResponse({"ok": True})

    async def state(self, request):
        m = self.machine(request, enrolled=False)
        out = {"machine_id": m["id"], "name": m["name"], "enrolled": bool(m["enrolled"]),
               "epoch": self.db.get("epoch", 0), "rev": self.db.get("rev", 0),
               "rotate": False, "envelopes": [], "pending": [], "records": []}
        if m["enrolled"]:
            out.update(
                rotate=self.db.get("rotate", False), envelopes=self.envelopes(m["id"]),
                pending=[r["name"] for r in self.pending_rows()],
                records=[dict(r) for r in self.db.all("SELECT id,rev,epoch,blob FROM records")])
        return JSONResponse(out)

    def pending_rows(self):
        return self.db.all("SELECT id,name,public_key,pair_proof FROM machines WHERE kind='pc' "
                           "AND revoked IS NULL AND enrolled=0 AND pair_proof IS NOT NULL "
                           "AND (expires IS NULL OR expires>?)", time.time())

    async def pending(self, request):
        self.machine(request)
        return JSONResponse([dict(r) for r in self.pending_rows()])

    async def grant_machine(self, request):
        """Approve a waiting PC. The caller is an approved PC, or a PC that
        proves it obtained the sync key through the recovery key."""
        d = await read_json(request)
        with self.db.tx():
            m = self.machine(request, enrolled=False)
            target = text(d, "machine_id", 32, HEX32)
            if not m["enrolled"]:
                proof = hashlib.sha256(text(d, "proof", 64, HEX64).encode()).hexdigest() \
                    if d.get("proof") else ""
                if target != m["id"] or not hmac.compare_digest(
                        proof, self.db.get("proof_hash", "-")):
                    raise Err(403, "not_approved", "this PC has not been approved yet")
            t = self.db.one("SELECT * FROM machines WHERE id=? AND kind='pc' AND revoked IS NULL "
                            "AND enrolled=0 AND pair_proof IS NOT NULL", target)
            if not t:
                raise Err(404, "not_found", "that PC is not waiting for approval")
            self.grant(target, d, self.db.get("epoch", 0), "pair")
            by = m["name"] if m["enrolled"] else "recovery key"
            self.db.audit(by, "machine approved", t["name"], request.client.host)
        return JSONResponse({"ok": True})

    async def roster(self, request):
        self.machine(request)
        return JSONResponse([dict(r) for r in self.db.all(
            "SELECT id,name,public_key,attest FROM machines WHERE enrolled=1 AND revoked IS NULL")])

    async def record_put(self, request):
        rid, d = request.path_params["id"], await read_json(request)
        if not HEX64.fullmatch(rid):
            raise bad("invalid record id")
        base, epoch, blob = number(d, "base_rev"), number(d, "epoch", 1), b64_text(d, "blob", 48 * 1024)
        with self.db.tx():
            self.machine(request)
            if epoch != self.db.get("epoch", 0):
                raise Err(409, "epoch", "the sync key has changed")
            cur = self.db.one("SELECT rev FROM records WHERE id=?", rid)
            if (cur["rev"] if cur else 0) != base:
                raise Err(409, "conflict", "the record has changed")
            if not cur and self.db.one("SELECT COUNT(*) n FROM records")["n"] >= MAX_RECORDS:
                raise Err(409, "full", "too many records")
            rev = self.db.next_rev()
            self.db.run("INSERT INTO records VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                        "rev=excluded.rev, epoch=excluded.epoch, blob=excluded.blob", rid, rev, epoch, blob)
        return JSONResponse({"rev": rev})

    async def rotate(self, request):
        self.machine(request)  # before accepting a large body
        d = await read_json(request, LARGE)
        epoch, if_rev, ph = number(d, "epoch", 2), number(d, "if_rev"), text(d, "proof_hash", 64, HEX64)
        grants, records = d.get("grants"), d.get("records")
        if not isinstance(grants, list) or not isinstance(records, list) or \
                len(records) > MAX_RECORDS or not all(isinstance(x, dict) for x in grants + records):
            raise bad("invalid key change")
        with self.db.tx():
            m = self.machine(request)
            if epoch != self.db.get("epoch", 0) + 1 or if_rev != self.db.get("rev", 0):
                raise Err(409, "conflict", "something changed meanwhile; retrying later")
            holders = {r["id"] for r in self.db.all("SELECT id FROM machines WHERE enrolled=1")}
            ids = {text(g, "machine_id", 32, HEX32) for g in grants}
            if m["id"] not in ids or len(ids) != len(grants) or not ids <= holders:
                raise Err(409, "conflict", "the list of machines changed; retrying later")
            for g in grants:
                self.grant(g["machine_id"], g, epoch, "link")
            for mid in holders - ids:
                self.db.run("DELETE FROM envelopes WHERE machine_id=?", mid)
                self.db.run("UPDATE machines SET enrolled=0, attest=NULL WHERE id=?", mid)
            self.db.run("DELETE FROM records")
            for r in records:
                self.db.run("INSERT OR REPLACE INTO records VALUES (?,?,?,?)",
                            text(r, "id", 64, HEX64), self.db.next_rev(), epoch,
                            b64_text(r, "blob", 48 * 1024))
            self.db.next_rev()
            self.db.set("epoch", epoch)
            self.db.set("proof_hash", ph)
            self.db.set("rotate", False)
            self.db.audit(m["name"], "sync key changed", f"{len(ids)} key holders", request.client.host)
        return JSONResponse({"ok": True})

    async def recovery_set(self, request):
        d = await read_json(request)
        rid, pk = text(d, "id", 32, HEX32), b64_text(d, "public_key", 64, exact=32)
        with self.db.tx():
            m = self.machine(request)
            if self.db.run("DELETE FROM machines WHERE kind='recovery'"):
                self.db.set("rotate", True)  # the old recovery key must stop working
            if self.db.one("SELECT 1 FROM machines WHERE id=?", rid):
                raise bad("invalid id")
            self.db.run("INSERT INTO machines (id,kind,name,created,public_key) "
                        "VALUES (?,'recovery','recovery key',?,?)", rid, time.time(), pk)
            self.grant(rid, d, self.db.get("epoch", 0), "pair")
            self.db.audit(m["name"], "recovery key created", "", request.client.host)
        return JSONResponse({"ok": True})

    async def recovery_get(self, request):
        m = self.machine(request, enrolled=False)
        r = self.db.one("SELECT * FROM machines WHERE kind='recovery' AND enrolled=1")
        if not r:
            raise Err(404, "not_found", "no recovery key was ever created")
        self.db.audit(m["name"], "recovery data fetched", "", request.client.host)
        return JSONResponse({"machine_id": m["id"], "public_key": r["public_key"],
                             "epoch": self.db.get("epoch", 0), "envelopes": self.envelopes(r["id"])})


def page(name, media):
    async def handler(request):
        return FileResponse(os.path.join(STATIC, name), media_type=media)
    return handler


def create_app(db: DB, origin: str) -> Starlette:
    s = Server(db, origin)
    api, post = "/api/v1", ["POST"]

    async def health(request):
        db.one("SELECT 1")
        return JSONResponse({"ok": True})

    async def on_err(request, e):
        return JSONResponse({"error": e.code, "message": e.message}, e.status)

    app = Starlette(exception_handlers={Err: on_err}, routes=[
        Route("/", page("index.html", "text/html")),
        Route("/setup", page("index.html", "text/html")),
        Route("/app.js", page("app.js", "text/javascript")),
        Route("/style.css", page("style.css", "text/css")),
        Route("/healthz", health),
        Route("/auth/setup/begin", s.setup_begin, methods=post),
        Route("/auth/setup/finish", s.setup_finish, methods=post),
        Route("/auth/login/begin", s.login_begin, methods=post),
        Route("/auth/login/finish", s.login_finish, methods=post),
        Route("/auth/passkey/begin", s.passkey_begin, methods=post),
        Route("/auth/passkey/finish", s.passkey_finish, methods=post),
        Route("/auth/logout", s.logout, methods=post),
        Route("/dash/state", s.dash_state),
        Route("/dash/machines", s.machine_create, methods=post),
        Route("/dash/machines/{id}/token", s.machine_token, methods=post),
        Route("/dash/machines/{id}/revoke", s.machine_revoke, methods=post),
        Route("/dash/machines/{id}/forget", s.machine_forget, methods=post),
        Route("/dash/passkeys/{id:int}/delete", s.passkey_delete, methods=post),
        Route(api + "/enroll", s.enroll, methods=post),
        Route(api + "/init", s.init, methods=post),
        Route(api + "/state", s.state),
        Route(api + "/pending", s.pending),
        Route(api + "/grant", s.grant_machine, methods=post),
        Route(api + "/roster", s.roster),
        Route(api + "/records/{id}", s.record_put, methods=["PUT"]),
        Route(api + "/rotate", s.rotate, methods=post),
        Route(api + "/recovery", s.recovery_set, methods=post),
        Route(api + "/recovery", s.recovery_get),
    ])
    app.state.server = s

    async def guard(scope, receive, send):
        """Security headers everywhere; same-origin check on dashboard writes."""
        if scope["type"] != "http":
            return await app(scope, receive, send)
        headers = dict(scope["headers"])

        async def send_with_headers(msg):
            if msg["type"] == "http.response.start":
                msg = dict(msg, headers=list(msg["headers"]) + [
                    (k.lower().encode(), v.encode()) for k, v in HEADERS.items()] + (
                    [(b"strict-transport-security", b"max-age=31536000")] if s.secure else []))
            await send(msg)

        if scope["method"] not in ("GET", "HEAD") and scope["path"].startswith(("/auth/", "/dash/")) \
                and headers.get(b"origin", b"").decode("latin-1") != origin:
            r = JSONResponse({"error": "bad_origin", "message":
                              "wrong address: open the dashboard at " + origin}, 403)
            return await r(scope, receive, send_with_headers)
        await app(scope, receive, send_with_headers)

    guard.server = s
    return guard
