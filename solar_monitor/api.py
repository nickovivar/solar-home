"""DessMonitor client restricted to read-only actions.

The service drops a large share of TCP connections. The client therefore fails
fast on connect, retries, and reuses one connection for every call in a run.
Errors never include the request URL because it carries the session token.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import random
import time
from dataclasses import asdict, dataclass

HOST = "api.dessmonitor.com"
PATH = "/public/"
CONNECT_TIMEOUT = 8
READ_TIMEOUT = 45
MAX_ATTEMPTS = 8

# Anything not listed here is refused before a connection is opened. The same
# API can shut an inverter down, so this list must only hold read actions.
READ_ONLY_ACTIONS = frozenset(
    {
        "authSource",
        "webQueryDeviceEs",
        "queryDeviceDataOneDay",
        "webQueryDeviceEnergyFlowEs",
        "queryDeviceCtrlValue",
    }
)

APP_PARAMS = (
    ("source", "1"),
    ("_app_client_", "android"),
    ("_app_id_", "com.demo.test"),
    ("_app_version_", "3.6.2.1"),
)


class ApiError(Exception):
    """The API answered with an error code."""

    def __init__(self, action: str, code, description):
        super().__init__(f"{action}: err={code} {description}")
        self.code = code
        self.description = description


class Unavailable(Exception):
    """The API could not be reached within the allowed attempts or time."""


@dataclass(frozen=True)
class Device:
    sn: str
    pn: str
    devcode: int
    devaddr: int
    alias: str


@dataclass(frozen=True)
class Session:
    token: str
    secret: str
    expires_at: float
    devices: tuple[Device, ...]

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Session":
        return cls(
            token=data["token"],
            secret=data["secret"],
            expires_at=float(data["expires_at"]),
            devices=tuple(Device(**item) for item in data["devices"]),
        )


def sha1(text: str) -> str:
    return hashlib.sha1(text.encode()).hexdigest()


def build_query(action: str, params, prefix: str, token: str | None, salt: str) -> str:
    """Return the signed query string. `prefix` is the secret part of the hash."""
    pairs = [("action", action), *params]
    body = "".join(f"&{key}={value}" for key, value in pairs)
    auth = f"&token={token}" if token else ""
    return f"sign={sha1(salt + prefix + body)}&salt={salt}{auth}{body}"


def device_params(device: Device) -> list:
    return [
        ("i18n", "en_US"),
        ("pn", device.pn),
        ("devcode", device.devcode),
        ("devaddr", device.devaddr),
        ("sn", device.sn),
    ]


class Client:
    def __init__(
        self,
        user: str,
        password: str,
        company_key: str,
        *,
        deadline: float | None = None,
        connection_factory=http.client.HTTPSConnection,
        sleep=time.sleep,
        clock=time.time,
    ):
        self._user = user
        self._password = password
        self._company_key = company_key
        self._deadline = deadline
        self._factory = connection_factory
        self._sleep = sleep
        self._clock = clock
        self._connection = None
        self.failed_attempts = 0

    def login(self) -> Session:
        params = [
            ("usr", self._user),
            ("company-key", self._company_key),
            *APP_PARAMS,
        ]
        data = self._call("authSource", params, sha1(self._password), None)
        token, secret = data["token"], data["secret"]
        expires_at = self._clock() + float(data["expire"])
        listing = self._call(
            "webQueryDeviceEs",
            [("page", 0), ("pagesize", 50), *APP_PARAMS],
            secret + token,
            token,
        )
        devices = tuple(
            Device(
                sn=item["sn"],
                pn=item["pn"],
                devcode=int(item["devcode"]),
                devaddr=int(item["devaddr"]),
                alias=item.get("devalias") or item["sn"],
            )
            for item in listing["device"]
        )
        return Session(token, secret, expires_at, devices)

    def day(self, session: Session, device: Device, day: str) -> dict:
        """Return the raw one-day payload, or an empty one when no data exists."""
        params = [*device_params(device), ("date", day), *APP_PARAMS]
        try:
            return self._call(
                "queryDeviceDataOneDay",
                params,
                session.secret + session.token,
                session.token,
            )
        except ApiError as error:
            if error.description == "ERR_NO_RECORD":
                return {"title": [], "row": []}
            raise

    def battery_level(self, session: Session, device: Device) -> float | None:
        """The charge level in percent that the portal's live view shows, if any."""
        data = self._call(
            "webQueryDeviceEnergyFlowEs",
            [*device_params(device), *APP_PARAMS],
            session.secret + session.token,
            session.token,
        )
        for item in data.get("bt_status") or []:
            if item.get("par") == "bt_battery_capacity":
                try:
                    level = float(item.get("val"))
                except (TypeError, ValueError):
                    return None
                return level if math.isfinite(level) and 0 <= level <= 100 else None
        return None

    def setting(self, session: Session, device: Device, field_id: str) -> float | None:
        """The current value of one inverter setting, read without changing it."""
        data = self._call(
            "queryDeviceCtrlValue",
            [*device_params(device), ("id", field_id), *APP_PARAMS],
            session.secret + session.token,
            session.token,
        )
        try:
            value = float(data.get("val"))
        except (TypeError, ValueError):
            return None
        return value if math.isfinite(value) else None

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def _call(self, action: str, params, prefix: str, token: str | None) -> dict:
        if action not in READ_ONLY_ACTIONS:
            raise ValueError(f"action not allowed: {action}")
        last = "no attempt made"
        for attempt in range(MAX_ATTEMPTS):
            if attempt:
                self._sleep(min(2 ** (attempt - 1), 8) + random.random())
            if self._deadline is not None and self._clock() >= self._deadline:
                raise Unavailable(f"{action}: run deadline reached, last error: {last}")
            salt = str(int(self._clock() * 1000))
            query = build_query(action, params, prefix, token, salt)
            try:
                payload = self._get(query)
            except (OSError, http.client.HTTPException, ValueError) as error:
                self.close()
                self.failed_attempts += 1
                last = type(error).__name__
                continue
            if payload.get("err") != 0:
                raise ApiError(action, payload.get("err"), payload.get("desc"))
            return payload.get("dat") or {}
        raise Unavailable(f"{action}: {MAX_ATTEMPTS} attempts failed, last error: {last}")

    def _get(self, query: str) -> dict:
        if self._connection is None:
            self._connection = self._factory(HOST, timeout=CONNECT_TIMEOUT)
        if self._connection.sock is None:
            self._connection.connect()
        self._connection.sock.settimeout(READ_TIMEOUT)
        self._connection.request("GET", f"{PATH}?{query}")
        response = self._connection.getresponse()
        body = response.read()
        if response.status != 200:
            raise http.client.HTTPException(f"status {response.status}")
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError("unexpected payload")
        return payload
