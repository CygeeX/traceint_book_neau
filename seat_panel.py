"""Run the local NEAU seat panel: python seat_panel.py (Python 3.8+)."""

import argparse
import base64
import ctypes
import json
import os
import re
import secrets
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from seat_client import SCHOOL, SeatClient, SeatError, normalize_layout, normalize_room


ROOT = Path(__file__).resolve().parent
PROFILE_PATH = ROOT / ".local" / "seat-profile.json"
CAPTURES = ROOT / "resource" / "neau_json"
STATIC = {"/": ("index.html", "text/html; charset=utf-8"),
          "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}
DEFAULT_PROFILE = {"profile_name": "", "lib_id": 126507, "seat_name": "", "seat_key": "",
                   "scope": "all", "floor": ""}
WATCH_INTERVAL = 2
LAYOUT_RECHECK_ROUNDS = 10


class DataBlob(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("data", ctypes.c_void_p)]


def windows_protect(data, decrypt=False):
    """Use Windows DPAPI, scoped to the interactive Windows user."""
    buffer = ctypes.create_string_buffer(data)
    source = DataBlob(len(data), ctypes.addressof(buffer))
    target = DataBlob()
    crypt = ctypes.windll.crypt32
    transform = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    if not transform(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise SeatError("Windows 无法处理本机登录信息，请重新验证或取消记住登录。")
    try:
        return ctypes.string_at(target.data, target.length)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(target.data))


def saved_cookie(profile):
    if not profile.get("protected_cookie"):
        return profile.get("cookie", "")
    if os.name != "nt":
        raise SeatError("此登录信息需要在原 Windows 账户下使用。")
    try:
        encrypted = base64.b64decode(profile["protected_cookie"], validate=True)
        return windows_protect(encrypted, decrypt=True).decode("utf-8")
    except (TypeError, ValueError):
        raise SeatError("本机登录信息损坏，请重新验证。") from None


def read_capture(path):
    text = path.read_text(encoding="utf-8")
    for block in re.findall(r"```json\s*\n(.*?)```", text, re.DOTALL):
        data = json.loads(block)
        if "data" in data:
            return data["data"]["userAuth"]["reserve"]
    raise SeatError("没有找到对应的本地抓包样本。", 404)


class PanelService:
    def __init__(self, profile_path=PROFILE_PATH, client_factory=SeatClient):
        self.profile_path = profile_path
        self.client_factory = client_factory
        self.csrf_token = secrets.token_urlsafe(32)
        self.profile_lock = threading.Lock()
        self.reserve_lock = threading.Lock()
        self.watch_lock = threading.Lock()
        self.watch_stop = threading.Event()
        self.watch = {"active": False, "message": "尚未启动", "checks": 0}

    def update_watch(self, **fields):
        with self.watch_lock:
            self.watch.update(fields)
            return dict(self.watch)

    def start_watch(self, body):
        scope = body.get("scope", "room")
        if scope not in ("room", "floor", "all"):
            raise SeatError("请选择捡漏范围。")
        lib_id = self.lib_id(body) if scope == "room" else None
        floor = body.get("floor") if scope == "floor" else None
        if scope == "floor" and (not isinstance(floor, str) or not floor.strip() or len(floor) > 100):
            raise SeatError("请选择楼层。")
        seat_key = body.get("seat_key", "")
        if not isinstance(seat_key, str) or len(seat_key) > 100 or (scope != "room" and seat_key):
            raise SeatError("目标座位格式无效。")
        client = self.client(body)
        if not self.reserve_lock.acquire(blocking=False):
            raise SeatError("已有等待任务或预约请求正在运行。", 409)
        with self.watch_lock:
            self.watch_stop.clear()
            self.watch = {"id": secrets.token_hex(8), "active": True, "message": "正在验证学校账号…", "checks": 0,
                          "scope": scope, "floor": floor, "interval": WATCH_INTERVAL,
                          "lib_id": lib_id, "seat_key": seat_key}
            snapshot = dict(self.watch)
        worker = threading.Thread(target=self.run_watch, args=(client, snapshot), daemon=True)
        try:
            worker.start()
        except RuntimeError:
            self.update_watch(active=False, message="后台任务启动失败。")
            self.reserve_lock.release()
            raise
        return snapshot

    def scan_rooms(self, client, task, checks):
        rooms = client.rooms()
        if task["scope"] == "floor":
            rooms = [room for room in rooms if room["lib_floor"] == task["floor"]]
        if not rooms:
            raise SeatError("学校未返回所选范围内的房间，请重新同步。")
        opened = [room for room in rooms if room["is_open"] is True]
        self.update_watch(room_count=len(rooms), open_count=len(opened), checks=checks, room=None,
                          rooms=rooms, message="正在检查开放房间。")
        # Prefer advertised vacancies. Also check one layout in rotation when
        # the aggregate count is missing or stale.
        candidates = [room for room in opened if (room.get("seats_has") or 0) > 0]
        candidates.sort(key=lambda room: room["seats_has"], reverse=True)
        if opened and (checks - 1) % LAYOUT_RECHECK_ROUNDS == 0:
            fallback = opened[((checks - 1) // LAYOUT_RECHECK_ROUNDS) % len(opened)]
            if fallback not in candidates:
                candidates.append(fallback)
        for room in candidates:
            if self.watch_stop.is_set():
                return
            self.update_watch(room=room)
            layout = normalize_layout(client.room(room["lib_id"], check_reservation=True), "live")
            if task["scope"] == "floor" and layout["room"]["lib_floor"] != task["floor"]:
                continue
            if layout["room"]["is_open"] is True and layout["available"]:
                return layout

    def check_watch(self, client, task, checks):
        if task["scope"] == "room":
            layout = normalize_layout(client.room(task["lib_id"], check_reservation=True), "live")
            self.update_watch(room=layout["room"], checks=checks, room_count=1,
                              open_count=int(layout["room"]["is_open"] is True),
                              rooms=[dict(layout["room"], seats_has=layout["available"])])
        else:
            layout = self.scan_rooms(client, task, checks)
        if not layout or layout["room"]["is_open"] is not True:
            return
        seat_key = task["seat_key"]
        seats = layout["seats"]
        if seat_key:
            seats = [seat for seat in seats if seat["key"] == seat_key]
            if not seats:
                raise SeatError("目标座位已不在当前布局中，请重新同步后选择。")
        target = next((seat for seat in seats if seat["available"]), None)
        if not target or self.watch_stop.is_set():
            return
        room = layout["room"]
        self.update_watch(room=room, message="发现空座，正在提交预约。")
        if self.watch_stop.is_set():
            return
        result = client.submit(room["lib_id"], target, layout["seats"])
        return dict(result, seat_name=target["name"])

    def run_watch(self, client, task):
        checks = 0
        failures = 0
        verified = False
        previous_start = None
        try:
            client.start_session()
            while not self.watch_stop.is_set():
                started = time.monotonic()
                if previous_start is not None:
                    self.update_watch(round_seconds=round(started - previous_start, 2))
                previous_start = started
                delay = WATCH_INTERVAL
                try:
                    if not verified:
                        current = client.index()
                        if current["reservation"]:
                            self.update_watch(message="账号已有预约。", reservation=current["reservation"])
                            return
                        verified = True
                    if self.watch_stop.is_set():
                        break
                    checks += 1
                    result = self.check_watch(client, task, checks)
                    if result:
                        self.update_watch(**result)
                        return
                    failures = 0
                    self.update_watch(message="正在等待空座。", query_ms=round((time.monotonic() - started) * 1000))
                except SeatError as exc:
                    if exc.seat_taken:
                        self.update_watch(message="座位已被占用，继续等待。")
                    elif exc.retryable:
                        failures = min(failures + 1, 3)
                        delay = WATCH_INTERVAL * 5 * 2 ** (failures - 1)
                        self.update_watch(message="查询暂时失败，%s 秒后重试。" % delay)
                    else:
                        raise
                if delay == WATCH_INTERVAL and delay:
                    delay = max(0.1, delay - (time.monotonic() - started))
                self.watch_stop.wait(delay)
            self.update_watch(message="已停止等待。")
        except SeatError as exc:
            self.update_watch(message=str(exc), error_status=exc.status)
        except Exception:
            self.update_watch(message="学校接口处理失败，请核对后再启动。", error_status=500)
        finally:
            client.close()
            with self.watch_lock:
                self.watch["active"] = False
                self.reserve_lock.release()

    def load_profile(self):
        try:
            data = json.loads(self.profile_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def bootstrap(self):
        saved = self.load_profile()
        profile = {key: saved.get(key, value) for key, value in DEFAULT_PROFILE.items()}
        rooms = read_capture(CAPTURES / "list" / "01_lib_list.md")["libs"]
        return {"profile": profile, "has_saved_cookie": bool(saved.get("protected_cookie") or saved.get("cookie")),
                "protected_storage": os.name == "nt",
                "csrf_token": self.csrf_token, "school": SCHOOL, "source": "sample", "watch_interval": WATCH_INTERVAL,
                "rooms": [normalize_room(room) for room in rooms]}

    def client(self, body):
        cookie = body.get("cookie") or saved_cookie(self.load_profile())
        return self.client_factory(cookie)

    @staticmethod
    def lib_id(body):
        value = body.get("lib_id")
        if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
            raise SeatError("请选择有效的房间。")
        return value

    def save_profile(self, body):
        profile = body.get("profile")
        if not isinstance(profile, dict):
            raise SeatError("配置格式无效。")
        lib_id = self.lib_id(profile)
        if profile.get("scope", "all") not in ("all", "floor", "room"):
            raise SeatError("请选择捡漏范围。")
        for key in ("profile_name", "seat_name", "seat_key", "floor"):
            if not isinstance(profile.get(key, ""), str) or len(profile.get(key, "")) > 100:
                raise SeatError("配置字段过长或格式无效。")
        remember = body.get("remember_cookie") is True
        with self.profile_lock:
            saved = {key: profile.get(key, default) for key, default in DEFAULT_PROFILE.items()}
            saved["lib_id"] = lib_id
            if remember:
                cookie = SeatClient(body.get("cookie") or saved_cookie(self.load_profile())).cookie
                if os.name == "nt":
                    encrypted = windows_protect(cookie.encode("utf-8"))
                    saved["protected_cookie"] = base64.b64encode(encrypted).decode("ascii")
                else:
                    saved["cookie"] = cookie
            self.profile_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.profile_path.with_suffix(".tmp")
            try:
                with temporary.open("w", encoding="utf-8") as output:
                    json.dump(saved, output, ensure_ascii=False, indent=2)
                os.chmod(str(temporary), 0o600)
                os.replace(str(temporary), str(self.profile_path))
            except OSError:
                raise SeatError("本机配置保存失败，请检查目录写入权限。", 500) from None
        return {"saved": True, "has_saved_cookie": remember}

    def dispatch(self, path, body):
        if path == "/api/watch/start":
            return self.start_watch(body)
        if path == "/api/watch/stop":
            self.watch_stop.set()
            return self.update_watch()
        if path == "/api/watch/status":
            return self.update_watch()
        if path == "/api/profile":
            return self.save_profile(body)
        if path == "/api/connect":
            client = self.client(body)
            result = client.index()
            result["rooms"] = client.rooms()
            return result
        if path == "/api/layout":
            lib_id = self.lib_id(body)
            if body.get("source") == "sample":
                if lib_id == 126507:
                    data = json.loads((CAPTURES / "layout" / "01_325_lib_layout_full_response.json")
                                      .read_text(encoding="utf-8"))
                    room = data["data"]["userAuth"]["reserve"]["libs"][0]
                elif lib_id == 126500:
                    room = read_capture(CAPTURES / "layout" / "01_212_lib_layout.md")["libs"][0]
                else:
                    raise SeatError("这个房间没有本地座位样本，验证登录后可查询实时座位。", 404)
                return normalize_layout(room, "sample")
            return normalize_layout(self.client(body).room(lib_id), "live")
        if path == "/api/reserve":
            lib_id = self.lib_id(body)
            seat_key = body.get("seat_key")
            if not isinstance(seat_key, str) or not seat_key or len(seat_key) > 100:
                raise SeatError("请选择目标座位，座位 key 将从布局接口自动获取。")
            if not self.reserve_lock.acquire(blocking=False):
                raise SeatError("已有预约请求正在处理，请等待结果。", 409)
            try:
                return self.client(body).reserve(lib_id, seat_key)
            finally:
                self.reserve_lock.release()
        raise SeatError("接口不存在。", 404)


def make_handler(service):
    class PanelHandler(BaseHTTPRequestHandler):
        def log_message(self, format_string, *args):
            pass

        def send_body(self, status, content, content_type):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' https://www.neau.edu.cn; frame-ancestors 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(content)

        def send_json(self, status, data):
            self.send_body(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")

        def valid_host(self):
            port = self.server.server_port
            return self.headers.get("Host") in ("127.0.0.1:%s" % port, "localhost:%s" % port)

        def do_GET(self):
            if not self.valid_host():
                self.send_json(403, {"error": "仅允许本机访问。"})
                return
            try:
                if self.path == "/api/bootstrap":
                    self.send_json(200, service.bootstrap())
                elif self.path in STATIC:
                    filename, content_type = STATIC[self.path]
                    self.send_body(200, (ROOT / "seat_ui" / filename).read_bytes(), content_type)
                else:
                    self.send_json(404, {"error": "页面不存在。"})
            except (OSError, ValueError, KeyError, SeatError):
                self.send_json(500, {"error": "本地资源读取失败，请检查项目文件是否完整。"})

        def do_POST(self):
            port = self.server.server_port
            origin = self.headers.get("Origin")
            if (not self.valid_host()
                    or self.headers.get("X-Seat-Token") != service.csrf_token
                    or origin not in (None, "http://127.0.0.1:%s" % port, "http://localhost:%s" % port)):
                self.send_json(403, {"error": "页面会话已失效，请刷新本地页面。"})
                return
            if self.headers.get_content_type() != "application/json":
                self.send_json(415, {"error": "请求需要使用 JSON 格式。"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if length <= 0 or length > 65536:
                    raise SeatError("请求内容为空或过大。")
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if not isinstance(body, dict):
                    raise SeatError("请求内容需要是 JSON 对象。")
                self.send_json(200, service.dispatch(self.path, body))
            except SeatError as exc:
                self.send_json(exc.status, {"error": str(exc)})
            except (ValueError, UnicodeError):
                self.send_json(400, {"error": "JSON 格式不正确。"})
            except Exception:
                self.send_json(500, {"error": "本地处理失败，请重启面板后重试。"})

    return PanelHandler


def main():
    parser = argparse.ArgumentParser(description="东北农业大学座位预约本地面板")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(PanelService()))
    except OSError:
        parser.exit(1, "端口无法使用，可通过 --port 8766 指定其他端口。\n")
    url = "http://127.0.0.1:%s" % server.server_port
    print("NEAU seat panel: %s\nPress Ctrl+C to stop." % url)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
