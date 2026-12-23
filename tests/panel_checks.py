import copy
import io
import json
import os
import re
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from seat_client import SeatClient, SeatError
from seat_panel import CAPTURES, PanelService, make_handler


def fixture(relative):
    text = (CAPTURES / relative).read_text(encoding="utf-8")
    for block in re.findall(r"```json\s*\n(.*?)```", text, re.DOTALL):
        data = json.loads(block)
        if "data" in data:
            return data
    raise AssertionError("No response fixture")


def response(data):
    return io.BytesIO(json.dumps(data).encode("utf-8"))


class CaptureChecks(unittest.TestCase):
    def setUp(self):
        proxy_settings = patch("seat_client.getproxies", return_value={})
        proxy_settings.start()
        self.addCleanup(proxy_settings.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.profile_path = Path(self.directory.name) / "profile.json"
        self.service = PanelService(self.profile_path)
        self.index = fixture("index/01_home_index.md")
        self.layout = fixture("layout/01_212_lib_layout.md")
        self.layout["data"]["userAuth"]["reserve"]["reserve"] = None
        self.success = fixture("reserve/01_reserueSeat.md")

    def test_preview_uses_full_capture_without_school_requests(self):
        with patch("seat_client.urlopen", side_effect=AssertionError("Unexpected network")):
            bootstrap = self.service.bootstrap()
            self.assertIn(126500, [room["lib_id"] for room in bootstrap["rooms"]])
            layout = self.service.dispatch("/api/layout", {"lib_id": 126507, "source": "sample"})
        self.assertEqual(layout["source"], "sample")
        self.assertEqual(len(layout["seats"]), 400)
        self.assertEqual(layout["available"], 93)

    def test_profile_secrets_are_opt_in_and_never_echoed(self):
        body = {"profile": {"lib_id": 126507, "seat_name": "338", "seat_key": "15,18"},
                "cookie": "Authorization=example-secret"}
        self.service.save_profile(body)
        self.assertNotIn("cookie", self.service.load_profile())
        body["remember_cookie"] = True
        self.service.save_profile(body)
        self.assertTrue(self.service.bootstrap()["has_saved_cookie"])
        self.assertNotIn("example-secret", json.dumps(self.service.bootstrap()))
        if os.name == "nt":
            self.assertNotIn("example-secret", self.profile_path.read_text(encoding="utf-8"))
        reopened = PanelService(self.profile_path)
        with patch("seat_client.urlopen", side_effect=[response(self.index),
                   response(fixture("list/01_lib_list.md"))]) as requests:
            result = reopened.dispatch("/api/connect", {})
        self.assertEqual(result["user"]["school"], "东北农业大学")
        self.assertEqual(requests.call_args_list[0][0][0].get_header("Cookie"), body["cookie"])
        with patch("seat_client.urlopen", return_value=response({"errors": [{"code": 40001}]})):
            with self.assertRaises(SeatError) as expired:
                reopened.dispatch("/api/connect", {})
        self.assertEqual(expired.exception.status, 401)
        body["remember_cookie"] = False
        self.service.save_profile(body)
        self.assertNotIn("cookie", self.service.load_profile())
        self.assertFalse(self.service.bootstrap()["has_saved_cookie"])

    def test_existing_profile_is_readable_and_upgrades_on_save(self):
        self.profile_path.write_text('{"cookie":"test","lib_id":126500}', encoding="utf-8")
        self.assertEqual(self.service.client({}).cookie, "test")
        self.service.save_profile({"profile": {"lib_id": 126500}, "remember_cookie": True})
        self.assertEqual(self.service.client({}).cookie, "test")
        if os.name == "nt":
            self.assertIn("protected_cookie", self.service.load_profile())
            self.assertNotIn("cookie", self.service.load_profile())

    def test_real_capture_session_and_dynamic_room_list(self):
        with patch("seat_client.urlopen", side_effect=[response(self.index), response(fixture("list/01_lib_list.md"))]):
            result = self.service.dispatch("/api/connect", {"cookie": "Authorization=test"})
        self.assertEqual(result["user"]["school"], "东北农业大学")
        self.assertIn(126500, [room["lib_id"] for room in result["rooms"]])

    def test_saved_range_and_legacy_profiles(self):
        self.profile_path.write_text('{"lib_id": 126500}', encoding="utf-8")
        self.assertEqual(self.service.bootstrap()["profile"]["scope"], "all")
        self.service.save_profile({"profile": {"lib_id": 126500, "scope": "floor", "floor": "二楼"}})
        saved = self.service.bootstrap()["profile"]
        self.assertEqual((saved["scope"], saved["floor"]), ("floor", "二楼"))

    def test_closed_room_is_skipped_before_seat_iteration(self):
        closed = copy.deepcopy(self.layout)
        room = closed["data"]["userAuth"]["reserve"]["libs"][0]
        room.update(is_open=False, lib_layout=None)
        with patch("seat_client.urlopen", side_effect=[response(self.index), response(closed)]) as network:
            with self.assertRaisesRegex(SeatError, "未开放"):
                SeatClient("test").reserve(126500, "15,24")
        self.assertEqual(network.call_count, 2)

    def test_stale_or_occupied_seat_never_submits_mutation(self):
        occupied = copy.deepcopy(self.layout)
        for seat in occupied["data"]["userAuth"]["reserve"]["libs"][0]["lib_layout"]["seats"]:
            seat["seat_status"] = 3
        with patch("seat_client.urlopen", side_effect=[response(self.index), response(occupied)]) as network:
            with self.assertRaisesRegex(SeatError, "不可预约"):
                SeatClient("test").reserve(126500, "15,24")
        self.assertEqual(network.call_count, 2)

    def test_existing_reservation_prevents_any_mutation(self):
        occupied = copy.deepcopy(self.index)
        occupied["data"]["userAuth"]["reserve"]["reserve"] = {"lib_id": 126500}
        with patch("seat_client.urlopen", return_value=response(occupied)) as network:
            with self.assertRaisesRegex(SeatError, "已有预约"):
                SeatClient("test").reserve(126500, "15,24")
        self.assertEqual(network.call_count, 1)

    def test_mutation_matches_capture_and_confirms_exact_seat(self):
        confirmed = fixture("reserve/02_after_reserve_index.md")
        confirmed["data"]["userAuth"]["currentUser"] = self.index["data"]["userAuth"]["currentUser"]
        confirmed["data"]["userAuth"]["reserve"]["reserve"]["seat_key"] = "15,24"
        with patch("seat_client.urlopen", side_effect=[response(data) for data in
                   (self.index, self.layout, self.success, confirmed)]) as network:
            result = SeatClient("test").reserve(126500, "15,24")
        self.assertTrue(result["confirmed"])
        request = network.call_args_list[2][0][0]
        payload = json.loads(request.data)
        self.assertEqual(payload["operationName"], "reserueSeat")
        self.assertEqual(payload["variables"], {"libId": 126500, "seatKey": "15,24", "captcha": "", "captchaCode": ""})

    def test_confirmation_failure_does_not_repeat_mutation(self):
        with patch("seat_client.urlopen", side_effect=[response(self.index), response(self.layout),
                   response(self.success), URLError("offline")]) as network:
            result = SeatClient("test").reserve(126500, "15,24")
        self.assertTrue(result["submitted"])
        self.assertFalse(result["confirmed"])
        self.assertEqual(network.call_count, 4)

    def test_watch_any_seat_accepts_captured_confirmation_without_key(self):
        confirmed = fixture("reserve/02_after_reserve_index.md")
        confirmed["data"]["userAuth"]["currentUser"] = self.index["data"]["userAuth"]["currentUser"]
        captures = (self.index, self.layout, self.success, confirmed)
        with patch("seat_client.SeatClient.open_request", side_effect=[response(data) for data in captures]) as network:
            self.service.dispatch("/api/watch/start", {"lib_id": 126500, "cookie": "test"})
            self.assertTrue(self.service.reserve_lock.acquire(timeout=3))
            self.service.reserve_lock.release()
        result = self.service.dispatch("/api/watch/status", {})
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["seat_name"], "341")
        self.assertEqual(network.call_count, 4)

    def test_matching_number_never_overrides_conflicting_key(self):
        confirmed = fixture("reserve/02_after_reserve_index.md")
        confirmed["data"]["userAuth"]["currentUser"] = self.index["data"]["userAuth"]["currentUser"]
        confirmed["data"]["userAuth"]["reserve"]["reserve"]["seat_key"] = "7,26"
        captures = (self.index, self.layout, self.success, confirmed)
        with patch("seat_client.urlopen", side_effect=[response(data) for data in captures]):
            self.assertFalse(SeatClient("test").reserve(126500, "15,24")["confirmed"])

    def test_interrupted_mutation_is_not_automatically_retried(self):
        with patch("seat_client.urlopen", side_effect=[response(self.index), response(self.layout),
                   URLError("connection lost")]) as network:
            result = SeatClient("test").reserve(126500, "15,24")
        self.assertTrue(result["submitted"])
        self.assertFalse(result["confirmed"])
        self.assertEqual(network.call_count, 3)

    def test_graphql_failure_is_reported_instead_of_confirmed(self):
        failure = {"errors": [{"msg": "该座位已被预约", "code": 0}]}
        with patch("seat_client.urlopen", side_effect=[response(self.index), response(self.layout), response(failure)]):
            with self.assertRaisesRegex(SeatError, "已被预约"):
                SeatClient("test").reserve(126500, "15,24")

    def test_watch_waits_for_live_seat_and_stops_after_one_booking(self):
        occupied = copy.deepcopy(self.layout)
        for seat in occupied["data"]["userAuth"]["reserve"]["libs"][0]["lib_layout"]["seats"]:
            seat["seat_status"] = 3
        confirmed = fixture("reserve/02_after_reserve_index.md")
        confirmed["data"]["userAuth"]["currentUser"] = self.index["data"]["userAuth"]["currentUser"]
        confirmed["data"]["userAuth"]["reserve"]["reserve"]["seat_key"] = "15,24"
        captures = (self.index, occupied, self.layout, self.success, confirmed)
        body = {"lib_id": 126500, "seat_key": "15,24", "cookie": "test"}
        with patch("seat_panel.WATCH_INTERVAL", 0), patch("seat_client.SeatClient.open_request",
                side_effect=[response(data) for data in captures]) as network:
            self.assertTrue(self.service.dispatch("/api/watch/start", body)["active"])
            self.assertTrue(self.service.reserve_lock.acquire(timeout=3))
            self.service.reserve_lock.release()
        result = self.service.dispatch("/api/watch/status", {})
        self.assertFalse(result["active"])
        self.assertTrue(result["confirmed"], result)
        self.assertEqual(result["checks"], 2)
        self.assertEqual(result["room"]["lib_floor"], "二楼")
        operations = [json.loads(call[0][0].data)["operationName"] for call in network.call_args_list]
        self.assertEqual(operations.count("reserueSeat"), 1)

    def test_watch_stop_during_layout_prevents_booking(self):
        layout_started = threading.Event()
        release_layout = threading.Event()

        def network(request, timeout):
            operation = json.loads(request.data)["operationName"]
            if operation == "index":
                return response(self.index)
            self.assertEqual(operation, "libLayout")
            layout_started.set()
            release_layout.wait(3)
            return response(self.layout)

        body = {"lib_id": 126500, "cookie": "test"}
        with patch("seat_client.SeatClient.open_request", side_effect=network) as requests:
            self.service.dispatch("/api/watch/start", body)
            try:
                self.assertTrue(layout_started.wait(3))
                with self.assertRaisesRegex(SeatError, "正在运行"):
                    self.service.dispatch("/api/watch/start", body)
                self.service.dispatch("/api/watch/stop", {})
            finally:
                release_layout.set()
            self.assertTrue(self.service.reserve_lock.acquire(timeout=3))
            self.service.reserve_lock.release()
        self.assertEqual(requests.call_count, 2)
        self.assertFalse(self.service.dispatch("/api/watch/status", {})["active"])

    def run_range(self, settings, responses):
        with patch("seat_panel.WATCH_INTERVAL", 0), patch("seat_client.SeatClient.open_request",
                side_effect=[item if isinstance(item, Exception) else response(item)
                             for item in responses]) as requests:
            self.service.dispatch("/api/watch/start", dict(settings, cookie="test"))
            self.assertTrue(self.service.reserve_lock.acquire(timeout=3))
            self.service.reserve_lock.release()
        result = self.service.dispatch("/api/watch/status", {})
        return result, [json.loads(call[0][0].data) for call in requests.call_args_list]

    def test_watch_reuses_connection_and_closes_after_booking(self):
        rooms = fixture("list/01_lib_list.md")
        confirmed = fixture("reserve/02_after_reserve_index.md")
        confirmed["data"]["userAuth"]["currentUser"] = self.index["data"]["userAuth"]["currentUser"]
        captures = [self.index, rooms, self.layout, self.success, confirmed]
        replies = [response(data) for data in captures]
        for reply in replies:
            reply.status = 200
        with patch("seat_client.HTTPSConnection") as https:
            conn = https.return_value
            conn.getresponse.side_effect = replies
            self.service.dispatch("/api/watch/start", {"scope": "all", "cookie": "test"})
            self.assertTrue(self.service.reserve_lock.acquire(timeout=3))
            self.service.reserve_lock.release()
            self.assertTrue(self.service.update_watch()["confirmed"])
            self.assertEqual(https.call_count, 1)
            self.assertEqual(conn.request.call_count, 5)
            conn.close.assert_called_once()

    def test_windows_https_proxy_for_watch(self):
        with patch("seat_client.getproxies", return_value={"https": "https://localhost:9000"}), \
                patch("seat_client.proxy_bypass", return_value=False), patch("seat_client.HTTPSConnection") as https:
            client = SeatClient("test")
            client.start_session()
            https.assert_called_once_with("localhost", 9000, timeout=8)
            https.return_value.set_tunnel.assert_called_once_with("wechat.v2.traceint.com", 443)
            client.close()

    def test_floor_excludes_other_floors_and_uses_only_open_rooms(self):
        rooms = fixture("list/01_lib_list.md")
        confirmed = fixture("reserve/02_after_reserve_index.md")
        confirmed["data"]["userAuth"]["currentUser"] = self.index["data"]["userAuth"]["currentUser"]
        result, calls = self.run_range({"scope": "floor", "floor": "二楼"},
            [self.index, rooms, self.layout, self.success, confirmed])
        self.assertTrue(result["confirmed"], result)
        self.assertEqual(result["room_count"], 1)
        self.assertEqual([call["variables"]["libId"] for call in calls if "variables" in call],
                         [126500, 126500])

    def test_all_recovers_offline_and_race_until_success(self):
        rooms = fixture("list/01_lib_list.md")
        rooms["data"]["userAuth"]["reserve"]["libs"][0]["is_open"] = False
        failed = {"errors": [{"msg": "该座位已经被人预定了!(2)"}]}
        confirmed = fixture("reserve/02_after_reserve_index.md")
        confirmed["data"]["userAuth"]["currentUser"] = self.index["data"]["userAuth"]["currentUser"]
        result, calls = self.run_range({"scope": "all"},
            [self.index, URLError("offline"), rooms, self.layout, failed,
             rooms, self.layout, self.success, confirmed])
        self.assertTrue(result["confirmed"], result)
        self.assertEqual(result["room_count"], 12)
        self.assertEqual(result["open_count"], 10)
        self.assertEqual(result["checks"], 3)
        self.assertEqual([call["operationName"] for call in calls].count("reserueSeat"), 2)

    def test_wide_scope_does_not_widen_invalid_filters_or_retry_uncertain_booking(self):
        for settings in ({"scope": "floor"}, {"scope": "anything"}, {"scope": "all", "seat_key": "1,2"}):
            with self.assertRaises(SeatError):
                self.service.dispatch("/api/watch/start", dict(settings, cookie="test"))
        rooms = fixture("list/01_lib_list.md")
        result, calls = self.run_range({"scope": "all"},
            [self.index, rooms, self.layout, URLError("timeout")])
        self.assertFalse(result["confirmed"])
        self.assertEqual(len(calls), 4)

    def test_all_skips_closed_and_rotates_when_counts_stay_zero(self):
        rooms = fixture("list/01_lib_list.md")
        for room in rooms["data"]["userAuth"]["reserve"]["libs"]:
            if room["is_open"]:
                room["lib_rt"] = {"seats_has": 0}
            else:
                room["lib_rt"] = {"seats_has": 120}
        first = copy.deepcopy(self.layout)
        first["data"]["userAuth"]["reserve"]["libs"][0].update(lib_id=126493, lib_layout={"seats": []})
        with patch("seat_panel.LAYOUT_RECHECK_ROUNDS", 2):
            result, calls = self.run_range({"scope": "all"},
                [self.index, rooms, first, rooms, rooms, self.layout, self.success,
                 {"errors": [{"code": 40001}]}])
        self.assertTrue(result["submitted"], result)
        self.assertFalse(result["confirmed"])
        self.assertEqual([call["variables"]["libId"] for call in calls if "variables" in call],
                         [126493, 126500, 126500])

    def test_watch_checks_current_booking_in_layout_before_submission(self):
        for reservation in ({"lib_id": 126500}, None):
            layout = copy.deepcopy(self.layout)
            reserve = layout["data"]["userAuth"]["reserve"]
            if reservation:
                reserve["reserve"] = reservation
            else:
                del reserve["reserve"]
            result, calls = self.run_range({"scope": "room", "lib_id": 126500}, [self.index, layout])
            self.assertIn("error_status", result)
            self.assertEqual([call["operationName"] for call in calls], ["index", "libLayout"])
            self.assertIn("reserve { status lib_id", calls[-1]["query"])


class LocalHTTPChecks(unittest.TestCase):
    def test_local_bootstrap_and_preview_require_no_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            service = PanelService(Path(directory) / "profile.json")
            server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(service))
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            url = "http://127.0.0.1:%s" % server.server_port
            try:
                with urlopen(url + "/api/bootstrap", timeout=3) as result:
                    bootstrap = json.load(result)
                payload = json.dumps({"lib_id": 126507, "source": "sample"}).encode("utf-8")
                request = Request(url + "/api/layout", data=payload, headers={"Content-Type": "application/json"})
                with self.assertRaises(HTTPError) as rejected:
                    urlopen(request, timeout=3)
                self.assertEqual(rejected.exception.code, 403)
                rejected.exception.close()
                request.add_header("X-Seat-Token", bootstrap["csrf_token"])
                with urlopen(request, timeout=3) as result:
                    layout = json.load(result)
                self.assertEqual(len(layout["seats"]), 400)
                with urlopen(url, timeout=3) as result:
                    self.assertIn("留一席", result.read().decode("utf-8"))
            finally:
                server.shutdown()
                server.server_close()
                worker.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
