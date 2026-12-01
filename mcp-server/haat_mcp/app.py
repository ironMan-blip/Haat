"""The MCP server's only link to the Haat app: its /api, called as the signed-in buyer, plus the token check.

The app owns everything (accounts, carts, prices, the words shown); this module passes calls through and turns
an app that is down, or that refuses a call, into one readable line for the model."""
import hashlib
import json
import os
import time
from collections import OrderedDict
from http.cookiejar import Cookie

import httpx2 as httpx  # the HTTP client the MCP SDK ships with
from mcp.server.auth.provider import AccessToken
from mcp.server.mcpserver.exceptions import ToolError

HAAT_URL = os.environ.get("HAAT_URL", "http://localhost:5174").rstrip("/")  # the site: it signs buyers in (OAuth issuer)
# Where this server calls the API: Django itself, not through the site's dev proxy, so "down" reads as down.
HAAT_API = os.environ.get("HAAT_API", "http://127.0.0.1:8000/api").rstrip("/")
API_ORIGIN = "/".join(HAAT_API.split("/")[:3])
MCP_URL = os.environ.get("MCP_RESOURCE_URL", "http://127.0.0.1:8100/mcp")  # must equal the backend's MCP_RESOURCE_URL
VERIFY_SECONDS = 60  # a revoked sign-in or a disabled account stops working within this long
DOWN = f"The Haat app is not reachable at {API_ORIGIN}. Start it and try again."
NO_CSRF = "The Haat app didn't hand out its CSRF cookie, so changes can't be sent. Try again later."
TRANSPORT = None  # tests put an httpx.MockTransport here


def new_client():
    # Django's CSRF check on cart and order changes wants the API's own origin.
    return httpx.AsyncClient(base_url=HAAT_API, timeout=10, transport=TRANSPORT,
                             headers={"Origin": API_ORIGIN, "Referer": f"{API_ORIGIN}/"})


def down(res):
    """Nothing answered, or only a proxy in front of the app did (Vite in dev, nginx in production)."""
    return res is None or res.status_code in (502, 503, 504)


def first_message(res):
    try:
        body = res.json()
    except ValueError:
        return None
    return body.get("message") if isinstance(body, dict) else None


# The cart lives in the app's session cookie, so each buyer keeps one cookie jar here, like a browser: in memory,
# and on disk (STATE, owner-only) so a restart or a dropped jar keeps the buyer's AI cart.
STATE = os.environ.get("HAAT_MCP_STATE", os.path.join(os.path.dirname(__file__), "..", ".state", "cookies.json"))
MAX_JARS = 1000  # in memory; past this, the least recently used buyer's jar goes (its cookies stay in STATE)
_jars: OrderedDict[str, list] = OrderedDict()  # jar key: [client, last used], least recently used first


def _live(cookies):
    now = time.time()
    return [c for c in cookies if not c["expires"] or c["expires"] > now]


def load_state():
    """Buyer id: their saved cookies, without the ones that expired (as the app's sessions did)."""
    try:
        with open(STATE) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: live for k, v in data.items() if isinstance(v, list) and (live := _live(v))}


_saved = load_state()


def remember(key, http):
    cookies = [{"name": c.name, "value": c.value, "domain": c.domain, "domain_specified": c.domain_specified,
                "path": c.path, "secure": c.secure, "expires": c.expires} for c in http.cookies.jar]
    if not cookies or _saved.get(key) == cookies:
        return
    _saved[key] = cookies
    for k in [k for k, v in _saved.items() if not _live(v)]:
        del _saved[k]
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    tmp = f"{STATE}.tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:  # session ids: owner only
        json.dump(_saved, f)
    os.replace(tmp, STATE)


def restore(http, cookies):
    for c in cookies:
        d = c["domain"]
        http.cookies.jar.set_cookie(Cookie(0, c["name"], c["value"], None, False, d, c["domain_specified"],
                                           d.startswith("."), c["path"], True, c["secure"], c["expires"], False,
                                           None, None, {}))


async def jar(key):
    now = time.monotonic()
    entry = _jars.pop(key, None)
    if entry is None:
        entry = [new_client(), now]
        restore(entry[0], _saved.get(key, []))
    entry[1] = now
    _jars[key] = entry
    while len(_jars) > MAX_JARS:
        old_key, (old, used) = next(iter(_jars.items()))
        if now - used < 60:  # may still be mid-request (timeout 10s); go over the cap for now
            break
        del _jars[old_key]
        await old.aclose()
    return entry[0]


async def call(token: AccessToken, method: str, path: str, **kwargs):
    """One API call as the token's buyer. Returns the JSON body; raises ToolError with the app's own message."""
    http = await jar(token.subject or token.token)  # a token left unchecked while the app was down keeps its own jar
    headers = {"Authorization": f"Bearer {token.token}"}
    if method != "GET":
        if "csrftoken" not in http.cookies:
            await call(token, "GET", "/cart/")  # the app hands out its CSRF cookie with the cart
        if "csrftoken" not in http.cookies:
            raise ToolError(NO_CSRF)
        headers["X-CSRFToken"] = http.cookies["csrftoken"]
    try:
        res = await http.request(method, path, headers=headers, **kwargs)
    except httpx.TransportError:
        res = None
    if down(res):
        raise ToolError(DOWN)
    if token.subject:  # a checked buyer; an unchecked token's jar is thrown away with it
        remember(token.subject, http)
    if res.is_error:
        if res.status_code == 401:
            verifier.forget(token.token)
        raise ToolError(first_message(res) or f"The Haat app had an error ({res.status_code}). Try again later.")
    return res.json() if res.content else None


class Verifier:
    """MCP's token check: asks the app who the token belongs to, then trusts the answer for VERIFY_SECONDS."""

    def __init__(self):
        self.seen: dict[str, tuple[AccessToken, float]] = {}

    def forget(self, token):
        self.seen.pop(hashlib.sha256(token.encode()).hexdigest(), None)

    async def verify_token(self, token: str) -> AccessToken | None:
        key, now = hashlib.sha256(token.encode()).hexdigest(), time.monotonic()
        if (hit := self.seen.get(key)) and now - hit[1] < VERIFY_SECONDS:
            return hit[0]
        try:
            async with new_client() as http:
                res = await http.get("/auth/me/", headers={"Authorization": f"Bearer {token}"})
        except httpx.TransportError:
            res = None
        if down(res) or res.status_code >= 500:
            # The app can't say now. Let the call through so the tool can tell the model the app is down:
            # every tool needs the app, so an unchecked token gets nothing from it.
            return AccessToken(token=token, client_id="", scopes=["shop"], resource=MCP_URL)
        if res.status_code != 200:
            self.forget(token)
            return None
        me = res.json()
        if "client_id" not in me:  # the site's own login token, not an AI app's
            return None
        # A token with no RFC 8707 resource was still issued by Haat to an app it registered: it is ours.
        resource = MCP_URL if MCP_URL in (me["resource"] or [MCP_URL]) else None
        found = AccessToken(token=token, client_id=me["client_id"], scopes=me["scopes"], expires_at=me["expires"],
                            resource=resource, subject=str(me["id"]))
        if len(self.seen) > 10_000:  # drop stale entries so the cache stays bounded
            self.seen = {k: v for k, v in self.seen.items() if now - v[1] < VERIFY_SECONDS}
        self.seen[key] = (found, now)
        return found


verifier = Verifier()
