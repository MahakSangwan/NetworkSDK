"""FortiOS REST API session: username/password login, logout (D55).

The only requests this transport sends besides allowlisted GETs:

- one login: `POST /api/v2/authentication` (since 6.4.2, required from
  7.6.3), or `POST /logincheck` (older FortiOS) when `auth="legacy"`, or in
  `auth="auto"` only when the v2 endpoint answers 404/405 (doesn't exist).
  A rejected login is never retried and never falls back: each failure may
  count towards admin lockout. With `accept_disclaimers` (default) the one v2
  login also carries `ack_pre_disclaimer` / `ack_post_disclaimer`: a
  disclaimer is accepted up front, never by a second attempt.
- one logout on close: `POST /logout`, the only request that carries the
  CSRF token. Reads never send it, so FortiOS would refuse a write even if
  one got past the allowlist.
"""

import logging
from pathlib import Path
from typing import ClassVar, Literal

import httpx

from netsdk.core import AuthenticationError, Credentials
from netsdk.core.transports.rest import RESTTransport, Verify, mask_cookie_name
from netsdk.fortinet.fortigate.endpoints import (
    LOGIN_LEGACY,
    LOGIN_V2,
    LOGOUT,
    READ_PARAMS,
    READ_PATHS,
    SESSION_REQUESTS,
)

log = logging.getLogger(__name__)

AuthMode = Literal["auto", "v2", "legacy"]
AuthMethod = Literal["v2", "legacy"]

_SESSION_COOKIE_PREFIXES = ("session_key_", "APSCOOKIE_")
_CSRF_COOKIE_PREFIXES = ("ccsrf_token_", "ccsrftoken")

#: v2 `status_message` values other than LOGIN_SUCCESS, explained.
_LOGIN_MESSAGES = {
    "LOGIN_FAILED": "username or password rejected",
    "LOGIN_LOCKED_OUT": (
        "the account is locked out after too many failed logins; "
        "wait for the lockout to expire before trying again"
    ),
    "LOGIN_TFA": "the account needs a two-factor token, which netsdk does not support",
    "LOGIN_CHANGE_PWD_NEEDED": "the account must change its password; netsdk never does that",
}
_DISCLAIMERS = {
    "LOGIN_ACCEPT_PRE_LOGIN_DISCLAIMER": "pre-login",
    "LOGIN_ACCEPT_POST_LOGIN_DISCLAIMER": "post-login",
}


class FortiGateRESTTransport(RESTTransport):
    """HTTPS session to a FortiGate's REST API with a session login."""

    session_requests: ClassVar[frozenset[tuple[str, str]]] = SESSION_REQUESTS
    read_paths: ClassVar[frozenset[str]] = READ_PATHS
    read_params: ClassVar[frozenset[str]] = READ_PARAMS

    def __init__(
        self,
        host: str,
        credentials: Credentials,
        *,
        session_log: Path,
        port: int = 443,
        timeout: float = 30.0,
        verify: Verify = True,
        auth: AuthMode = "auto",
        accept_disclaimers: bool = True,
        http_transport: httpx.BaseTransport | None = None,
    ) -> None:
        if auth not in ("auto", "v2", "legacy"):
            raise ValueError("auth must be 'auto', 'v2' or 'legacy'")
        if credentials.password is None:
            raise ValueError("FortiGate login needs a password")
        super().__init__(
            host,
            credentials,
            session_log=session_log,
            port=port,
            timeout=timeout,
            verify=verify,
            http_transport=http_transport,
        )
        self.auth = auth
        self.accept_disclaimers = accept_disclaimers
        #: How the current session logged in; None while closed.
        self.auth_method: AuthMethod | None = None

    def _login(self) -> None:
        if self.auth in ("auto", "v2"):
            response = self._send_login(LOGIN_V2)
            if self.auth == "auto" and response.status_code in (404, 405):
                log.info(
                    "%s: %s not available (HTTP %d); using %s",
                    self.host,
                    LOGIN_V2,
                    response.status_code,
                    LOGIN_LEGACY,
                )
            else:
                self._check_login(response, "v2")
                return
        self._check_login(self._send_login(LOGIN_LEGACY), "legacy")

    def _send_login(self, path: str) -> httpx.Response:
        assert self.credentials.password is not None
        username = self.credentials.username
        password = self.credentials.password.get_secret_value()
        if path == LOGIN_V2:
            body: dict[str, str | bool] = {"username": username, "password": password}
            if self.accept_disclaimers:
                body["ack_pre_disclaimer"] = True
                body["ack_post_disclaimer"] = True
            return self._request("POST", path, json=body, secret_body=True)
        return self._request(
            "POST", path, data={"username": username, "secretkey": password}, secret_body=True
        )

    def _check_login(self, response: httpx.Response, method: AuthMethod) -> None:
        problem, known = self._login_problem(response, method)
        if problem is None:
            self.auth_method = method
            names = ", ".join(sorted(mask_cookie_name(c.name) for c in self._cookies.jar))
            log.info("%s: logged in (%s), cookies: %s", self.host, method, names)
            return
        if self._cookie(_SESSION_COOKIE_PREFIXES) is not None:
            # A session may exist on the device; don't leave it behind.
            self._try_logout()
        hint = (
            ""
            if known or self.auth != "auto"
            else "; if this FortiOS is older than 6.4.2, try auth='legacy'"
        )
        raise AuthenticationError(f"{method} login failed: {problem}{hint}", host=self.host)

    def _login_problem(
        self, response: httpx.Response, method: AuthMethod
    ) -> tuple[str | None, bool]:
        """What went wrong, if anything, and whether FortiOS said what."""
        if response.status_code in (401, 403):
            return f"HTTP {response.status_code}", True
        if response.status_code != 200:
            return f"HTTP {response.status_code}", False
        if method == "v2":
            try:
                body = response.json()
            except ValueError:
                return "response is not JSON", False
            message = body.get("status_message") if isinstance(body, dict) else None
            if message in _DISCLAIMERS:
                kind = _DISCLAIMERS[message]
                if self.accept_disclaimers:
                    explained = f"the FortiGate did not take the {kind} disclaimer acceptance"
                else:
                    explained = (
                        f"the FortiGate shows a {kind} disclaimer; pass "
                        "accept_disclaimers=True if you may accept it"
                    )
                return f"{message}: {explained}", True
            if message in _LOGIN_MESSAGES:
                return f"{message}: {_LOGIN_MESSAGES[message]}", True
            if message != "LOGIN_SUCCESS":
                return f"status_message {message!r}", False
            for kind in ("pre", "post"):
                text = body.get(f"{kind}_login_disclaimer")
                if isinstance(text, str) and text:
                    log.info(
                        "%s: accepted the %s-login disclaimer (%d characters)",
                        self.host,
                        kind,
                        len(text),
                    )
        if self._cookie(_SESSION_COOKIE_PREFIXES) is None:
            return "no session cookie in the response", False
        return None, False

    def _logout(self) -> None:
        if self.auth_method is None:
            return
        try:
            self._try_logout(raise_errors=True)
        finally:
            self.auth_method = None

    def _try_logout(self, *, raise_errors: bool = False) -> None:
        token = self._cookie(_CSRF_COOKIE_PREFIXES)
        headers = {"X-CSRFTOKEN": token.strip('"')} if token else None
        try:
            response = self._request("POST", LOGOUT, headers=headers)
        except Exception:
            if raise_errors:
                raise
            log.warning("%s: logout after a failed login did not complete", self.host)
            return
        if response.status_code == 200:
            log.info("%s: logged out (HTTP 200)", self.host)
        else:
            log.warning("%s: logout returned HTTP %d", self.host, response.status_code)

    def _cookie(self, prefixes: tuple[str, ...]) -> str | None:
        for cookie in self._cookies.jar:
            if cookie.name.startswith(prefixes):
                return cookie.value
        return None
