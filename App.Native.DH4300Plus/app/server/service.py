#!/usr/bin/env python3
"""JSON API business logic shared by api.cgi and the local debug endpoint."""
import hmac
import json
import os
import re
import secrets
import signal
import time
import urllib.parse
import uuid
from pathlib import Path

import dh4300 as hw
import settings as cfg

VERSION = "0.1.0"
APP_NAME = hw.APP_NAME
VAR_DIR = hw.VAR_DIR
PID_FILE = VAR_DIR / "run" / "daemon.pid"
HISTORY_FILE = VAR_DIR / "history.json"
HEALTH_FILE = VAR_DIR / "run" / "led_health.json"
POWER_NONCE_FILE = VAR_DIR / "run" / "power.no"
POWER_NONCE_TTL = 90
LED_KEYS = ("color", "effect", "brightness", "period", "enabled", "smart", "custom")


class ApiError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def clean_request_id(value):
    """Request ids are echoed into logs and JSON: keep them short and inert."""
    text = re.sub(r"[^A-Za-z0-9._-]", "", str(value or ""))[:48]
    return text or "req-" + uuid.uuid4().hex[:12]


def _power_nonce_issue():
    token = secrets.token_urlsafe(24)
    try:
        POWER_NONCE_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(POWER_NONCE_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("%d\n%s\n" % (int(time.time()) + POWER_NONCE_TTL, token))
    except OSError as exc:
        raise ApiError("无法生成电源确认令牌: %s" % exc, 500)
    return {"token": token, "expires_in": POWER_NONCE_TTL}


def _power_nonce_consume(token):
    """Single-use, 90 s nonce; consumed even on mismatch to stop replay."""
    try:
        stamp, stored = POWER_NONCE_FILE.read_text(encoding="utf-8").split("\n", 1)
        expires = int(stamp.strip())
    except (OSError, ValueError):
        raise ApiError("电源确认已失效，请重新确认")
    try:
        POWER_NONCE_FILE.unlink()
    except OSError:
        pass
    if time.time() > expires:
        raise ApiError("电源确认已超时，请重新确认")
    if not hmac.compare_digest(str(token or ""), stored.strip()):
        raise ApiError("电源确认令牌不匹配，请重新确认")


def _norm(path):
    path = "/" + (path or "").strip("/")
    if path.startswith("/api/"):
        path = path[4:]
    elif path == "/api":
        path = "/"
    return path


def _query(query):
    return {k: v[-1] for k, v in urllib.parse.parse_qs(query or "", keep_blank_values=True).items()}


def _body(body):
    if not body:
        return {}
    try:
        data = json.loads(body)
    except ValueError:
        # Accept application/x-www-form-urlencoded for curl-based debugging.
        if "=" not in body:
            raise ApiError("请求体不是合法 JSON")
        data = {k: v[-1] for k, v in urllib.parse.parse_qs(body, keep_blank_values=True).items()}
    if not isinstance(data, dict):
        raise ApiError("请求体必须是 JSON 对象")
    return data


def daemon_running():
    try:
        pid = int((PID_FILE.read_text(encoding="utf-8")).strip())
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def signal_reload():
    if daemon_running():
        try:
            os.kill(int(PID_FILE.read_text(encoding="utf-8").strip()), signal.SIGHUP)
            return True
        except (OSError, ValueError):
            pass
    return False


def read_history():
    try:
        return json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def read_health():
    """Latest default-profile health snapshot published by the daemon."""
    try:
        return json.loads(HEALTH_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"system": {"state": "normal"}, "network": {"state": "lan"},
                "disks": {}, "ts": 0}


def _led_patch(data):
    patch = {}
    if "led" in data:
        name = str(data["led"])
        if name not in cfg.DEFAULTS["leds"]:
            raise ApiError("未知灯位: %s" % name)
        item = {}
        for key in LED_KEYS:
            if key in data:
                item[key] = data[key]
        patch = {"leds": {name: item}}
    elif "leds" in data:
        patch = {"leds": data["leds"]}
    elif "scope" in data and str(data["scope"]) == "all":
        item = {k: data[k] for k in LED_KEYS if k in data}
        patch = {"leds": {name: dict(item) for name in cfg.DEFAULTS["leds"]}}
    else:
        raise ApiError("缺少 led 参数")
    # A per-lamp on/off switch overrides the legacy global force mode, so the
    # lamp really turns off instead of being forced back on by mode=on/off.
    # "smart" and "custom" both drive the lamps from the per-lamp flags, so an
    # edit there must keep the current context: collapsing "custom" back to
    # "smart" used to hide the whole custom editor after switching one lamp off.
    if any(k in v for v in patch["leds"].values() for k in ("enabled", "smart", "custom")):
        current = cfg.load()["mode"]["global"]
        patch["mode"] = {"global": current if current in ("smart", "custom") else "smart"}
    error = cfg.validate(patch)
    if error:
        raise ApiError(error)
    return patch


def _power_patch(data):
    allowed = ("rtc_enabled", "days", "wake_time", "shutdown_enabled",
               "shutdown_time")
    patch = {k: data[k] for k in allowed if k in data}
    if "days" in patch:
        days = patch["days"]
        if (not isinstance(days, list)
                or any(not isinstance(d, int) or isinstance(d, bool) or d < 0 or d > 6 for d in days)):
            raise ApiError("days 必须是 0..6 的整数数组")
    for key in ("wake_time", "shutdown_time"):
        if key in patch:
            value = str(patch[key])
            if not (len(value) == 5 and value[2] == ":" and value[:2].isdigit() and value[3:].isdigit()
                    and 0 <= int(value[:2]) <= 23 and 0 <= int(value[3:]) <= 59):
                raise ApiError("%s 格式应为 HH:MM" % key)
    for key in ("rtc_enabled", "shutdown_enabled"):
        if key in patch and not isinstance(patch[key], bool):
            raise ApiError("%s 必须是布尔值" % key)
    return {"power": patch}


def dispatch(method, path, query="", body="", request_id=""):
    """Return (http_status, json_serializable_dict)."""
    path = _norm(path)
    request_id = clean_request_id(request_id)
    q = _query(query)
    unsupported = not hw.model_supported()
    try:
        # Only /status stays available so the UI can explain why it is blocked.
        if unsupported and path not in ("/", "/status"):
            return 403, {"ok": False, "unsupported": True,
                         "error": hw.UNSUPPORTED_MESSAGE,
                         "model": hw.model_info(), "request_id": request_id}
        data = _body(body) if method in ("POST", "PUT", "PATCH") else {}
        cfg_data = cfg.load()

        # ---------------- read-only ----------------
        if method == "GET" and path == "/":
            return 200, {"ok": True, "app": APP_NAME, "version": VERSION, "api": "dh4300-plus/v1"}
        if method == "GET" and path == "/status":
            info = hw.model_info()
            return 200, {"ok": True, "version": VERSION, "model": info,
                         "daemon": "running" if daemon_running() else "stopped",
                         "mode": cfg_data["mode"]["global"], "fan_mode": cfg_data["fan"]["mode"],
                         "capabilities": info["capabilities"], "request_id": request_id}
        if method == "GET" and path == "/leds":
            # The UI polls /leds every 2 s. Publish just the fan RPM/PWM read
            # from hwmon so the airflow overlay can follow spin-up without a
            # second request. This never touches drivetemp or SMART.
            fan = hw.fan_status()
            return 200, {"ok": True, "settings": cfg_data["leds"], "activity": cfg_data["activity"],
                         "health": read_health(), "health_settings": cfg_data["health"],
                         "mode": cfg_data["mode"]["global"], "status": hw.leds_status(),
                         "fan": {"rpm": fan.get("rpm", 0), "pwm": fan.get("pwm", 0),
                                 "pwm_enable": fan.get("pwm_enable", 0)},
                         "capabilities": {"colors": ["off", "white", "red", "both"],
                                         "effects": ["default", "steady", "breathe", "blink",
                                                     "activity", "ata"],
                                         "rgb": False, "hardware_dimming": False,
                                         "software_pwm": True}}
        if method == "GET" and path == "/monitor":
            return 200, {"ok": True, "snapshot": hw.snapshot(), "history": read_history()[-180:]}
        if method == "GET" and path == "/fan":
            return 200, {"ok": True, "status": hw.fan_status(), "settings": cfg_data["fan"],
                         "capabilities": {"rpm": True, "pwm": True, "kernel_thermal": True,
                                          "min_pwm_start": hw.FAN_MIN_PWM,
                                          "modes": ["kernel", "fixed", "curve"]}}
        if method == "GET" and path == "/power":
            return 200, {"ok": True, "status": hw.power_status(), "settings": cfg_data["power"],
                         "capabilities": {"ac_recovery": False, "bios": False,
                                         "rtc_wake": True,
                                         "shutdown": True, "reboot": True}}
        if method == "GET" and path == "/mapping":
            return 200, {"ok": True, "mapping": hw.disk_mapping()}
        if method == "GET" and path == "/logs":
            return 200, {"ok": True, "content": hw.tail_logs(q.get("lines", "200"), q.get("level"))}
        if method == "GET" and path == "/diagnostics":
            content = hw.diagnostics()
            stamp = time.strftime("%Y%m%d-%H%M%S")
            return 200, {"ok": True, "filename": "dh4300plus-diagnostics-%s.txt" % stamp,
                         "size_bytes": len(content.encode("utf-8")), "content": content}
        if method == "GET" and path == "/about":
            return 200, {"ok": True, "appname": APP_NAME, "version": VERSION,
                         "display_name": "DH4300 Plus Control", "platform": "arm",
                         "stack": "Python 3 标准库 + 原生 HTML/CSS/JS",
                         "model": hw.model_info(), "capabilities": hw.BOARD["capabilities"]}

        # ---------------- mutations ----------------
        if method == "POST" and path == "/settings":
            error = cfg.validate(data)
            if error:
                raise ApiError(error)
            merged = cfg.update(data)
            signal_reload()
            hw.log("INFO", "settings.updated", "配置已更新", request_id=request_id)
            return 200, {"ok": True, "settings": merged}
        if method == "POST" and path == "/mode":
            mode = data.get("mode")
            if mode not in ("on", "off", "smart", "custom"):
                raise ApiError("mode 必须是 on/off/smart/custom")
            # Keep the per-lamp flags in sync: the UI derives the selected mode
            # from them, so a global switch must not leave stale smart/custom
            # flags behind (that used to show "智能" after clicking 关闭全部).
            preset = {"on": {"enabled": True, "smart": False, "custom": False},
                      "off": {"enabled": False, "smart": False, "custom": False},
                      "smart": {"enabled": True, "smart": True, "custom": False},
                      "custom": {"enabled": True, "smart": False, "custom": True}}[mode]
            cfg.update({"mode": {"global": mode},
                        "leds": {name: dict(preset) for name in cfg.DEFAULTS["leds"]}})
            signal_reload()
            hw.log("INFO", "mode.changed", "全局灯光模式已更新", mode=mode)
            return 200, {"ok": True, "mode": mode}
        if method == "POST" and path == "/leds":
            patch = _led_patch(data)
            # Smart mode is a locked profile: colour/effect/brightness/period
            # cannot be edited until the lamp is switched back to "on".
            current_leds = cfg.load()["leds"]
            for name, item in patch["leds"].items():
                if (current_leds.get(name, {}).get("smart")
                        and any(k in item for k in ("color", "effect", "brightness", "period"))
                        and item.get("smart") is not False):
                    raise ApiError("智能灯效下不可编辑灯光，请先切换到「自定义灯效」")
            cfg.update(patch)
            signal_reload()
            hw.log("INFO", "leds.updated", "灯光配置已更新", request_id=request_id)
            return 200, {"ok": True, "settings": cfg.load()["leds"]}
        if method == "POST" and path == "/leds/test":
            led = str(data.get("led", "white:power"))
            try:
                seconds = float(data.get("seconds", 2))
            except (TypeError, ValueError):
                raise ApiError("seconds 必须是数字")
            seconds = min(max(seconds, 0.5), 10)
            result = hw.led_test(led, seconds)
            hw.log("INFO", "led.test", "单灯测试", led=result["led"])
            return 200, {"ok": True, **result}
        if method == "POST" and path == "/activity":
            patch = {"activity": data}
            error = cfg.validate(patch)
            if error:
                raise ApiError(error)
            cfg.update(patch)
            signal_reload()
            return 200, {"ok": True, "activity": cfg.load()["activity"]}
        if method == "POST" and path == "/fan":
            patch = {"fan": data}
            error = cfg.validate(patch)
            if error:
                raise ApiError(error)
            cfg.update(patch)
            signal_reload()
            hw.log("INFO", "fan.settings", "风扇策略已更新", mode=data.get("mode", "-"))
            return 200, {"ok": True, "settings": cfg.load()["fan"]}
        if method == "POST" and path == "/fan/pwm":
            pwm = data.get("pwm")
            if not isinstance(pwm, int) or isinstance(pwm, bool) or not 0 <= pwm <= 255:
                raise ApiError("pwm 必须是 0..255 的整数")
            value = hw.fan_set_pwm(pwm)
            hw.log("INFO", "fan.pwm_direct", "直接写入 PWM", pwm=value)
            return 200, {"ok": True, "pwm": value, "status": hw.fan_status()}
        if method == "POST" and path == "/fan/restore":
            return 200, {"ok": True, "pwm": hw.fan_restore_kernel(), "status": hw.fan_status()}
        if method == "POST" and path == "/power":
            patch = _power_patch(data)
            merged = cfg.update(patch)
            power = merged["power"]
            result = {}
            if "rtc_enabled" in data or "days" in data or "wake_time" in data:
                if power.get("rtc_enabled"):
                    epoch = hw.next_wake_epoch(power.get("days", []), power.get("wake_time", "07:30"))
                    if epoch:
                        result["rtc"] = hw.rtc_set(epoch)
                else:
                    result["rtc"] = hw.rtc_clear()
            signal_reload()
            hw.log("INFO", "power.settings", "电源计划已更新", request_id=request_id)
            return 200, {"ok": True, "settings": power, "result": result}
        if method == "POST" and path == "/power/rtc/clear":
            return 200, {"ok": True, "rtc": hw.rtc_clear()}
        if method == "POST" and path == "/power/confirm":
            # Short-lived, single-use nonce: the UI asks for it right before
            # the confirmation dialog is accepted, so a blind cross-site POST
            # (or a stale tab) cannot power the NAS off.
            return 200, {"ok": True, **_power_nonce_issue()}
        if method == "POST" and path == "/power/action":
            action = str(data.get("action", ""))
            _power_nonce_consume(data.get("confirm"))
            result = hw.power_action(action)
            return 200, {"ok": True, **result}
        if method == "POST" and path == "/remap":
            mapping = hw.disk_mapping()
            hw.log("INFO", "mapping.remap", "盘位映射重新检测", disks=len(mapping))
            return 200, {"ok": True, "mapping": mapping}

        if path in ("/",) and method != "GET":
            raise ApiError("method not allowed", 405)
        raise ApiError("unknown endpoint: %s" % path, 404)
    except ApiError as exc:
        return exc.status, {"ok": False, "error": str(exc), "request_id": request_id}
    except hw.HWError as exc:
        hw.log("WARN", "api.hw_error", str(exc), path=path)
        return 400, {"ok": False, "error": str(exc), "request_id": request_id}
    except Exception as exc:
        hw.log("ERROR", "api.exception", "API 异常", path=path, error=type(exc).__name__, detail=str(exc)[:200])
        return 500, {"ok": False, "error": "internal error: %s: %s" % (type(exc).__name__, exc),
                     "request_id": request_id}
