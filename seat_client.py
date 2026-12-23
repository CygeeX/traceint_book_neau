"""Small Python 3.8 client for the NEAU requests recorded in resource/neau_json."""

import json
from http.client import HTTPException, HTTPSConnection
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, getproxies, proxy_bypass, urlopen


ENDPOINT = "https://wechat.v2.traceint.com/index.php/graphql/"
SCHOOL = "东北农业大学"

INDEX_QUERY = """query index {
  userAuth {
    currentUser { user_id user_nick user_sch user_student_name }
    reserve {
      reserve { status lib_id lib_name lib_floor seat_key seat_name exp_date_str }
    }
  }
}"""
ROOMS_QUERY = """query list {
  userAuth {
    reserve {
      libs(libType: -1) {
        lib_id lib_floor is_open lib_name lib_type
        lib_rt { seats_total seats_used seats_booking seats_has open_time_str close_time_str }
      }
    }
  }
}"""
LAYOUT_QUERY = """query libLayout($libId: Int, $libType: Int) {
  userAuth {
    reserve {
      reserve { status lib_id lib_name lib_floor seat_key seat_name exp_date_str }
      libs(libType: $libType, libId: $libId) {
        lib_id is_open lib_floor lib_name lib_type
        lib_layout {
          seats_total seats_booking seats_used max_x max_y
          seats { x y key type name seat_status status }
        }
      }
    }
  }
}"""
RESERVE_QUERY = """mutation reserueSeat($libId: Int!, $seatKey: String!, $captchaCode: String, $captcha: String!) {
  userAuth {
    reserve {
      reserueSeat(libId: $libId, seatKey: $seatKey, captchaCode: $captchaCode, captcha: $captcha)
    }
  }
}"""


class SeatError(Exception):
    def __init__(self, message, status=400, uncertain=False, seat_taken=False, retryable=False):
        super().__init__(message)
        self.status = status
        self.uncertain = uncertain
        self.seat_taken = seat_taken
        self.retryable = retryable


def normalize_room(room):
    counts = room.get("lib_rt") or room.get("lib_layout") or {}
    return {
        "lib_id": room["lib_id"],
        "lib_name": room.get("lib_name", ""),
        "lib_floor": room.get("lib_floor", ""),
        "is_open": room.get("is_open"),
        "seats_total": counts.get("seats_total"),
        "seats_has": counts.get("seats_has"),
    }


def normalize_layout(room, source):
    layout = room.get("lib_layout") or {}
    seats = []
    for seat in layout.get("seats") or []:
        if seat.get("type") != 1 or seat.get("name") in (None, ""):
            continue
        seats.append({
            "name": str(seat["name"]),
            "key": seat.get("key"),
            "seat_status": seat.get("seat_status"),
            "available": seat.get("seat_status") == 1 and bool(seat.get("key")),
        })
    seats.sort(key=lambda seat: (not seat["name"].isdigit(),
                                 int(seat["name"]) if seat["name"].isdigit() else seat["name"]))
    return {
        "source": source,
        "room": normalize_room(room),
        "seats": seats,
        "total": layout.get("seats_total", len(seats)),
        "available": sum(1 for seat in seats if seat["available"]),
    }


class SeatClient:
    def __init__(self, cookie):
        if not isinstance(cookie, str) or not cookie.strip():
            raise SeatError("请先填写从学校预约页面获取的完整 Cookie。")
        if "\r" in cookie or "\n" in cookie:
            raise SeatError("Cookie 应为一行文本，请移除换行后重试。")
        self.cookie = cookie.strip()
        self.connection = None

    def start_session(self):
        """Reuse the same HTTPS connection for this single-threaded watcher."""
        endpoint = urlsplit(ENDPOINT)
        proxies = getproxies()
        proxy = proxies.get("https") or proxies.get("all")
        if proxy and not proxy_bypass(endpoint.hostname):
            parsed = urlsplit(proxy)
            if parsed.scheme not in ("http", "https") or parsed.username or not parsed.hostname:
                # Leave nonstandard and authenticated proxies to urllib.
                return
            # Windows also reports CONNECT proxies with an https:// prefix.
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            self.connection = HTTPSConnection(parsed.hostname, port, timeout=8)
            self.connection.set_tunnel(endpoint.hostname, endpoint.port or 443)
        else:
            self.connection = HTTPSConnection(endpoint.hostname, endpoint.port or 443, timeout=8)

    def close(self):
        if self.connection:
            self.connection.close()
            self.connection = None

    def open_request(self, request, timeout):
        if self.connection is None:
            return urlopen(request, timeout=timeout)
        try:
            self.connection.request("POST", request.selector, request.data, dict(request.header_items()))
            response = self.connection.getresponse()
            if response.status != 200:
                raise HTTPError(ENDPOINT, response.status, response.reason, response.headers, response)
            return response
        except (OSError, HTTPException):
            self.connection.close()
            raise

    def request(self, operation, query, variables=None):
        payload = {"operationName": operation, "query": query}
        if variables is not None:
            payload["variables"] = variables
        request = Request(ENDPOINT, data=json.dumps(payload).encode("utf-8"), headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": "https://web.traceint.com",
            "Referer": "https://web.traceint.com/",
            "app-version": "2.2.9",
            "User-Agent": "Mozilla/5.0 WindowsWechat NEAUSeatPanel/0.1",
            "Cookie": self.cookie,
        }, method="POST")
        try:
            with self.open_request(request, timeout=20) as response:
                result = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            exc.close()
            if exc.code in (401, 403):
                raise SeatError("登录状态已失效，请更新 Cookie。", 401) from None
            if exc.code == 429:
                raise SeatError("学校接口限制了请求频率，请稍后再启动。", 429) from None
            raise SeatError("学校接口返回 HTTP %s，请稍后再试。" % exc.code, 502,
                            retryable=exc.code >= 500 and operation != "reserueSeat",
                            uncertain=operation == "reserueSeat") from None
        except (URLError, TimeoutError, OSError, HTTPException):
            if self.connection:
                self.connection.close()
            raise SeatError("无法连接学校接口，请检查网络后重试。", 502,
                            retryable=operation != "reserueSeat",
                            uncertain=operation == "reserueSeat") from None
        except (ValueError, UnicodeError):
            raise SeatError("学校接口返回了无法解析的数据。", 502,
                            uncertain=operation == "reserueSeat") from None
        if not isinstance(result, dict):
            raise SeatError("学校接口响应格式异常。", 502,
                            uncertain=operation == "reserueSeat")
        if result.get("errors"):
            messages = []
            for error in result["errors"]:
                if isinstance(error, dict):
                    if str(error.get("code")) == "40001":
                        raise SeatError("学校接口未接受当前登录凭据（40001），请重新验证 Cookie。", 401)
                    message = error.get("msg") or error.get("message")
                    if isinstance(message, str):
                        messages.append(message[:200])
            raise SeatError("；".join(messages) or "接口返回错误，请检查登录状态或在学校页面处理验证。", 502,
                            seat_taken=operation == "reserueSeat" and len(messages) == 1
                            and any(t in messages[0] for t in (
                                "座位已被预约", "座位已被占用", "座位已被其他人",
                                "座位已经被人预定", "座位已经被人预约", "座位已经被人预订")))
        auth = (result.get("data") or {}).get("userAuth")
        if not isinstance(auth, dict):
            raise SeatError("未获取到登录信息，请更新 Cookie。", 401)
        return auth

    def index(self):
        auth = self.request("index", INDEX_QUERY)
        user = auth.get("currentUser")
        if not isinstance(user, dict) or not user.get("user_id"):
            raise SeatError("登录状态已失效，请更新 Cookie。", 401)
        if user.get("user_sch") != SCHOOL:
            raise SeatError("当前登录账号未确认为东北农业大学，请检查 Cookie。", 403)
        if not isinstance(auth.get("reserve"), dict) or "reserve" not in auth["reserve"]:
            raise SeatError("学校未返回当前预约状态，请重新同步。", 502)
        reservation = auth["reserve"]["reserve"]
        return {
            "user": {"name": user.get("user_student_name") or user.get("user_nick") or "已登录用户",
                     "school": user["user_sch"]},
            "reservation": reservation,
        }

    def rooms(self):
        auth = self.request("list", ROOMS_QUERY)
        rooms = (auth.get("reserve") or {}).get("libs")
        if not isinstance(rooms, list):
            raise SeatError("未能获取学校房间列表。", 502)
        return [normalize_room(room) for room in rooms]

    def room(self, lib_id, check_reservation=False):
        auth = self.request("libLayout", LAYOUT_QUERY, {"libId": lib_id})
        reserve = auth.get("reserve") or {}
        if check_reservation:
            if "reserve" not in reserve:
                raise SeatError("学校未返回当前预约状态，请重新同步。", 502)
            if reserve["reserve"]:
                raise SeatError("账号当前已有预约，请先在学校页面核对当前预约。", 409)
        rooms = reserve.get("libs") or []
        for room in rooms:
            if room.get("lib_id") == lib_id:
                return room
        raise SeatError("接口未返回该房间，请重新同步房间列表。", 404)

    def reserve(self, lib_id, seat_key, stopped=lambda: False):
        current = self.index()
        if current["reservation"]:
            raise SeatError("账号当前已有预约，请先在学校页面核对当前预约。", 409)
        room = self.room(lib_id)
        if room.get("is_open") is not True:
            raise SeatError("该房间当前未开放，未提交预约。", 409)
        # Always recheck the live layout; the browser's snapshot may be stale.
        seats = normalize_layout(room, "live")["seats"]
        target = next((seat for seat in seats if seat["key"] == seat_key and seat["available"]), None)
        if not target:
            raise SeatError("目标座位当前不可预约，请刷新座位列表。", 409, seat_taken=True)
        if stopped():
            raise SeatError("已停止等待。", 409)
        return self.submit(lib_id, target, seats)

    def submit(self, lib_id, target, seats):
        seat_key = target["key"]
        try:
            auth = self.request("reserueSeat", RESERVE_QUERY, {
                "libId": lib_id, "seatKey": seat_key, "captchaCode": "", "captcha": "",
            })
        except SeatError as exc:
            if not exc.uncertain:
                raise
            return {"submitted": True, "confirmed": False,
                    "message": "预约请求结果未确认，请先在学校页面核对；面板不会自动重试。"}
        accepted = (auth.get("reserve") or {}).get("reserueSeat")
        if accepted is False:
            raise SeatError("预约未成功，请刷新座位后重试。", 409)
        result = {"submitted": True, "confirmed": False,
                  "message": "暂未确认到预约记录，请在学校页面核对。"}
        try:
            reservation = self.index()["reservation"]
            result["reservation"] = reservation
            if reservation and reservation.get("lib_id") == lib_id:
                # Some NEAU index responses include only the displayed seat number.
                key = reservation.get("seat_key")
                matches = key == seat_key
                if not key:
                    name = str(reservation.get("seat_name", ""))
                    matches = name == target["name"] and sum(s["name"] == name for s in seats) == 1
                if matches:
                    result.update(confirmed=True, message="预约成功，已通过学校首页接口确认。")
        except SeatError:
            pass
        return result
