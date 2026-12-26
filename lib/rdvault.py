"""rdvault — client side of the rustdesk-sync server: encryption, pairing, transport.

The server is treated as untrusted. It stores ciphertext and relays messages;
it can withhold data, but it can't read or forge any. In detail:

  sync key    A random 32-byte key shared by the approved PCs. Records are
              XChaCha20-Poly1305 encrypted under keys derived from it, and are
              filed under an HMAC of the peer id, so the server doesn't learn
              which machines you connect to.
  pairing     A new PC makes an X25519 key pair and a 100-bit pairing code.
              You type the code into an approved PC. Both sides use it to
              authenticate each other (an HMAC over the public key one way,
              and over the sealed sync key the other), so a dishonest server
              can swap in neither its own PC nor its own sync key.
  key change  After a revocation, an approved PC makes a new sync key, seals it
              to every PC still approved, and re-encrypts all records. Each new
              key is authenticated with the previous one. PCs only seal to
              public keys that an approved PC vouched for ("attest").
  recovery    The offline recovery key acts like one more approved PC.
  this PC     identity.json holds the token and keys, encrypted with a random
              key that is kept in the system keychain (rdkeychain.py).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

import rdcore
import rdkeychain

NONCE = rdcore.NONCEBYTES
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"  # Crockford base32
CODE_LEN = 20
MAX_RESPONSE = 32 * 1024 * 1024  # room for some 20,000 peers; stops a bad server filling the memory
# File stems RustDesk can produce on any OS (it base64-encodes other ids).
_PEER_ID_OK = re.compile(r'[^<>:"/\\|?*\x00-\x1f.][^<>:"/\\|?*\x00-\x1f]{0,199}')


class VaultError(RuntimeError):
    pass


class Conflict(VaultError):
    """The record or key changed on the server since we last read it."""


class NotConnected(VaultError):
    """`connect` hasn't been run on this PC."""


class NotApproved(VaultError):
    """No approved PC has let this one in yet."""


class KeyMissing(VaultError):
    """identity.json can't be decrypted, and waiting won't help."""


class ApiError(VaultError):
    def __init__(self, status, code, message):
        super().__init__(message or f"server returned {status}")
        self.status, self.code = status, code


# ---------------------------------------------------------------------------
# crypto
# ---------------------------------------------------------------------------

def b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def unb64(s) -> bytes:
    return base64.b64decode(s, validate=True)


def derive(key: bytes, label: str) -> bytes:
    return hmac.new(key, b"rustdesk-sync/v1/" + label.encode(), hashlib.sha256).digest()


def mac(key: bytes, *parts: bytes) -> str:
    h = hmac.new(key, digestmod=hashlib.sha256)
    for p in parts:  # length-prefixed, so parts can't run into each other
        h.update(len(p).to_bytes(8, "big") + p)
    return h.hexdigest()


def same(a, b) -> bool:
    return isinstance(a, str) and isinstance(b, str) and \
        hmac.compare_digest(a.encode(), b.encode())


def valid_peer_id(pid) -> bool:
    return isinstance(pid, str) and bool(_PEER_ID_OK.fullmatch(pid))


def record_id(key: bytes, peer_id: str) -> str:
    return mac(derive(key, "index"), peer_id.encode())


def _record_aad(epoch: int, rid: str) -> bytes:
    return f"rustdesk-sync/v1/record/{epoch}/{rid}".encode()


def encrypt_record(sodium, key: bytes, epoch: int, rec: dict):
    rid = record_id(key, rec["peer_id"])
    nonce = secrets.token_bytes(NONCE)
    # Pad so the size doesn't reveal e.g. whether a password is saved.
    pt = json.dumps(rec, sort_keys=True).encode()
    pt += b" " * (-len(pt) % 1024)
    return rid, b64(nonce + sodium.aead_encrypt(
        pt, _record_aad(epoch, rid), nonce, derive(key, "record")))


def decrypt_record(sodium, key: bytes, epoch: int, rid: str, blob: str):
    """The record, or None if it wasn't made by a PC holding this key."""
    try:
        raw = unb64(blob)
        pt = sodium.aead_decrypt(raw[NONCE:], _record_aad(epoch, rid), raw[:NONCE],
                                 derive(key, "record"))
        rec = json.loads(pt) if pt else None
        if rec and valid_peer_id(rec["peer_id"]) and record_id(key, rec["peer_id"]) == rid \
                and isinstance(rec["ver"], int):
            rec["updated_at"] = float(rec["updated_at"])
            rec["used_at"] = float(rec.get("used_at") or 0)
            return rec
    except (ValueError, KeyError, TypeError):
        pass
    return None


def attest(key: bytes, machine_id: str, pk: bytes) -> str:
    return mac(derive(key, "attest"), machine_id.encode(), pk)


def server_proof(key: bytes) -> str:
    """Shows the server we hold the sync key without telling it the key."""
    return derive(key, "server-proof").hex()


def proof_hash(key: bytes) -> str:
    return hashlib.sha256(server_proof(key).encode()).hexdigest()


def make_envelope(sodium, new_key: bytes, epoch: int, pk: bytes, kind: str, auth_key: bytes):
    """Seal the sync key to one PC. kind 'pair' is authenticated by the
    pairing secret, 'link' by the previous sync key."""
    sealed = sodium.box_seal(json.dumps({"epoch": epoch, "key": b64(new_key)}).encode(), pk)
    return {"kind": kind, "epoch": epoch, "sealed": b64(sealed),
            "auth": mac(derive(auth_key, "envelope-" + kind), str(epoch).encode(), pk, sealed)}


def open_envelope(sodium, env: dict, kind: str, pk: bytes, sk: bytes, auth_key: bytes):
    try:
        epoch, sealed = env["epoch"], unb64(env["sealed"])
        want = mac(derive(auth_key, "envelope-" + kind), str(epoch).encode(), pk, sealed)
        if env["kind"] != kind or not same(want, env["auth"]):
            return None
        body = json.loads(sodium.box_seal_open(sealed, pk, sk) or b"{}")
        key = unb64(body["key"])
        return key if body["epoch"] == epoch and len(key) == 32 else None
    except (ValueError, KeyError, TypeError):
        return None


def open_chain(sodium, envelopes, pk, sk, epoch: int, key, pair_secret):
    """Walk from (epoch, key), or from a pairing, to the newest key we can
    authenticate. Returns (epoch, key)."""
    for env in sorted(envelopes, key=lambda e: e["epoch"]):
        if key is None:
            if pair_secret and env["kind"] == "pair":
                key = open_envelope(sodium, env, "pair", pk, sk, pair_secret)
                epoch = env["epoch"] if key else 0
        elif env["epoch"] == epoch + 1:
            nxt = open_envelope(sodium, env, "link", pk, sk, key)
            if nxt is None:
                raise VaultError(f"key change {epoch + 1} is not authentic; refusing it")
            epoch, key = env["epoch"], nxt
    return epoch, key


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))


def format_code(code: str) -> str:
    return "-".join(code[i:i + 4] for i in range(0, len(code), 4))


def normalize_code(text: str) -> str:
    t = re.sub(r"[\s-]", "", text.upper())
    return t.replace("O", "0").replace("I", "1").replace("L", "1")


def pair_secret(code: str) -> bytes:
    return derive(code.encode(), "pair-secret")


def pair_proof(secret: bytes, pk: bytes) -> str:
    return mac(derive(secret, "pair-proof"), pk)


def recovery_parts(sodium, code: str):
    seed = derive(code.encode(), "recovery")
    pk, sk = sodium.box_seed_keypair(derive(seed, "box"))
    return pk, sk, derive(seed, "pair")


# ---------------------------------------------------------------------------
# transport
# ---------------------------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # would forward the token elsewhere
        return None


def _tls_context(ca_file=None):
    if ca_file:
        return ssl.create_default_context(cafile=os.path.expanduser(ca_file))
    try:
        import truststore  # the OS certificate store; Python on macOS has none
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        return ssl.create_default_context()


class Api:
    def __init__(self, server: str, token: str, ca_file=None):
        u = urllib.parse.urlsplit(server)
        local = u.hostname in ("localhost", "127.0.0.1", "::1")
        if not u.hostname or u.scheme != "https" and not (u.scheme == "http" and local):
            raise VaultError("the server address must start with https://")
        self.base = f"{u.scheme}://{u.netloc}{u.path.rstrip('/')}/api/v1"
        self.token = token
        self.opener = urllib.request.build_opener(
            _NoRedirect, urllib.request.HTTPSHandler(context=_tls_context(ca_file)))

    def __call__(self, method: str, path: str, body=None):
        req = urllib.request.Request(
            self.base + path, method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self.token}", "User-Agent": "rustdesk-sync",
                     "Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=30) as r:
                raw = r.read(MAX_RESPONSE + 1)
                if r.length and len(raw) <= MAX_RESPONSE:
                    raise http.client.IncompleteRead(raw, r.length)
        except urllib.error.HTTPError as e:
            try:
                with e:
                    err = json.loads(e.read(65536))
                code, msg = err.get("error"), err.get("message")
            except (ValueError, AttributeError, OSError, http.client.HTTPException):
                code = msg = None
            if e.code == 409 and code in ("conflict", "epoch"):
                raise Conflict(msg) from None
            raise ApiError(e.code, code, msg) from None
        except (urllib.error.URLError, OSError) as e:
            raise VaultError(f"can't reach the server: {getattr(e, 'reason', e)}") from None
        except http.client.HTTPException:
            raise VaultError("the server's answer was cut off or garbled; trying again may help") from None
        if len(raw) > MAX_RESPONSE:
            raise VaultError("server response too large")
        try:
            return json.loads(raw)
        except ValueError:
            raise VaultError("the server sent something that isn't JSON; "
                             "check the address") from None


# ---------------------------------------------------------------------------
# backend
# ---------------------------------------------------------------------------

class ServerBackend:
    """Same list()/put() interface as rustdesk_sync.FileBackend."""

    def __init__(self, state_dir: str, log=print, ca_file=None, keychain=True):
        self.path = os.path.join(state_dir, "identity.json")
        self.log, self.ca_file = log, ca_file
        self.sodium = rdcore.load_sodium()
        self.keychain = keychain
        self._id = self._wrap = None  # _wrap: (keychain entry name, key)
        self.revs, self.bad = {}, set()
        self._told = set()
        self.pending = []  # names of PCs waiting for approval
        self.auto_rotate = True

    def note(self, event: str):
        """Keep our own record of who got the keys: the server's could be altered."""
        try:
            path = os.path.join(os.path.dirname(self.path), "history.log")
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as fh:
                fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {event}\n")
        except OSError as e:
            self.log(f"can't write {path}: {e}")

    # -- identity file (token, private key, sync key) -----------------------
    @property
    def id(self):
        if self._id is None:  # retried on each use: the keychain may be locked at first
            self._id = self._load()
        return self._id

    @id.setter
    def id(self, value):
        self._id = value

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as fh:
                d = json.load(fh)
        except FileNotFoundError:
            return None
        if "sealed" not in d:
            return d
        name, box = d["keychain"], unb64(d["sealed"])
        try:
            key = rdkeychain.get(name)
        except rdkeychain.Unavailable as e:
            raise VaultError(f"can't get this PC's key from the system keychain: {e}") from None
        if key is None:
            raise KeyMissing("this PC's key is no longer in the system keychain; run `connect` again")
        wrap = (name, bytes.fromhex(key))
        pt = self.sodium.aead_decrypt(box[NONCE:], self._aad(name), box[:NONCE], wrap[1])
        if pt is None:
            raise KeyMissing(f"{self.path} is damaged; run `connect` again")
        self._wrap = wrap
        return json.loads(pt)

    @staticmethod
    def _aad(name):
        return f"rustdesk-sync/v1/identity/{name}".encode()

    def protect(self):
        """Make the file match the keychain setting, e.g. one from version 0.1."""
        if self.id and self.keychain != bool(self._wrap):
            self.save()

    def _sealed(self) -> dict:
        """What to write to disk."""
        if not self.keychain:
            self._wrap = None
        elif not self._wrap:
            name, key = secrets.token_hex(16), secrets.token_bytes(32)
            try:
                rdkeychain.set(name, key.hex())
                self._wrap = (name, key)
            except rdkeychain.Unavailable as e:
                if "keychain" not in self._told:
                    self._told.add("keychain")
                    self.log(f"WARNING: no usable system keychain ({e}); this PC's token and keys "
                             f"are stored unencrypted in {self.path}")
        if not self._wrap:
            return self.id
        name, key = self._wrap
        nonce = secrets.token_bytes(NONCE)
        box = self.sodium.aead_encrypt(json.dumps(self.id).encode(), self._aad(name), nonce, key)
        return {"keychain": name, "sealed": b64(nonce + box)}

    def save(self):
        data = self._sealed()
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = f"{self.path}.tmp.{os.getpid()}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
        os.replace(tmp, self.path)

    @property
    def api(self) -> Api:
        if not self.id:
            raise NotConnected("this PC isn't connected; run `rustdesk-sync connect <server>`")
        return Api(self.id["server"], self.id["token"], self.ca_file)

    @property
    def keys(self):
        return unb64(self.id["pk"]), unb64(self.id["sk"])

    @property
    def key(self):
        return unb64(self.id["key"]) if self.id.get("key") else None

    def set_key(self, epoch: int, key: bytes):
        self.id.update(epoch=epoch, key=b64(key), code=None)
        self.save()

    # -- keys ---------------------------------------------------------------
    def refresh(self, rotate=True) -> dict:
        """Fetch the vault and bring our sync key up to date."""
        st = self.api("GET", "/state")
        if self.auto_rotate:  # not in a dry run
            self.protect()
        epoch = self.id.get("epoch") or 0
        if self.key and st["epoch"] < epoch:
            raise VaultError(
                "the server's data is older than this PC's key (restored backup?). "
                "Run `reset-vault` on the server, then `connect` each PC again")
        if not st["enrolled"]:
            if self.key:
                raise VaultError("this PC is no longer approved; run `connect` again")
            raise NotApproved("waiting for approval: on an approved PC, run "
                              f"`rustdesk-sync approve {format_code(self.id['code'])}`")
        pk, sk = self.keys
        secret = pair_secret(self.id["code"]) if self.id.get("code") else None
        new_epoch, key = open_chain(self.sodium, st["envelopes"], pk, sk, epoch, self.key, secret)
        if key is None:
            raise VaultError("the approval we received is not authentic; refusing it")
        if new_epoch != epoch or not self.key:
            self.set_key(new_epoch, key)
        if new_epoch != st["epoch"]:
            raise VaultError("the server has a newer key this PC wasn't given; run `connect` again")
        if st["rotate"] and rotate and self.auto_rotate:
            self.log("a PC or recovery key was revoked; changing the sync key")
            self.rotate(st)
            return self.refresh(rotate=False)
        self.pending = list(st["pending"])
        for name in st["pending"]:
            if name not in self._told:
                self._told.add(name)
                self.log(f"'{name}' is waiting for approval; run `rustdesk-sync approve` with its code")
        return st

    def _decrypt_all(self, st) -> dict:
        out, self.revs, self.bad = {}, {}, set()
        for r in st["records"]:
            rec = decrypt_record(self.sodium, self.key, r["epoch"], r["id"], r["blob"]) \
                if r["epoch"] == self.id["epoch"] else None
            if rec is None:
                self.bad.add(r["id"])
                self.log(f"WARNING: ignoring record {r['id'][:12]}…: not written by an approved PC")
                continue
            self.revs[r["id"]] = r["rev"]
            out[rec["peer_id"]] = rec
        return out

    def rotate(self, st) -> int:
        old, epoch = self.key, self.id["epoch"] + 1
        new = secrets.token_bytes(32)
        grants, dropped = [], []
        for m in self.api("GET", "/roster"):
            pk = unb64(m["public_key"])
            if len(pk) != 32 or not same(m["attest"], attest(old, m["id"], pk)):
                dropped.append(m["name"])
                continue
            grants.append({"machine_id": m["id"], "attest": attest(new, m["id"], pk),
                           "envelope": make_envelope(self.sodium, new, epoch, pk, "link", old)})
        records = []
        for rec in self._decrypt_all(st).values():
            rid, blob = encrypt_record(self.sodium, new, epoch, rec)
            records.append({"id": rid, "blob": blob})
        self.api("POST", "/rotate", {
            "epoch": epoch, "if_rev": st["rev"], "proof_hash": proof_hash(new),
            "grants": grants, "records": records})
        self.set_key(epoch, new)
        self.note(f"changed the sync key; {len(grants)} approved key holders, left out: {dropped}")
        for name in dropped:
            self.log(f"WARNING: '{name}' was never approved by one of your PCs; not given the new key")
        self.log(f"sync key changed; shared with {len(grants)} approved key holder(s)")
        return len(grants)

    # -- records ------------------------------------------------------------
    def list(self) -> dict:
        return self._decrypt_all(self.refresh())

    def unusable(self, peer_id: str) -> bool:
        return not valid_peer_id(peer_id) or record_id(self.key, peer_id) in self.bad

    def put(self, rec: dict) -> None:
        rid, blob = encrypt_record(self.sodium, self.key, self.id["epoch"], rec)
        res = self.api("PUT", f"/records/{rid}", {
            "base_rev": self.revs.get(rid, 0), "epoch": self.id["epoch"], "blob": blob})
        self.revs[rid] = res["rev"]


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def join(be: ServerBackend, server: str, token: str):
    """Register this PC. Returns (its name, 'first', 'waiting' or 'ready')."""
    server = server.rstrip("/")
    try:
        old = be.id if be.id and be.id["server"] == server else None
    except KeyMissing:
        old = None
    if old:
        ident = dict(old, token=token)
    else:
        pk, sk = be.sodium.box_keypair()
        ident = {"server": server, "token": token, "pk": b64(pk), "sk": b64(sk),
                 "epoch": 0, "key": None, "code": None}
    pk = unb64(ident["pk"])
    api = Api(server, token, be.ca_file)
    if not ident["key"] and not ident["code"]:
        ident["code"] = new_code()

    def enroll():
        proof = pair_proof(pair_secret(ident["code"]), pk) if ident["code"] else None
        return api("POST", "/enroll", {"public_key": b64(pk), "pair_proof": proof})

    me = enroll()
    if ident["key"] and not me["enrolled"]:
        # Approved once, but not any more: start pairing afresh.
        ident.update(key=None, epoch=0, code=new_code())
        me = enroll()
    be.id = ident
    if me["epoch"] == 0:
        key = secrets.token_bytes(32)
        api("POST", "/init", {
            "proof_hash": proof_hash(key), "attest": attest(key, me["machine_id"], pk),
            "envelope": make_envelope(be.sodium, key, 1, pk, "pair", pair_secret(ident["code"]))})
        be.set_key(1, key)
        be.note(f"created the sync key, as {me['name']!r} on {server}")
        return me["name"], "first"
    be.save()
    if not me["enrolled"]:
        return me["name"], "waiting"
    be.refresh()
    return me["name"], "ready"


def connect(be: ServerBackend, server: str, token: str, wait=True) -> int:
    name, state = join(be, server, token)
    if state == "first":
        print(f"connected as '{name}'. This is the first PC, so it created the sync key.")
        print("Next: run `rustdesk-sync recovery-key` and store the result somewhere safe.")
        return 0
    if state == "waiting":
        print(f"connected as '{name}'. To let this PC in, run this on an approved PC:\n")
        print(f"    {rdcore.command()} approve {format_code(be.id['code'])}\n")
        if not wait:
            return 0
        print("waiting… (Ctrl-C is fine; syncing starts once it's approved)", flush=True)
        try:
            while not be.api("GET", "/state")["enrolled"]:
                time.sleep(3)
        except KeyboardInterrupt:
            print()
            return 0
        be.refresh()
    print(f"'{name}' is approved and ready to sync.")
    return 0


def approve(be: ServerBackend, code: str) -> str:
    """Let the PC showing this code in. Returns its name."""
    be.refresh()
    code = normalize_code(code)
    if len(code) != CODE_LEN:
        raise VaultError(f"the code should have {CODE_LEN} characters")
    secret = pair_secret(code)
    for m in be.api("GET", "/pending"):
        pk = unb64(m["public_key"])
        if len(pk) == 32 and same(m["pair_proof"], pair_proof(secret, pk)):
            be.api("POST", "/grant", {
                "machine_id": m["id"], "attest": attest(be.key, m["id"], pk),
                "envelope": make_envelope(be.sodium, be.key, be.id["epoch"], pk, "pair", secret)})
            be.note(f"approved {m['name']!r}")
            return m["name"]
    raise VaultError("no waiting PC matches that code; check it, and that the new PC is "
                     "connected to the same server")


def cmd_approve(be: ServerBackend, args) -> int:
    name = approve(be, args.code or input("Code shown on the new PC: "))
    print(f"approved '{name}'")
    return 0


def create_recovery_key(be: ServerBackend) -> str:
    be.refresh()
    code = new_code() + new_code()
    pk, _sk, secret = recovery_parts(be.sodium, code)
    rid = secrets.token_hex(16)
    be.api("POST", "/recovery", {
        "id": rid, "public_key": b64(pk), "attest": attest(be.key, rid, pk),
        "envelope": make_envelope(be.sodium, be.key, be.id["epoch"], pk, "pair", secret)})
    be.note("created a recovery key; any earlier one stops working")
    return format_code(code)


def cmd_recovery_key(be: ServerBackend, args) -> int:
    code = create_recovery_key(be)
    print("Recovery key (shown once; any earlier one stops working):\n")
    print(f"    {code}\n")
    print("Store it offline. With a machine token, it can decrypt every synced login.")
    return 0


def recover(be: ServerBackend, code: str) -> None:
    """Let this PC in with the recovery key instead of another PC."""
    api = be.api
    if be.key:
        raise VaultError("this PC already has the sync key")
    pk, sk, secret = recovery_parts(be.sodium, normalize_code(code))
    r = api("GET", "/recovery")
    if not same(r["public_key"], b64(pk)):
        raise VaultError("that is not the current recovery key")
    epoch, key = open_chain(be.sodium, r["envelopes"], pk, sk, 0, None, secret)
    if key is None or epoch != r["epoch"]:
        raise VaultError("the recovery data on the server is incomplete or not authentic")
    my_pk = be.keys[0]
    api("POST", "/grant", {
        "machine_id": r["machine_id"], "attest": attest(key, r["machine_id"], my_pk),
        "proof": server_proof(key),
        "envelope": make_envelope(be.sodium, key, epoch, my_pk, "pair",
                                  pair_secret(be.id["code"]))})
    be.note("this PC got the sync key with the recovery key")
    be.refresh()


def cmd_recover(be: ServerBackend, args) -> int:
    import getpass
    be.api  # complain first if this PC isn't connected
    recover(be, os.environ.get("RUSTDESK_SYNC_RECOVERY_KEY") or getpass.getpass("Recovery key: "))
    print("recovered; this PC is approved. Revoke any lost PCs in the dashboard.")
    return 0


def cmd_rotate(be: ServerBackend, args) -> int:
    be.rotate(be.refresh())
    return 0
