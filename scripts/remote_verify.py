#!/usr/bin/env python3
"""Run on the NAS: end-to-end verification against the live sysfs + API."""
import glob
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

APP_DIR = os.environ.get("DH4300_APP_DIR", "/var/apps/App.Native.DH4300Plus")
BASE = "http://127.0.0.1:25089"
# The daemon only opens this loopback listener when a verification run asks for
# it (DH4300_LOCAL_API=1) and hands over the shared token.
TOKEN = os.environ.get("DH4300_API_TOKEN", "")
results = []
notes = {}


def cgi_post(path, body, host="nas.local", origin=None, site="same-origin", referer=None):
    """Drive the real gateway CGI exactly like the browser does.

    fnOS forwards /cgi/ThirdParty with ``Host: localhost`` and drops
    Sec-Fetch-Site, so the default arguments here are the gateway's own shape
    rather than a textbook same-origin request.
    """
    raw = body.encode("utf-8")
    env = dict(os.environ)
    env.update({
        "TRIM_APPDEST": APP_DIR, "TRIM_PKGVAR": APP_DIR + "/var",
        "REQUEST_METHOD": "POST", "PATH_INFO": path, "QUERY_STRING": "",
        "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": str(len(raw)),
        "HTTP_HOST": host, "HTTP_ORIGIN": origin or ("https://" + host),
        "HTTP_X_REQUEST_ID": "cgi-check",
    })
    for key in ("HTTP_SEC_FETCH_SITE", "HTTP_REFERER"):
        env.pop(key, None)
    if site:
        env["HTTP_SEC_FETCH_SITE"] = site
    if referer:
        env["HTTP_REFERER"] = referer
    proc = subprocess.run([sys.executable, APP_DIR + "/ui/api.cgi"], input=raw, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    out = proc.stdout.decode("utf-8", "replace")
    return out.split("\r\n", 1)[0], out


def api(path, method="GET", body=None, headers=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    sent = {"Content-Type": "application/json"}
    if TOKEN:
        sent["X-DH4300-Token"] = TOKEN
    sent.update(headers or {})
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=sent)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))
    except Exception as err:
        return 0, {"ok": False, "error": str(err)}


def sysread(path):
    try:
        with open(path, "r") as fh:
            return fh.read().strip()
    except OSError as exc:
        return "ERR:" + str(exc)


def check(name, condition, detail=""):
    results.append({"name": name, "pass": bool(condition), "detail": str(detail)[:400]})
    print(("PASS " if condition else "FAIL ") + name + "  " + str(detail)[:200], flush=True)


def led_brightness_values():
    out = {}
    for name in ("white:power", "red:power", "white:lan", "red:lan",
                 "white:disk-1", "red:disk-1", "white:disk-2", "red:disk-2",
                 "white:disk-3", "red:disk-3", "white:disk-4", "red:disk-4"):
        out[name] = sysread("/sys/class/leds/" + name + "/brightness")
    return out


def fan_pwm():
    for hwmon in glob.glob("/sys/class/hwmon/hwmon*"):
        if sysread(hwmon + "/name") == "pwmfan":
            return hwmon, sysread(hwmon + "/pwm1"), sysread(hwmon + "/fan1_input")
    return None, "missing", "missing"


# ------------------------------------------------------------ read-only API
code, status = api("/status")
check("GET /status", code == 200 and status.get("ok"), "code=%s model=%s" % (code, status.get("model", {}).get("model")))
model = status.get("model", {})
check("机型精确识别", model.get("supported") is True, model.get("compatible"))
check("root 权限", os.geteuid() == 0, "euid=%s" % os.geteuid())
notes["model"] = model

code, leds = api("/leds")
check("GET /leds", code == 200 and len(leds.get("status", {})) == 6, "groups=%s" % len(leds.get("status", {})))
check("GET /leds 附带风扇转速（送风联动）", code == 200 and isinstance(leds.get("fan"), dict)
      and isinstance(leds["fan"].get("rpm"), int), leds.get("fan"))
check("12 路 LED 硬件可用", all(v.get("available") for g in leds.get("status", {}).values() for v in (g.get("white"), g.get("red")) if v), "")
notes["leds"] = leds.get("status", {})

code, mon = api("/monitor")
snap = mon.get("snapshot", {})
check("GET /monitor", code == 200 and mon.get("ok"), "code=%s" % code)
check("SoC 温度 7 路", len(snap.get("soc", [])) == 7, [s.get("name") for s in snap.get("soc", [])])
MAPPING = snap.get("mapping", [])
PRESENT = [m["slot"] for m in MAPPING if m.get("present")]
EMPTY = [m["slot"] for m in MAPPING if not m.get("present")]
DEV_BY_SLOT = {m["slot"]: m.get("device") for m in MAPPING if m.get("present")}
check("硬盘温度与实际在位盘数一致",
      len(snap.get("disks", [])) == len(PRESENT) and len(PRESENT) > 0,
      [(d.get("device"), d.get("c")) for d in snap.get("disks", [])])
check("盘位映射 4 路、设备不重复、空位如实标注",
      len(MAPPING) == 4 and len(set(DEV_BY_SLOT.values())) == len(DEV_BY_SLOT)
      and all(m.get("device") == "-" for m in MAPPING if not m.get("present")),
      [(m.get("slot"), m.get("ata"), m.get("device"), m.get("present")) for m in MAPPING])
notes["temperatures"] = {"soc_c": snap.get("soc_c"), "disk_max_c": snap.get("disk_max_c"),
                         "disks": snap.get("disks", [])}
notes["mapping"] = MAPPING

code, fan = api("/fan")
check("GET /fan", code == 200 and fan.get("status", {}).get("available"), "code=%s" % code)
check("风扇转速回读通道", "rpm" in fan.get("status", {}), fan.get("status", {}).get("rpm"))
notes["fan_initial"] = fan.get("status", {})

code, power = api("/power")
check("GET /power", code == 200 and power.get("ok"), "code=%s" % code)
check("RTC wakealarm 可写", power.get("status", {}).get("rtc", {}).get("writable") is True,
      power.get("status", {}).get("rtc", {}))
check("来电自启如实标注不支持", power.get("status", {}).get("ac_recovery", {}).get("supported") is False, "")

code, diag = api("/diagnostics")
check("诊断包生成", code == 200 and "===== model =====" in diag.get("content", ""), "size=%s" % diag.get("size_bytes"))
code, logs = api("/logs?lines=20")
check("日志接口", code == 200 and logs.get("ok"), "lines=%s" % len(logs.get("content", "").splitlines()))

# ------------------------------------------------------------ LED writes
code, r = api("/mode", "POST", {"mode": "off"})
time.sleep(0.8)
off_values = led_brightness_values()
check("关闭全部：12 路灯熄灭", code == 200 and all(v == "0" for v in off_values.values()), off_values)
notes["led_off"] = off_values

code, r = api("/mode", "POST", {"mode": "on"})
time.sleep(0.8)
on_values = led_brightness_values()
check("开启全部：在位盘位白灯常亮、空位熄灭", code == 200 and
      all(on_values[k] == "1" for k in ("white:power", "white:lan")) and
      all(on_values["white:disk-%d" % n] == "1" for n in PRESENT) and
      all(on_values["white:disk-%d" % n] == "0" for n in EMPTY), on_values)
notes["led_on"] = on_values

code, r = api("/leds/test", "POST", {"led": "red:power", "seconds": 1})
check("单灯点亮测试", code == 200 and r.get("ok"), r)

code, r = api("/mode", "POST", {"mode": "smart"})
time.sleep(0.8)
triggers = {("white:disk-%d" % n): sysread("/sys/class/leds/white:disk-%d/trigger" % n) for n in range(1, 5)}
check("智能模式：盘位灯由应用驱动（trigger=none）",
      all("[none]" in triggers["white:disk-%d" % n] for n in range(1, 5)), triggers)
idle = {n: sysread("/sys/class/leds/white:disk-%d/brightness" % n) for n in range(1, 5)}
check("智能模式：空闲时在位盘位白灯常亮",
      all(idle[n] == "1" for n in PRESENT), idle)
check("智能模式：空盘位白灯保持熄灭",
      all(idle[n] == "0" for n in EMPTY), EMPTY)
red_values = {("red:disk-%d" % n): sysread("/sys/class/leds/red:disk-%d/brightness" % n) for n in range(1, 5)}
check("智能模式：红色告警灯保持熄灭", all(v == "0" for v in red_values.values()), red_values)
notes["led_smart_triggers"] = triggers
notes["led_idle"] = [idle[n] for n in range(1, 5)]

# ---------------------------------------------------- default LED profile
code, leds = api("/leds")
health = leds.get("health", {})
check("默认灯效配置：6 灯位开 + 默认", code == 200 and
      all(v.get("enabled") is True and v.get("effect") == "default"
          for v in leds.get("settings", {}).values()),
      {k: (v.get("enabled"), v.get("effect")) for k, v in leds.get("settings", {}).items()})
check("灯效能力包含「默认」", "default" in leds.get("capabilities", {}).get("effects", []),
      leds.get("capabilities", {}).get("effects"))
check("健康状态快照可用", all(k in health for k in ("system", "network", "disks")) and
      len(health.get("disks", {})) == 4,
      (health.get("system", {}).get("state"), health.get("network", {}).get("state"), len(health.get("disks", {}))))
disks_health = health.get("disks", {})
smart_map = {k: v.get("smart") for k, v in disks_health.items()}
check("SMART 状态含防唤醒语义且标签齐全",
      all(v in ("passed", "failed", "standby", "unknown") for v in smart_map.values()) and
      all(isinstance(v.get("smart_label"), str) and v["smart_label"] for v in disks_health.values()),
      smart_map)
notes["health"] = health
time.sleep(0.5)
normal = led_brightness_values()
check("默认灯效：系统正常 → 电源灯白常亮 / 红灭",
      normal["white:power"] == "1" and normal["red:power"] == "0", normal)
check("默认灯效：外网可达 → 网络灯白常亮 / 红灭",
      normal["white:lan"] == "1" and normal["red:lan"] == "0", normal)
check("默认灯效：在位盘位白常亮 / 红灭，空位全灭",
      all(normal["white:disk-%d" % n] == "1" and normal["red:disk-%d" % n] == "0"
          for n in PRESENT) and
      all(normal["white:disk-%d" % n] == "0" and normal["red:disk-%d" % n] == "0"
          for n in EMPTY), normal)

code, r = api("/leds", "POST", {"led": "power", "enabled": False})
time.sleep(0.6)
off_one = led_brightness_values()
check("单灯关闭：电源灯白红全灭、其余告警灯保持熄灭",
      code == 200 and off_one["white:power"] == "0" and off_one["red:power"] == "0" and
      all(off_one["red:disk-%d" % n] == "0" for n in range(1, 5)),
      (off_one["white:power"], off_one["red:power"]))
code, r = api("/leds", "POST", {"scope": "all", "enabled": False})
time.sleep(0.6)
off_all = led_brightness_values()
check("全部关闭：12 路全灭", code == 200 and all(v == "0" for v in off_all.values()), off_all)
code, r = api("/leds", "POST", {"scope": "all", "enabled": True})
time.sleep(0.8)
on_again = led_brightness_values()
check("全部开启：恢复默认灯效且空位不亮", code == 200 and on_again["white:power"] == "1" and
      all(on_again["white:disk-%d" % n] == "1" for n in PRESENT) and
      all(on_again["white:disk-%d" % n] == "0" for n in EMPTY) and
      all(on_again["red:disk-%d" % n] == "0" for n in range(1, 5)), on_again)

api("/leds", "POST", {"scope": "all", "enabled": True, "smart": False, "custom": True})
time.sleep(0.4)
code, r = api("/leds", "POST", {"led": "lan", "effect": "steady", "color": "red"})
time.sleep(0.8)
custom = led_brightness_values()
check("高级设置：自定义红常亮覆盖默认逻辑",
      code == 200 and custom["red:lan"] == "1" and custom["white:lan"] == "0",
      (custom["white:lan"], custom["red:lan"]))
code, r = api("/leds", "POST", {"led": "lan", "enabled": True, "effect": "default",
                                 "color": "white", "brightness": 100, "period": 0})
time.sleep(0.8)
back = led_brightness_values()
check("恢复默认灯效", code == 200 and back["white:lan"] == "1" and back["red:lan"] == "0",
      (back["white:lan"], back["red:lan"]))

code, r = api("/leds", "POST", {"led": "power", "brightness": 50})
time.sleep(0.4)
dim = set()
for _ in range(80):
    dim.add(sysread("/sys/class/leds/white:power/brightness"))
    time.sleep(0.005)
check("默认灯效：亮度 50% 生效（软件 PWM 亮/灭切换）",
      code == 200 and dim == {"0", "1"}, sorted(dim))
api("/leds", "POST", {"led": "power", "brightness": 100})
time.sleep(0.2)
code, r = api("/leds", "POST", {"led": "power", "period": 1.5})
code2, leds2 = api("/leds")
check("默认灯效：独立闪烁周期可保存并回读", code == 200 and
      leds2.get("settings", {}).get("power", {}).get("period") == 1.5,
      leds2.get("settings", {}).get("power", {}).get("period"))
api("/leds", "POST", {"led": "power", "period": 0})
time.sleep(0.2)

code, r = api("/leds", "POST", {"scope": "all", "enabled": True, "smart": True, "custom": False})
time.sleep(0.6)
code2, leds2 = api("/leds")
smart_vals = led_brightness_values()
check("切「智能」：全部锁定默认且在位盘位白灯常亮", code == 200 and
      all(v["smart"] is True for v in leds2["settings"].values()) and
      smart_vals["white:power"] == "1" and
      all(smart_vals["white:disk-%d" % n] == "1" for n in PRESENT) and
      all(smart_vals["white:disk-%d" % n] == "0" for n in EMPTY), smart_vals)
code3, r3 = api("/leds", "POST", {"led": "power", "color": "red"})
check("智能状态：API 拒绝编辑灯光", code3 == 400 and not r3.get("ok"),
      (code3, r3.get("error")))
code4, r4 = api("/leds", "POST", {"scope": "all", "enabled": True, "smart": False, "custom": True})
time.sleep(0.5)
code5, leds5 = api("/leds")
check("切「自定义」：全部解锁", code4 == 200 and
      all(v["smart"] is False and v["custom"] is True and v["enabled"] is True
          for v in leds5["settings"].values()))
code6, r6 = api("/leds", "POST", {"led": "lan", "color": "red", "effect": "steady"})
time.sleep(0.5)
check("「自定义」状态可编辑灯光", code6 == 200 and led_brightness_values()["red:lan"] == "1")
api("/leds", "POST", {"led": "lan", "effect": "default", "color": "white"})
time.sleep(0.4)

# Per-lamp off inside "custom" must not downgrade the global mode: otherwise
# the web editor disappears and that lamp can never be switched back on.
code, r = api("/mode", "POST", {"mode": "custom"})
time.sleep(0.4)
code2, r2 = api("/leds", "POST", {"led": "power", "enabled": False})
time.sleep(0.8)
code3, leds3 = api("/leds")
check("「自定义」下单灯关闭保留 custom 模式",
      code == 200 and code2 == 200 and leds3.get("mode") == "custom"
      and leds3["settings"]["power"]["enabled"] is False
      and led_brightness_values()["white:power"] == "0",
      (leds3.get("mode"), leds3["settings"]["power"]["enabled"]))
code4, r4 = api("/leds", "POST", {"led": "power", "enabled": True})
time.sleep(0.8)
code5, leds5 = api("/leds")
check("「自定义」下单灯可重新开启",
      code4 == 200 and leds5["settings"]["power"]["enabled"] is True
      and led_brightness_values()["white:power"] == "1"
      and leds5.get("mode") == "custom", leds5.get("mode"))

code, r = api("/leds", "POST", {"scope": "all", "enabled": True, "smart": False, "custom": False})
time.sleep(0.4)
code, r = api("/leds", "POST", {"led": "power", "color": "red", "brightness": 50})
time.sleep(0.6)
steady = led_brightness_values()
check("「开」：忽略自定义颜色与亮度，白灯恒亮 / 红灭",
      code == 200 and steady["white:power"] == "1" and steady["red:power"] == "0", steady)
code, r = api("/leds", "POST", {"scope": "all", "enabled": True, "smart": False, "custom": True,
                               "effect": "default", "color": "white", "brightness": 100, "period": 0})
code2, leds2 = api("/leds")
check("恢复到默认设置", code == 200 and all(
      v["effect"] == "default" and v["color"] == "white" and v["brightness"] == 100
      and v["period"] == 0 and v["custom"] is True for v in leds2["settings"].values()),
      leds2["settings"]["power"])

code, r = api("/activity", "POST", {"blink_hz": 3})
check("闪烁频率可保存", code == 200 and r.get("activity", {}).get("blink_hz") == 3, r.get("activity"))
api("/activity", "POST", {"blink_hz": 2})
time.sleep(0.5)

paths = ["/sys/class/leds/white:disk-%d/brightness" % n for n in range(1, 5)]
seen = [set() for _ in range(4)]
target_slot = PRESENT[-1] if PRESENT else 0
target_dev = DEV_BY_SLOT.get(target_slot)
stop_sampler = False


def sampler():
    fds = [open(p) for p in paths]
    while not stop_sampler:
        for i, fh in enumerate(fds):
            try:
                fh.seek(0)
                seen[i].add(fh.read(1))
            except OSError:
                pass
        time.sleep(0.005)


sampler_thread = threading.Thread(target=sampler)
sampler_thread.start()
if target_dev:
    subprocess.run(["dd", "if=/dev/%s" % target_dev, "of=/dev/null",
                    "bs=1M", "count=150", "iflag=direct"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
time.sleep(0.2)
stop_sampler = True
sampler_thread.join()
check("读写时盘位 %s 白灯明显闪烁（出现亮/灭切换）" % target_slot,
      bool(target_slot) and seen[target_slot - 1] == {"0", "1"}, seen)
notes["led_blink_states"] = [sorted(s) for s in seen]

# ------------------------------------------------------------ fan writes
hwmon, pwm0, rpm0 = fan_pwm()
code, r = api("/fan", "POST", {"mode": "fixed", "fixed_pwm": 90})
pwm_fixed, rpm_fixed = "missing", "missing"
for _ in range(12):
    time.sleep(0.5)
    hwmon, pwm_fixed, rpm_fixed = fan_pwm()
    if pwm_fixed == "90":
        break
check("固定 PWM 90 写入并稳定回读", code == 200 and pwm_fixed == "90",
      "pwm=%s rpm=%s" % (pwm_fixed, rpm_fixed))
gov_paused = sysread("/sys/class/thermal/thermal_zone0/mode")
check("用户态策略期间仅暂停 package thermal governor", gov_paused == "disabled", gov_paused)
notes["fan_fixed"] = {"pwm": pwm_fixed, "rpm": rpm_fixed, "hwmon": hwmon, "governor": gov_paused}

# Start threshold: 1..37 is a stall on this fan, so the daemon has to publish 0
# instead of a duty the hardware silently ignores.
code, r = api("/fan", "POST", {"mode": "fixed", "fixed_pwm": 20})
pwm_low, rpm_low = "missing", "missing"
for _ in range(12):
    time.sleep(0.5)
    _, pwm_low, rpm_low = fan_pwm()
    if pwm_low == "0":
        break
check("低于启动值 38：PWM 归零、风扇停转", code == 200 and pwm_low == "0",
      "pwm=%s rpm=%s" % (pwm_low, rpm_low))
notes["fan_below_start"] = {"pwm": pwm_low, "rpm": rpm_low}

code, r = api("/fan", "POST", {"mode": "fixed", "fixed_pwm": 38})
pwm_min, rpm_min = "missing", "missing"
for _ in range(14):
    time.sleep(0.5)
    _, pwm_min, rpm_min = fan_pwm()
    if pwm_min == "38":
        break
check("启动值 38 原样写入", code == 200 and pwm_min == "38",
      "pwm=%s rpm=%s" % (pwm_min, rpm_min))
notes["fan_min_start"] = {"pwm": pwm_min, "rpm": rpm_min}

# Flat curve at 120: independent of the current disk/SoC temperature, so this
# check cannot collide with the fixed-PWM value above (90 at 49 °C).
code, r = api("/fan", "POST", {"mode": "curve",
                               "curve": [[30, 120], [60, 120], [90, 120]],
                               "min_pwm": 72, "force_full_temp": 95})
pwm_curve, rpm_curve = "missing", "missing"
for _ in range(12):
    time.sleep(0.5)
    _, pwm_curve, rpm_curve = fan_pwm()
    if pwm_curve == "120":
        break
check("自定义曲线由守护进程写入", code == 200 and pwm_curve == "120",
      "pwm=%s rpm=%s" % (pwm_curve, rpm_curve))
notes["fan_curve"] = {"pwm": pwm_curve, "rpm": rpm_curve}

code, r = api("/fan", "POST", {"mode": "kernel"})
time.sleep(1.5)
code2, r2 = api("/fan/restore", "POST", {})
_, pwm_restored, rpm_restored = fan_pwm()
gov_restored = sysread("/sys/class/thermal/thermal_zone0/mode")
check("交还内核温控", code == 200 and code2 == 200 and pwm_restored != "120",
      "pwm=%s rpm=%s" % (pwm_restored, rpm_restored))
check("交还后 governor 恢复 enabled", gov_restored == "enabled", gov_restored)
notes["fan_restored"] = {"pwm": pwm_restored, "rpm": rpm_restored, "governor": gov_restored}

# ------------------------------------------------------------ power writes
code, r = api("/power", "POST", {"rtc_enabled": True, "days": [0, 1, 2, 3, 4], "wake_time": "07:30"})
time.sleep(0.5)
wake = sysread("/sys/class/rtc/rtc0/wakealarm")
check("RTC 定时开机写入并回读", code == 200 and r.get("ok") and wake.isdigit() and int(wake) > 0,
      "wakealarm=%s result=%s" % (wake, r.get("result")))
notes["rtc_set"] = wake

code, r = api("/power/rtc/clear", "POST", {})
wake_after = sysread("/sys/class/rtc/rtc0/wakealarm")
check("RTC 计划清除", code == 200 and (not wake_after or wake_after == "0"), "wakealarm=%r" % wake_after)

code, p = api("/power")
check("WOL 功能已移除", code == 200 and "wol" not in p.get("status", {})
      and "wol" not in p.get("capabilities", {}), list(p.get("status", {})))

code, r = api("/power/action", "POST", {"action": "shutdown"})
check("关机：无确认令牌被拒绝", code == 400 and not r.get("ok"), r.get("error"))

code, c = api("/power/confirm", "POST", {})
token = c.get("token", "")
check("电源确认：签发一次性令牌", code == 200 and bool(token) and 0 < c.get("expires_in", 0) <= 120,
      "ttl=%s" % c.get("expires_in"))

code, r = api("/power/action", "POST", {"action": "hibernate", "confirm": token})
check("电源确认：令牌有效但动作非法 → 拒绝且不执行",
      code == 400 and "不支持" in str(r.get("error")), r.get("error"))

code, r = api("/power/action", "POST", {"action": "hibernate", "confirm": token})
check("电源确认：令牌单次使用，重放被拒绝", code == 400 and not r.get("ok"), r.get("error"))

code, r = api("/power/action", "POST", {"action": "shutdown", "confirm": "confirm-power"})
check("旧的硬编码口令已失效", code == 400 and not r.get("ok"), r.get("error"))

code, r = api("/status", headers={"X-Request-ID": "id/../x y"})
check("请求 ID 被清洗，无法注入日志", code == 200 and r.get("request_id") == "id..xy",
      r.get("request_id"))

code, r = api("/status", headers={"X-DH4300-Token": "wrong"})
check("调试接口：错误令牌被拒绝（401）", code == 401, code)

code, r = api("/settings", "POST", {"leds": {}}, headers={"Content-Type": "text/plain"})
check("调试接口：非 JSON 请求体被拒绝（415）", code == 415, code)

# ------------------------------------------------------------ restore
# Gateway-level origin rules. The real request arrives with Host rewritten to
# localhost and no Sec-Fetch-Site at all, so that exact shape has to write
# successfully; a foreign Origin must still be refused.
NAS_HOST = os.environ.get("DH4300_TEST_HOST", "127.0.0.1")
status, out = cgi_post("/power/confirm", "{}", host="localhost",
                       origin="http://%s:5666" % NAS_HOST, site=None)
check("CGI：网关改写 Host=localhost、无 Sec-Fetch-Site 时写请求放行",
      status.startswith("Status: 200"), status + " " + out.split("\r\n\r\n")[-1][:120])
status, out = cgi_post("/power/confirm", "{}", host="localhost",
                       origin="http://%s:5666" % NAS_HOST, site="same-site")
check("CGI：页面在 :5666、Host 被改写时写请求放行", status.startswith("Status: 200"), status)
status, out = cgi_post("/power/confirm", "{}", host="localhost",
                       origin="https://evil.example", site=None)
check("CGI：Host 被改写也不放行外部源（403）", status.startswith("Status: 403"), status)
status, out = cgi_post("/power/confirm", "{}", host="nas.local",
                       origin="https://evil.example", site="cross-site")
check("CGI：跨站写请求仍被拒绝（403）", status.startswith("Status: 403"), status)
# 换 IP / 换端口后不需要改任何配置：判定只看 Origin 的形态，不看具体地址。
status, out = cgi_post("/power/confirm", "{}", host="localhost",
                       origin="http://192.0.2.10:8443", site=None)
check("CGI：换 NAS 的 IP 与端口后写请求仍放行", status.startswith("Status: 200"), status)
page_env = dict(os.environ)
page_env.update({"TRIM_APPDEST": APP_DIR, "TRIM_PKGVAR": APP_DIR + "/var",
                 "REQUEST_METHOD": "GET", "REQUEST_URI": "/index.cgi/"})
page = subprocess.run([sys.executable, APP_DIR + "/ui/index.cgi"], env=page_env,
                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                      timeout=60).stdout.decode("utf-8", "replace")
check("静态页：Referrer-Policy 为 same-origin", "Referrer-Policy: same-origin" in page,
      [ln for ln in page.splitlines() if ln.lower().startswith("referrer")])

api("/leds", "POST", {"scope": "all", "enabled": True, "smart": False, "custom": False,
                      "effect": "default", "color": "white", "brightness": 100, "period": 0})
api("/mode", "POST", {"mode": "smart"})
# Restore the full factory fan profile, not just the mode: the fixed-PWM and
# curve tests above write 90 / force_full 95, which would otherwise be left
# behind and shown the next time the user opens the fan page.
api("/fan", "POST", {"mode": "kernel", "fixed_pwm": 128, "min_pwm": 72,
                     "force_full_temp": 75, "release_temp": 70,
                     "curve": [[35, 0], [45, 72], [55, 117], [65, 162],
                               [75, 229], [85, 255]]})
api("/power", "POST", {"rtc_enabled": False})
time.sleep(0.5)
code, final = api("/status")
code, fdefault = api("/fan")
fs = fdefault.get("settings", {})
check("最终状态恢复默认", final.get("mode") == "smart" and final.get("fan_mode") == "kernel",
      "mode=%s fan_mode=%s daemon=%s" % (final.get("mode"), final.get("fan_mode"), final.get("daemon")))
check("最终风扇配置恢复出厂", fs.get("mode") == "kernel" and fs.get("fixed_pwm") == 128
      and fs.get("min_pwm") == 72 and fs.get("force_full_temp") == 75
      and fs.get("release_temp") == 70 and fs.get("curve") ==
      [[35, 0], [45, 72], [55, 117], [65, 162], [75, 229], [85, 255]],
      {k: fs.get(k) for k in ("mode", "fixed_pwm", "min_pwm", "force_full_temp", "release_temp")})

passed = sum(1 for x in results if x["pass"])
print("\nRESULT_JSON_START")
print(json.dumps({"passed": passed, "total": len(results), "results": results, "notes": notes},
                 ensure_ascii=False))
print("RESULT_JSON_END")
