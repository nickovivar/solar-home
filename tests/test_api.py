import json
import unittest

from solar_monitor.api import MAX_ATTEMPTS, ApiError, Client, Unavailable, build_query, sha1


class FakeSocket:
    def settimeout(self, value):
        pass


class FakeResponse:
    def __init__(self, payload, status=200):
        self.status = status
        self._body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def read(self):
        return self._body


class FakeConnection:
    """Plays a script: exceptions fail the connect, anything else is a reply."""

    script = []
    opened = 0
    paths = []

    def __init__(self, host, timeout):
        self.sock = None

    def connect(self):
        if FakeConnection.script and isinstance(FakeConnection.script[0], Exception):
            raise FakeConnection.script.pop(0)
        FakeConnection.opened += 1
        self.sock = FakeSocket()

    def request(self, method, path):
        FakeConnection.paths.append(path)

    def getresponse(self):
        item = FakeConnection.script.pop(0)
        return item if isinstance(item, FakeResponse) else FakeResponse(item)

    def close(self):
        self.sock = None


LOGIN = {"err": 0, "dat": {"token": "TOK", "secret": "SEC", "expire": 100}}
DEVICES = {
    "err": 0,
    "dat": {"device": [{"sn": "S1", "pn": "P1", "devcode": 2376, "devaddr": 1, "devalias": "A"}]},
}


class ClientTest(unittest.TestCase):
    def setUp(self):
        FakeConnection.script, FakeConnection.opened, FakeConnection.paths = [], 0, []

    def client(self, **options):
        options.setdefault("clock", lambda: 1000.0)
        return Client(
            "me", "hunter2", "ck", connection_factory=FakeConnection, sleep=lambda s: None, **options
        )

    def test_signature_covers_salt_prefix_and_ordered_parameters(self):
        query = build_query("x", [("a", 1), ("b", 2)], "PRE", "T", "99999999")
        expected = sha1("99999999PRE&action=x&a=1&b=2")
        self.assertEqual(query, f"sign={expected}&salt=99999999&token=T&action=x&a=1&b=2")

    def test_login_reads_devices_on_one_connection_without_sending_the_password(self):
        FakeConnection.script = [LOGIN, DEVICES]
        session = self.client().login()
        self.assertEqual(session.expires_at, 1100.0)
        self.assertEqual([d.alias for d in session.devices], ["A"])
        self.assertEqual(FakeConnection.opened, 1)
        self.assertNotIn("hunter2", "".join(FakeConnection.paths))

    def test_connection_failures_are_retried(self):
        FakeConnection.script = [TimeoutError(), TimeoutError(), LOGIN, DEVICES]
        client = self.client()
        client.login()
        self.assertEqual(client.failed_attempts, 2)

    def test_invalid_json_and_server_errors_are_retried(self):
        FakeConnection.script = [FakeResponse(b"<html>"), FakeResponse({}, 502), LOGIN, DEVICES]
        client = self.client()
        client.login()
        self.assertEqual(client.failed_attempts, 2)

    def test_gives_up_after_the_attempt_limit(self):
        FakeConnection.script = [TimeoutError() for _ in range(MAX_ATTEMPTS)]
        with self.assertRaises(Unavailable):
            self.client().login()

    def test_stops_at_the_run_deadline(self):
        FakeConnection.script = [LOGIN]
        with self.assertRaises(Unavailable):
            self.client(deadline=999.0).login()
        self.assertEqual(FakeConnection.paths, [])

    def test_control_actions_are_refused_before_connecting(self):
        with self.assertRaises(ValueError):
            self.client()._call("ctrlDevice", [], "", None)
        self.assertEqual(FakeConnection.opened, 0)

    def test_battery_level_comes_from_the_live_view(self):
        FakeConnection.script = [LOGIN, DEVICES]
        client = self.client()
        session = client.login()
        status = [
            {"par": "battery_active_power", "val": "0.0000", "unit": "kW"},
            {"par": "bt_battery_capacity", "val": "64.0000", "unit": "%"},
        ]
        broken = [{"par": "bt_battery_capacity", "val": "-"}]
        FakeConnection.script = [
            {"err": 0, "dat": {"bt_status": status}},
            {"err": 0, "dat": {"bt_status": broken}},
            {"err": 0, "dat": {}},
        ]
        device = session.devices[0]
        self.assertEqual(client.battery_level(session, device), 64.0)
        self.assertIn("action=webQueryDeviceEnergyFlowEs", FakeConnection.paths[-1])
        self.assertIsNone(client.battery_level(session, device))
        self.assertIsNone(client.battery_level(session, device))

    def test_settings_are_read_one_by_one(self):
        FakeConnection.script = [LOGIN, DEVICES]
        client = self.client()
        session = client.login()
        FakeConnection.script = [
            {"err": 0, "dat": {"id": "bat_eybond_ctrl_71", "val": "44.0"}},
            {"err": 0, "dat": {"id": "bat_eybond_ctrl_73", "val": ""}},
        ]
        device = session.devices[0]
        self.assertEqual(client.setting(session, device, "bat_eybond_ctrl_71"), 44.0)
        self.assertIn("action=queryDeviceCtrlValue", FakeConnection.paths[-1])
        self.assertIn("id=bat_eybond_ctrl_71", FakeConnection.paths[-1])
        self.assertIsNone(client.setting(session, device, "bat_eybond_ctrl_73"))

    def test_no_record_is_an_empty_day_and_other_errors_surface(self):
        FakeConnection.script = [LOGIN, DEVICES]
        client = self.client()
        session = client.login()
        FakeConnection.script = [{"err": 12, "desc": "ERR_NO_RECORD"}]
        self.assertEqual(client.day(session, session.devices[0], "2026-01-01")["row"], [])
        FakeConnection.script = [{"err": 5, "desc": "ERR_OTHER"}]
        with self.assertRaises(ApiError) as caught:
            client.day(session, session.devices[0], "2026-01-01")
        self.assertNotIn("TOK", str(caught.exception))
