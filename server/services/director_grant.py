"""Private ChatGPT plan registration for this single-owner workbench."""

import base64
import fcntl
import hashlib
import json
import os
import secrets
import sys
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

import jwt

ROOT = Path.home() / ".config" / "chaishu-director"
GRANT = ROOT / "plan.json"
ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
SCOPE = "chatgpt.tokens.use.direct"
NAME = "Chaishu Director"


def save(path, value):
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=ROOT, delete=False) as out:
        json.dump(value, out)
    os.replace(out.name, path)


@contextmanager
def locked():
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (ROOT / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def exchange(fields):
    data = urlencode({**fields, "resource": RESOURCE}).encode()
    with urlopen(ISSUER + "/api/accounts/oauth/token", data, timeout=20) as response:
        return json.load(response)


def access():
    with locked():
        grant = json.loads(GRANT.read_text())
        if grant["expires_at"] < time.time() + 120:
            update = exchange(
                {
                    "grant_type": "refresh_token",
                    "client_id": grant["client_id"],
                    "refresh_token": grant["refresh_token"],
                }
            )
            grant.update(update)
            grant["expires_at"] = time.time() + update["expires_in"]
            save(GRANT, grant)
        if SCOPE not in grant["scope"].split():
            raise ValueError("missing grant")
        return grant["access_token"]


def pair():
    redirect_port = int(input())
    redirect = f"http://127.0.0.1:{redirect_port}/auth/callback"
    with locked():
        host = ROOT / "host.json"
        if not host.exists():
            save(host, "urn:uuid:" + str(uuid.uuid4()))
        host_id = json.loads(host.read_text())
        previous = json.loads(GRANT.read_text()) if GRANT.exists() else {}
    state, nonce, verifier = [secrets.token_urlsafe(48) for _ in range(3)]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    params = {
        "client_id": previous.get("client_id", "dynamic_agent_client"),
        "ext_agent_host_id": host_id,
        "response_type": "code",
        "redirect_uri": redirect,
        "resource": RESOURCE,
        "scope": "openid email profile offline_access resource.invoke " + SCOPE,
        "state": state,
        "nonce": nonce,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    }
    if not previous:
        params["agent_name_hint"] = NAME
    print(ISSUER + "/api/accounts/authorize?" + urlencode(params), flush=True)
    callback = json.loads(input())
    if not secrets.compare_digest(callback.get("state", ""), state) or callback.get("error"):
        raise ValueError("Authorization declined")
    client = callback.get("client_id") or previous.get("client_id")
    if not client or client == "dynamic_agent_client" or (previous and client != previous["client_id"]):
        raise ValueError("Invalid client")
    result = exchange(
        {
            "grant_type": "authorization_code",
            "code": callback["code"],
            "client_id": client,
            "redirect_uri": redirect,
            "code_verifier": verifier,
        }
    )
    with urlopen(ISSUER + "/.well-known/openid-configuration", timeout=15) as response:
        discovery = json.load(response)
    if discovery["issuer"] != ISSUER:
        raise ValueError("Unexpected issuer")
    key = jwt.PyJWKClient(discovery["jwks_uri"]).get_signing_key_from_jwt(result["id_token"])
    claims = jwt.decode(
        result["id_token"],
        key.key,
        algorithms=["RS256"],
        issuer=ISSUER,
        audience=client,
        options={"require": ["exp", "sub", "nonce"]},
    )
    if claims["nonce"] != nonce or (previous and claims["sub"] != previous["sub"]):
        raise ValueError("Identity mismatch")
    if SCOPE not in result["scope"].split() or not result.get("refresh_token") or not result.get("access_token"):
        raise ValueError("Plan usage permission required")
    with locked():
        save(
            GRANT,
            {**result, "sub": claims["sub"], "client_id": client, "expires_at": time.time() + result["expires_in"]},
        )


if __name__ == "__main__":
    try:
        pair()
    except Exception as error:
        sys.exit("连接未完成：" + type(error).__name__)
