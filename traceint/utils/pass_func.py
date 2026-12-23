import time
import traceback

import requests
import websocket
from ddddocr import DdddOcr

from traceint.utils.request import (
    Activity,
    get_SToken,
    get_captcha_code_website,
    get_captcha_image,
    get_para_and_headers,
    get_prereserve_libLayout,
    get_task_id,
    leak_pickup,
    post,
    save,
    verify_captcha,
)
from traceint.utils.utils import (
    get_lib_id,
    log,
    log_info,
    save_recognized_image,
    save_unrecognized_image,
)


def pass_captcha(cookie: str) -> str:
    """
    Verify captcha and return websocket url.
    """
    ocr = DdddOcr()

    captcha_code, captcha_website = get_captcha_code_website(cookie)
    image_byte = get_captcha_image(captcha_website)

    captcha = ocr.classification(image_byte)
    log_info(f"captcha result {captcha}")

    verify_result, ws_url = verify_captcha(cookie, captcha, captcha_code)
    while not verify_result:
        log_info(f"{captcha_code} captcha failed, retrying")
        save_unrecognized_image(image_byte, captcha_code, captcha_website)

        captcha_code, captcha_website = get_captcha_code_website(cookie)
        image_byte = get_captcha_image(captcha_website)
        captcha = ocr.classification(image_byte)
        log_info(f"captcha result {captcha}")
        verify_result, ws_url = verify_captcha(cookie, captcha, captcha_code)

    log_info(f"captcha verified: {captcha}")
    save_recognized_image(image_byte, captcha, captcha_code, captcha_website)
    return ws_url


def pass_queue(queue_url: str, ws_url: str, need_captcha: bool, need_queue: bool) -> websocket._core.WebSocket:
    """
    Wait queue when reserve flow requires it.
    """
    ws = None
    try:
        if need_captcha or need_queue:
            log("queue required, connecting websocket")
            log_info(f"websocket url {ws_url}")
            ws = websocket.create_connection(ws_url, timeout=30)
            log_info("websocket connected")
    except Exception:
        log_info(f"\n{traceback.format_exc()}")
        log_info("websocket connection failed")

    resp_queue = requests.get(queue_url)
    queue_num = int(resp_queue.content)
    log(f"queue ahead {queue_num}")
    while queue_num > 0:
        log_info(f"queue ahead {queue_num}")
        if queue_num > 100:
            time.sleep(2)
        resp_queue = requests.get(queue_url)
        queue_num = int(resp_queue.content)
    log_info(f"queue ahead {queue_num}")
    return ws


def pass_save(cookie: str, floor: int, often_seat: int, reverse: bool) -> str:
    """
    Pre-reserve a seat and return seat name on success.
    """
    lib_id = get_lib_id(floor)
    seats = get_prereserve_libLayout(cookie, lib_id)
    seats.sort(key=lambda s: abs(int(s["name"]) - often_seat), reverse=reverse)

    for seat in seats:
        if not seat["status"]:
            log_info(f"start save seat {seat['name']}")
            if save(cookie, seat["key"], lib_id):
                log_info(f"save success seat {seat['name']}")
                return seat["name"]
        else:
            log_info(f"seat {seat['name']} already occupied")
    return ""


def pass_reserve(cookie: str, often_floor: int, strict_mode: bool, reserve: bool) -> str:
    """
    Leak pickup main flow.

    `often_floor` and `strict_mode` are kept only for backward compatibility.
    """
    result = leak_pickup(cookie, reserve)
    if result:
        log_info(
            f"leak pickup success floor={result['floor']} "
            f"room={result['lib_name']} seat={result['seat_name']}"
        )
        return str(result["seat_name"])
    return ""


def pass_reserveCancle(cookie: str) -> bool:
    """
    Cancel current reserve.
    """
    para, headers = get_para_and_headers(Activity.reserveCancle, cookie)
    para["variables"]["sToken"] = get_SToken(cookie)
    resp = post(para, headers)
    try:
        resp = resp.json()
        if "error" not in resp:
            return True
        log_info("reserve cancel failed")
        log_info(_json=resp)
    except ValueError as value_exc:
        log_info("\n" + traceback.format_exc())
        log_info("pass_reserveCancle no json")
        log_info(resp.content)
        raise value_exc
    except KeyError as key_exc:
        log_info("\n" + traceback.format_exc())
        log_info("pass_reserveCancle missing response field")
        log_info(resp)
        raise key_exc
    except Exception as exc:
        log_info("\n" + traceback.format_exc())
        log_info("pass_reserveCancle unexpected error")
        raise exc
    return False


def pass_sign(cookie: str) -> bool:
    """
    Complete sign task.
    """
    para, headers = get_para_and_headers(Activity.done, cookie)
    para["variables"]["user_task_id"] = get_task_id(cookie)
    resp = post(para, headers)
    try:
        resp = resp.json()
        if "errors" in resp:
            log_info("errors found, cookie may be expired")
            log_info(_json=resp)
        return resp["data"]["userAuth"]["credit"]["done"]
    except ValueError as value_exc:
        log_info(f"\n{traceback.format_exc()}")
        log_info("pass_sign no json")
        log_info(resp.content)
        raise value_exc
    except KeyError as key_exc:
        log_info(f"\n{traceback.format_exc()}")
        log_info("pass_sign missing response field")
        log_info(_json=resp)
        raise key_exc
    except Exception as exc:
        log_info(f"\n{traceback.format_exc()}")
        log_info("pass_sign unexpected error")
        raise exc
