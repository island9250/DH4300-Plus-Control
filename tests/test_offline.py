#!/usr/bin/env python3
"""Offline unit test with a fake sysfs tree (no NAS access, no hardware writes)."""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVER = ROOT / "App.Native.DH4300Plus" / "app" / "server"
TMP = tempfile.mkdtemp(prefix="dh4300-mock-")
os.environ["DH4300_SYS_ROOT"] = TMP
os.environ["TRIM_PKGVAR"] = os.path.join(TMP, "var")
sys.path.insert(0, str(SERVER))


def put(rel, content):
    path = Path(TMP) / rel.lstrip("/").replace(":", "__")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


LED_NAMES = ["white:power", "red:power", "white:lan", "red:lan"] + \
            ["%s:disk-%d" % (c, n) for n in range(1, 5) for c in ("white", "red")]

put("/proc/device-tree/compatible", "ugreen,dh4300-plus\x00rockchip,rk3588\x00")
put("/proc/device-tree/model", "UGREEN DH4300 Plus\x00")
put("/proc/sys/kernel/osrelease", "6.1.0-trim")
put("/usr/trim/etc/version", "1.2.1000")
put("/proc/loadavg", "0.42 0.38 0.30 1/200 1000")
put("/proc/uptime", "86400.0 345600.0")
put("/proc/meminfo", "MemTotal:        8123392 kB\nMemAvailable:    6537216 kB\n")
put("/proc/diskstats", "   8       0 sda 100 0 2048 10 50 0 1024 5 0 0 0 0 0\n")
put("/proc/cpuinfo", "processor\t: 0\nmodel name\t: Rockchip RK3588\n")
put("/sys/class/net/enp1s0/statistics/rx_bytes", "1000000")
put("/sys/class/net/enp1s0/statistics/tx_bytes", "200000")
put("/sys/class/thermal/cooling_device0/cur_state", "0")
put("/sys/class/thermal/cooling_device0/max_state", "5")
put("/sys/class/thermal/cooling_device0/type", "pwm-fan")
for i, name in enumerate(["package-thermal", "bigcore0-thermal", "bigcore2-thermal", "littlecore-thermal",
                          "center-thermal", "gpu-thermal", "npu-thermal"]):
    put("/sys/class/thermal/thermal_zone%d/type" % i, name)
    put("/sys/class/thermal/thermal_zone%d/temp" % i, str(43000 + i * 100))
put("/sys/class/hwmon/hwmon7/name", "pwmfan")
put("/sys/class/hwmon/hwmon7/pwm1", "0")
put("/sys/class/hwmon/hwmon7/pwm1_enable", "1")
put("/sys/class/hwmon/hwmon7/fan1_input", "0")
for i, temp in enumerate([34000, 36000, 40000, 33000], start=9):
    put("/sys/class/hwmon/hwmon%d/name" % i, "drivetemp")
    put("/sys/class/hwmon/hwmon%d/temp1_input" % i, str(temp))
    put("/sys/class/hwmon/hwmon%d/device/model" % i, "MOCK DISK")
for n, dev in enumerate("abcd", start=1):
    put("/sys/block/sd%s/device/model" % dev, "MOCK DISK %d" % n)
    put("/sys/class/ata_port/ata%d/port_no" % n, str(n))
put("/sys/class/rtc/rtc0/name", "rtc-hym8563")
put("/sys/class/rtc/rtc0/wakealarm", "")
for name in LED_NAMES:
    put("/sys/class/leds/%s/brightness" % name, "0")
    put("/sys/class/leds/%s/max_brightness" % name, "1")
    put("/sys/class/leds/%s/trigger" % name, "none disk-activity heartbeat default-on [none] ata1 ata2 ata3 ata4 mmc0")

import dh4300 as hw
import service
import settings as cfg

# Mirror the board's bay -> ATA-port table in the fake sysfs tree.
# The real DH4300 Plus enumerates ports in reverse order of the bay numbers.
for slot, port in enumerate(hw.DISK_PORTS, start=1):
    dev = "sd" + chr(96 + slot)
    put("/sys/class/ata_port/%s/device/host0/target0:0:0/0:0:0:0/block/%s/.keep"
        % (port, dev), "")

# Kernel trigger files rewrite themselves with the active trigger in brackets.
_original_write = hw.write
TRIGGERS = "none disk-activity heartbeat default-on ata1 ata2 ata3 ata4 mmc0"


def mock_write(path, value):
    _original_write(path, value)
    if path.endswith("/trigger"):
        target = Path(TMP) / path.lstrip("/").replace(":", "__")
        target.write_text(" ".join(("[%s]" % value) if t == value else t for t in TRIGGERS.split()),
                          encoding="utf-8")


hw.write = mock_write
results = []


def check(label, condition, detail=""):
    results.append((label, bool(condition), detail))
    print(("PASS " if condition else "FAIL ") + label + ((" - " + str(detail)) if detail else ""))


info = hw.model_info()
check("model detection", info["supported"] and info["model_id"] == "ugreen,dh4300-plus", info["model"])
check("led whitelist 12", len(hw.LED_SYSFS) == 12)
status = hw.leds_status()
check("led groups 6", len(status) == 6, list(status))
check("led status shape", all("white" in v and "red" in v for v in status.values()))
hw.led_set_trigger("white:power", "default-on")
hw.led_set_brightness("red:power", 1)
check("led trigger readback", hw.led_current_trigger("white:power") == "default-on")
check("led brightness readback", hw.led_brightness("red:power") == 1)
try:
    hw.led_set_trigger("white:power", "not-a-trigger")
    check("invalid trigger rejected", False)
except hw.HWError:
    check("invalid trigger rejected", True)

fan = hw.fan_status()
check("fan hwmon discovered", fan["available"] and fan["hwmon"].endswith("hwmon7"), fan["hwmon"])
hw.fan_set_pwm(128)
check("fan pwm readback", hw.fan_status()["pwm"] == 128)
check("curve interpolation", hw.curve_pwm(50, [[35, 0], [45, 72], [55, 117], [65, 162], [75, 229], [85, 255]], 72) == 94,
      hw.curve_pwm(50, [[35, 0], [45, 72], [55, 117], [65, 162], [75, 229], [85, 255]], 72))
check("curve force full", hw.curve_pwm(80, [[35, 0], [85, 255]], 72, 75) == 255)

snap = hw.snapshot()
check("snapshot soc 7", len(snap["soc"]) == 7)
check("snapshot disks 4", len(snap["disks"]) == 4)
check("snapshot mapping 4", len(snap["mapping"]) == 4)
check("snapshot max temp", snap["max_c"] >= 43)
check("power rtc", hw.rtc_status()["rtc"] == "rtc-hym8563")
check("ac recovery unsupported", hw.power_status()["ac_recovery"]["supported"] is False)

mp = hw.disk_mapping()
check("盘位映射：按板级端口表反查且每盘位唯一",
      [m["ata"] for m in mp] == hw.DISK_PORTS
      and len({m["device"] for m in mp}) == 4
      and all(m["present"] for m in mp), [(m["slot"], m["ata"], m["device"]) for m in mp])

# Reproduce the reported setup: only bays 1 and 3 populated. The old fallback
# used to invent a disk for empty bays and list the same disk twice.
_real_ports = hw._ata_port_devices
hw._ata_port_devices = lambda: {"ata4": "sda", "ata2": "sdb"}
mp2 = hw.disk_mapping()
check("盘位映射：空位不填坑、同一设备不重复",
      [m["device"] for m in mp2] == ["sda", "-", "sdb", "-"]
      and [m["present"] for m in mp2] == [True, False, True, False],
      [(m["slot"], m["ata"], m["device"], m["present"]) for m in mp2])
check("盘位映射：111G 盘只出现在盘位 1",
      [m["slot"] for m in mp2 if m["device"] == "sda"] == [1])
hw._ata_port_devices = _real_ports

# Full model strings come from udev's database now: lsblk was a ~12 ms fork on
# every temperature probe, which showed up as idle CPU on the NAS.
put("/sys/block/sdz/dev", "8:99")
_udev_entry = put("/run/udev/data/b8:99",
                  "S:disk/by-id/ata-FAKE\nE:ID_MODEL=FAKE_MODEL_X\n"
                  "E:ID_MODEL_ENC=FAKE\\x20MODEL\\x20X\n")
check("磁盘型号：udev 数据库还原空格，不再是下划线",
      hw._udev_id_model("sdz") == "FAKE MODEL X", hw._udev_id_model("sdz"))
hw._DISK_MODEL_CACHE.clear()
first = hw._full_model("sdz", "FAKE MODEL")
_udev_entry.write_text("E:ID_MODEL_ENC=CHANGED\n", encoding="utf-8")
check("磁盘型号：第二次命中缓存，不再重读/重开子进程",
      first == "FAKE MODEL X" and hw._full_model("sdz", "FAKE MODEL") == "FAKE MODEL X", first)
check("磁盘型号：两份数据都取不到时返回空串，由调用方保留 sysfs 短值",
      hw._full_model("sdy", "SHORT MODEL") == "",
      repr(hw._full_model("sdy", "SHORT MODEL")))

code, data = service.dispatch("GET", "/api/status")
check("GET /status", code == 200 and data["ok"] and data["model"]["supported"], code)
code, data = service.dispatch("GET", "/api/monitor")
check("GET /monitor", code == 200 and data["ok"] and "snapshot" in data, code)
code, data = service.dispatch("GET", "/api/leds")
check("GET /leds", code == 200 and data["ok"] and len(data["status"]) == 6, code)
code, data = service.dispatch("GET", "/api/fan")
check("GET /fan", code == 200 and data["ok"] and data["status"]["available"], code)
code, data = service.dispatch("GET", "/api/mapping")
check("GET /mapping", code == 200 and len(data["mapping"]) == 4, code)
code, data = service.dispatch("GET", "/api/unknown")
check("unknown endpoint 404", code == 404, code)
code, data = service.dispatch("POST", "/api/settings", "", json.dumps({"mode": {"global": "bogus"}}))
check("invalid settings rejected", code == 400 and not data["ok"], code)
code, data = service.dispatch("POST", "/api/mode", "", json.dumps({"mode": "off"}))
check("POST /mode", code == 200 and cfg.load()["mode"]["global"] == "off", code)
code, data = service.dispatch("POST", "/api/leds", "", json.dumps({"led": "disk2", "color": "red", "effect": "blink"}))
check("POST /leds", code == 200 and cfg.load()["leds"]["disk2"]["color"] == "red", code)
code, data = service.dispatch("POST", "/api/fan/pwm", "", json.dumps({"pwm": 200}))
check("POST /fan/pwm", code == 200 and data["pwm"] == 200, code)
code, data = service.dispatch("POST", "/api/fan/pwm", "", json.dumps({"pwm": 999}))
check("invalid pwm rejected", code == 400, code)

# ------------------------------------------------ fan start threshold (PWM 38)
check("板级配置暴露风扇启动阈值", hw.FAN_MIN_PWM == 38, hw.FAN_MIN_PWM)
check("低于启动值的 PWM 一律归零",
      [hw.fan_floor(v) for v in (0, 1, 20, 37)] == [0, 0, 0, 0],
      [hw.fan_floor(v) for v in (0, 1, 20, 37)])
check("达到启动值的 PWM 原样下发",
      [hw.fan_floor(v) for v in (38, 128, 255)] == [38, 128, 255])
code, data = service.dispatch("POST", "/api/fan/pwm", "", json.dumps({"pwm": 20}))
check("/fan/pwm 20 实际写 0", code == 200 and data["pwm"] == 0
      and data["status"]["pwm"] == 0, data.get("pwm"))
code, data = service.dispatch("POST", "/api/fan/pwm", "", json.dumps({"pwm": 38}))
check("/fan/pwm 38 正常写入", code == 200 and data["pwm"] == 38, data.get("pwm"))
code, data = service.dispatch("GET", "/api/fan")
check("/fan 上报启动阈值供前端使用",
      data.get("capabilities", {}).get("min_pwm_start") == 38)
check("曲线插值低于启动值同样归零",
      hw.fan_floor(hw.curve_pwm(40, [[30, 20], [60, 20], [90, 20]], 0, 95)) == 0)
code, data = service.dispatch("POST", "/api/power/action", "", json.dumps({"action": "shutdown"}))
check("power action requires token", code == 400, code)

# ------------------------------------------------- power nonce (CSRF guard)
code, data = service.dispatch("POST", "/api/power/confirm", "", "")
nonce = data.get("token", "")
check("电源确认：签发一次性令牌",
      code == 200 and len(nonce) > 20 and data.get("expires_in") == service.POWER_NONCE_TTL,
      data.get("expires_in"))
code, data = service.dispatch("POST", "/api/power/action", "",
                              json.dumps({"action": "hibernate", "confirm": nonce}))
check("电源确认：动作非法被拒绝（不会执行 systemctl）",
      code == 400 and "不支持" in data.get("error", ""), data.get("error"))
code, data = service.dispatch("POST", "/api/power/action", "",
                              json.dumps({"action": "hibernate", "confirm": nonce}))
check("电源确认：令牌用后即焚，重放被拒", code == 400 and "失效" in data.get("error", ""),
      data.get("error"))
service.POWER_NONCE_FILE.write_text("%d\nabc\n" % (int(time.time()) - 1), encoding="utf-8")
code, data = service.dispatch("POST", "/api/power/action", "",
                              json.dumps({"action": "shutdown", "confirm": "abc"}))
check("电源确认：过期令牌被拒", code == 400 and "超时" in data.get("error", ""), data.get("error"))

# ------------------------------------------------- request id / log hygiene
code, data = service.dispatch("GET", "/api/status", "", "", "id/../x y")
check("请求 ID 只保留安全字符", data.get("request_id") == "id..xy", data.get("request_id"))
code, data = service.dispatch("GET", "/api/status", "", "", "z" * 200)
check("请求 ID 截断到 48 字符", len(data.get("request_id", "")) == 48, len(data.get("request_id", "")))

# ------------------------------------------- CGI edge hardening (real files)
UI = SERVER.parent / "ui"


def run_cgi(script, extra, stdin=b""):
    env = dict(os.environ)
    env.update({"TRIM_APPDEST": str(SERVER.parent), "TRIM_PKGVAR": os.environ["TRIM_PKGVAR"]})
    env.update(extra)
    proc = subprocess.run([sys.executable, str(UI / script)], input=stdin, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    return proc.stdout.decode("utf-8", "replace")


out = run_cgi("api.cgi", {"REQUEST_METHOD": "PUT", "PATH_INFO": "/api.cgi/status"})
check("CGI：拒绝 PUT（405 + Allow）",
      out.startswith("Status: 405") and "Allow: GET, POST" in out, out.splitlines()[:1])
out = run_cgi("api.cgi", {"REQUEST_METHOD": "POST", "PATH_INFO": "/api.cgi/settings",
                          "CONTENT_TYPE": "text/plain", "CONTENT_LENGTH": "0"})
check("CGI：POST 非 JSON 内容类型被拒（415）", out.startswith("Status: 415"), out.splitlines()[:1])
out = run_cgi("api.cgi", {"REQUEST_METHOD": "POST", "PATH_INFO": "/api.cgi/settings",
                          "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": "0",
                          "HTTP_ORIGIN": "https://evil.example", "HTTP_HOST": "nas.local"})
check("CGI：跨站 POST 被拒（403）", out.startswith("Status: 403"), out.splitlines()[:1])
# fnOS 在同一台机器的 443 与 5667 上都挂桌面，页面可能从其中一个端口加载，
# 而 CGI 收到的 Host 可能不带端口（nginx $host 会去掉）。端口不能作为信任边界，
# 主机名仍然是；跨站依旧要挡住。
out = run_cgi("api.cgi", {"REQUEST_METHOD": "POST", "PATH_INFO": "/api.cgi/power/confirm",
                          "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": "2",
                          "HTTP_ORIGIN": "https://nas.local:5667", "HTTP_HOST": "nas.local",
                          "HTTP_SEC_FETCH_SITE": "same-site"}, b"{}")
check("CGI：Origin 带端口而 Host 不带端口时放行（飞牛 5667 内嵌）",
      out.startswith("Status: 200"), out.splitlines()[:1])
out = run_cgi("api.cgi", {"REQUEST_METHOD": "POST", "PATH_INFO": "/api.cgi/power/confirm",
                          "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": "2",
                          "HTTP_ORIGIN": "https://nas.local", "HTTP_HOST": "nas.local:5667",
                          "HTTP_SEC_FETCH_SITE": "same-site"}, b"{}")
check("CGI：Host 带端口而 Origin 不带端口时放行", out.startswith("Status: 200"),
      out.splitlines()[:1])
out = run_cgi("api.cgi", {"REQUEST_METHOD": "POST", "PATH_INFO": "/api.cgi/power/confirm",
                          "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": "2",
                          "HTTP_ORIGIN": "https://nas.local:5667", "HTTP_HOST": "nas.local",
                          "HTTP_SEC_FETCH_SITE": "cross-site"}, b"{}")
check("CGI：Sec-Fetch-Site=cross-site 仍被拒（403）", out.startswith("Status: 403"),
      out.splitlines()[:1])
out = run_cgi("api.cgi", {"REQUEST_METHOD": "POST", "PATH_INFO": "/api.cgi/power/confirm",
                          "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": "2",
                          "HTTP_ORIGIN": "https://evil.example:5667", "HTTP_HOST": "nas.local",
                          "HTTP_SEC_FETCH_SITE": "same-site"}, b"{}")
check("CGI：同站但不同主机名仍被拒（403）", out.startswith("Status: 403"), out.splitlines()[:1])
# 真实飞牛网关：nginx 把 Host 改写成 localhost，Sec-Fetch-Site 根本不透传，
# 只有 Origin 是浏览器的真话。这条曾把用户的写操作全部挡成 403。
out = run_cgi("api.cgi", {"REQUEST_METHOD": "POST", "PATH_INFO": "/api.cgi/power/confirm",
                          "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": "2",
                          "HTTP_ORIGIN": "http://192.0.2.10:5666", "HTTP_HOST": "localhost",
                          "SERVER_NAME": "localhost"}, b"{}")
check("CGI：网关改写 Host=localhost 时按 IP 源放行（复现用户现场）",
      out.startswith("Status: 200"), out.splitlines()[:1])
out = run_cgi("api.cgi", {"REQUEST_METHOD": "POST", "PATH_INFO": "/api.cgi/power/confirm",
                          "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": "2",
                          "HTTP_ORIGIN": "https://evil.example", "HTTP_HOST": "localhost",
                          "SERVER_NAME": "localhost"}, b"{}")
check("CGI：Host 被改写也不放行外部域名（403）", out.startswith("Status: 403"),
      out.splitlines()[:1])
out = run_cgi("api.cgi", {"REQUEST_METHOD": "POST", "PATH_INFO": "/api.cgi/power/confirm",
                          "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": "2",
                          "HTTP_ORIGIN": "https://nas.example.com", "HTTP_HOST": "localhost",
                          "SERVER_NAME": "localhost",
                          "HTTP_REFERER": "https://nas.example.com/index.html"}, b"{}")
check("CGI：自定义域名反代靠 Referer 同源放行",
      out.startswith("Status: 200"), out.splitlines()[:1])
out = run_cgi("api.cgi", {"REQUEST_METHOD": "GET", "PATH_INFO": "/api.cgi/status"})
check("CGI：GET 正常并带安全响应头",
      out.startswith("Status: 200") and "X-Content-Type-Options: nosniff" in out
      and "X-Frame-Options: DENY" in out and "Content-Security-Policy: default-src 'none'" in out,
      out.splitlines()[:2])
out = run_cgi("api.cgi", {"REQUEST_METHOD": "POST", "PATH_INFO": "/api.cgi/power/confirm",
                          "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": "2",
                          "HTTP_ORIGIN": "https://nas.local", "HTTP_HOST": "nas.local"}, b"{}")
check("CGI：同源 POST 放行", out.startswith("Status: 200"), out.splitlines()[:1])

# 换 NAS 的 IP、换 Web 端口、换访问方式都不该要求改配置：判定只看 Origin 的
# 主机形态，端口完全不参与，具体地址也不参与。
ADDR_CASES = [
    ("换 IP（带端口）", "http://192.0.2.10:5666", None, True),
    ("换 IP（无端口）", "http://192.0.2.10", None, True),
    ("换端口 8443", "https://192.0.2.10:8443", None, True),
    ("单标签主机名", "http://nas:5666", None, True),
    ("mDNS 主机名", "http://nas.local:5666", None, True),
    ("IPv6 字面量", "http://[fe80::1]:5666", None, True),
    ("自定义域名 + Referer 同源", "https://nas.example.com",
     "https://nas.example.com/index.html", True),
    ("自定义域名无 Referer", "https://nas.example.com", "", False),
]
for name, origin, referer, want_ok in ADDR_CASES:
    env = {"REQUEST_METHOD": "POST", "PATH_INFO": "/api.cgi/power/confirm",
           "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": "2",
           "HTTP_ORIGIN": origin, "HTTP_HOST": "localhost", "SERVER_NAME": "localhost",
           "HTTP_REFERER": referer or ""}
    out = run_cgi("api.cgi", env, b"{}")
    check("CGI 地址变更：%s → %s" % (name, "放行" if want_ok else "拒绝"),
          out.startswith("Status: 200") == want_ok, out.splitlines()[:1])
out = run_cgi("api.cgi", {"REQUEST_METHOD": "POST", "PATH_INFO": "/api.cgi/power/confirm",
                          "CONTENT_TYPE": "application/json", "CONTENT_LENGTH": "2",
                          "HTTP_ORIGIN": "https://nas.example.com", "HTTP_HOST": "nas.example.com",
                          "HTTP_REFERER": ""}, b"{}")
check("CGI：网关透传真实 Host 时按主机名匹配放行",
      out.startswith("Status: 200"), out.splitlines()[:1])

out = run_cgi("index.cgi", {"REQUEST_METHOD": "GET", "REQUEST_URI": "/index.cgi/"})
check("静态页：Referrer-Policy 为 same-origin（域名反代时 Origin 校验靠它兜底）",
      "Referrer-Policy: same-origin" in out, out.splitlines()[:6])
check("静态页：HTML 带 CSP（禁外部脚本/表单），但不锁 frame-ancestors",
      out.startswith("Status: 200") and "Content-Security-Policy:" in out
      and "frame-ancestors" not in out and "X-Frame-Options" not in out,
      out.splitlines()[:2])
out = run_cgi("index.cgi", {"REQUEST_METHOD": "PUT", "REQUEST_URI": "/index.cgi/"})
check("静态页：拒绝 PUT（405）", out.startswith("Status: 405"), out.splitlines()[:1])
out = run_cgi("index.cgi", {"REQUEST_METHOD": "GET",
                            "REQUEST_URI": "/index.cgi/../../etc/passwd"})
check("静态页：目录穿越被拒", out.startswith("Status: 400"), out.splitlines()[:1])
code, data = service.dispatch("GET", "/api/diagnostics")
check("diagnostics bundle", code == 200 and "===== model =====" in data["content"], code)

restore = hw.restore_defaults()
check("restore defaults", restore["ok"] and restore["fan_restored_pwm"] == 0, restore)

# per-device diskstats sampler used by the visible disk LED blink
rates = hw.disk_rates_by_device()
check("按盘位读写速率采集", isinstance(rates, dict) and
      all("read_mb_s" in v and "write_mb_s" in v for v in rates.values()), list(rates)[:4])

# ---------------------------------------------------- unsupported model gate
orig_info = hw.model_info
hw.model_info = lambda: dict(orig_info(), supported=False, model="Other NAS",
                             compatible="vendor,other-nas")
hw._MODEL_CACHE = None
code, data = service.dispatch("GET", "/api/status")
check("非本机型 /status 仍可读且标记不支持", code == 200 and data["model"]["supported"] is False, code)
code, data = service.dispatch("GET", "/api/leds")
check("非本机型 /leds 被禁用", code == 403 and data.get("unsupported") is True, code)
code, data = service.dispatch("POST", "/api/fan/pwm", "", json.dumps({"pwm": 100}))
check("非本机型写 PWM 被禁用", code == 403, code)
code, data = service.dispatch("GET", "/api/diagnostics")
check("非本机型诊断包被禁用", code == 403, code)
try:
    hw.led_set_brightness("white:power", 1)
    check("非本机型 sysfs 写入被拒绝", False)
except hw.HWError:
    check("非本机型 sysfs 写入被拒绝", True)
check("非本机型 restore_defaults 跳过硬件", hw.restore_defaults().get("unsupported") is True)
hw.model_info = orig_info
hw._MODEL_CACHE = None

# ---------------------------------------------------- default LED profile
import daemon

put("/proc/net/route", "Iface\tDestination\tGateway \tFlags\n"
                       "enp1s0\t00000000\t0102A8C0\t0003\n"
                       "enp1s0\t0002A8C0\t00000000\t0001\n")
put("/sys/block/sda/device/state", "running")
cfg.save({})  # reset settings mutated by the earlier API tests
daemon._cfg = cfg.load()
daemon._pwm_phase_start = 0.0
daemon._disk_activity = {}

# The daemon, not only the low-level writer, must stop pretending that 1..37
# drives the fan: it is the component that publishes the value every 2 s.
daemon._cfg["fan"].update({"mode": "fixed", "fixed_pwm": 20})
daemon._governor_disabled = True          # pretend the user policy is active
daemon._last_fan_write = 0.0
daemon.apply_fan(10.0)
check("守护进程把 20 当成 0 写入（低于启动值）", hw.fan_status()["pwm"] == 0,
      hw.fan_status()["pwm"])
daemon._cfg["fan"]["fixed_pwm"] = 38
daemon._last_fan_write = 0.0
daemon.apply_fan(20.0)
check("守护进程按 38 写入（启动值下限）", hw.fan_status()["pwm"] == 38,
      hw.fan_status()["pwm"])
daemon._cfg = cfg.load()
daemon._governor_disabled = False

d = cfg.load()
check("默认配置：每灯位开 + 默认灯效",
      all(v.get("enabled") is True and v.get("effect") == "default" for v in d["leds"].values()),
      {k: (v.get("enabled"), v.get("effect")) for k, v in d["leds"].items()})
check("默认配置：health 判据段存在", d.get("health", {}).get("fault_on_degraded") is False)
code, data = service.dispatch("GET", "/api/leds")
check("/leds 返回 health 与默认选项", code == 200 and "health" in data
      and "default" in data["capabilities"]["effects"], code)
check("/leds 附带风扇转速供送风联动", code == 200 and isinstance(data.get("fan"), dict)
      and isinstance(data["fan"].get("rpm"), int)
      and isinstance(data["fan"].get("pwm"), int), data.get("fan"))
check("validate 接受 default / enabled",
      cfg.validate({"leds": {"power": {"effect": "default", "enabled": False}}}) is None)
check("validate 拒绝非法灯效", cfg.validate({"leds": {"power": {"effect": "nope"}}}) is not None)
check("validate 拒绝非布尔开关", cfg.validate({"leds": {"power": {"enabled": "yes"}}}) is not None)

service.dispatch("POST", "/api/mode", "", json.dumps({"mode": "on"}))
code, data = service.dispatch("POST", "/api/leds", "", json.dumps({"led": "power", "enabled": False}))
check("单灯关闭并退出强制模式", code == 200 and cfg.load()["leds"]["power"]["enabled"] is False
      and cfg.load()["mode"]["global"] == "smart", cfg.load()["mode"]["global"])
code, data = service.dispatch("POST", "/api/leds", "", json.dumps({"scope": "all", "enabled": True}))
check("全部开启 scope=all", code == 200 and
      all(v["enabled"] is True for v in cfg.load()["leds"].values()), code)
check("默认路由识别", hw.has_default_route("enp1s0") is True)
check("块设备 state 读取", hw.disk_device_state("sda") == "running")


def pair(group, health, item=None, mode="smart", now=0.0):
    # Existing default-profile cases now run under the "custom" profile, because
    # "on" is a fixed steady-white profile since schema 3.
    daemon._health = health
    if item is None:
        item = {"enabled": True, "effect": "default", "custom": True}
    else:
        item = dict(item)
        if (not item.get("smart") and item.get("enabled", True)
                and "custom" not in item):
            item["custom"] = True
    w = daemon._led_desired("white:power", group, item, mode, now)[1]
    r = daemon._led_desired("red:power", group, item, mode, now)[1]
    return (w, r)


H = {"system": {"state": "normal"}, "network": {"state": "internet"}, "disks": {}}
check("电源灯：系统正常 → 白常亮", pair("power", H) == (1, 0), pair("power", H))
check("电源灯：启动阶段 → 白闪烁",
      pair("power", {"system": {"state": "booting"}}, now=0.0) == (1, 0) and
      pair("power", {"system": {"state": "booting"}}, now=0.26) == (0, 0))
check("电源灯：关机阶段 → 白闪烁",
      pair("power", {"system": {"state": "shutting_down"}}, now=0.0) == (1, 0) and
      pair("power", {"system": {"state": "shutting_down"}}, now=0.26) == (0, 0))
check("电源灯：系统故障 → 红常亮", pair("power", {"system": {"state": "fault"}}) == (0, 1))
check("网络灯：外网可达 → 白常亮", pair("lan", H) == (1, 0))
check("网络灯：仅局域网 → 白闪烁",
      pair("lan", {"network": {"state": "lan"}}, now=0.0) == (1, 0) and
      pair("lan", {"network": {"state": "lan"}}, now=0.26) == (0, 0))
check("网络灯：无 IP → 红常亮", pair("lan", {"network": {"state": "none"}}) == (0, 1))
check("硬盘灯：正常空闲 → 白常亮",
      pair("disk3", {"disks": {"3": {"present": True, "fault": False}}}) == (1, 0))
daemon._disk_activity = {3: {"last": 0.0, "since": 0.0}}
check("硬盘灯：读写中 → 白闪烁（首个脉冲立即熄灭）",
      pair("disk3", {"disks": {"3": {"present": True, "fault": False}}}, now=0.0) == (0, 0) and
      pair("disk3", {"disks": {"3": {"present": True, "fault": False}}}, now=0.26) == (1, 0))
daemon._disk_activity = {3: {"last": 0.2, "since": 0.0, "tail": None}}
check("闪烁收尾：hold 到期时正处灭段 → 先补完该段再常亮",
      pair("disk3", {"disks": {"3": {"present": True, "fault": False}}}, now=0.61) == (0, 0) and
      pair("disk3", {"disks": {"3": {"present": True, "fault": False}}}, now=0.70) == (0, 0) and
      pair("disk3", {"disks": {"3": {"present": True, "fault": False}}}, now=0.76) == (1, 0))
daemon._disk_activity = {3: {"last": 0.05, "since": 0.0, "tail": None}}
check("闪烁收尾：hold 到期时正处亮段 → 直接常亮",
      pair("disk3", {"disks": {"3": {"present": True, "fault": False}}}, now=0.46) == (1, 0))
daemon._disk_activity = {3: {"last": 0.0, "since": 0.0}}
check("闪烁相位按盘独立：有 since 时首帧必为灭",
      daemon._disk_blink(3, 0.0) == 0 and daemon._disk_blink(3, 0.30) == 1)
daemon._disk_activity = {}
check("硬盘灯：故障 → 红常亮",
      pair("disk3", {"disks": {"3": {"present": True, "fault": True}}}) == (0, 1))
check("硬盘灯：无硬盘 → 全灭",
      pair("disk3", {"disks": {"3": {"present": False, "fault": False}}}) == (0, 0))
check("灯位关闭 → 全灭", pair("power", H, {"enabled": False, "effect": "default"}) == (0, 0))
check("自定义灯效不走默认逻辑",
      pair("power", {"system": {"state": "fault"}},
           {"enabled": True, "effect": "steady", "color": "white"}) != (0, 1))
check("强制 off 模式仍覆盖默认逻辑", pair("power", H, None, "off") == (0, 0))

check("默认灯效：亮度 50% 生效",
      pair("power", H, {"enabled": True, "effect": "default", "brightness": 50}, now=0.0) == (1, 0) and
      pair("power", H, {"enabled": True, "effect": "default", "brightness": 50}, now=0.03) == (0, 0))
check("默认灯效：独立周期 2 秒生效",
      pair("power", {"system": {"state": "booting"}},
           {"enabled": True, "effect": "default", "period": 2}, now=0.0) == (1, 0) and
      pair("power", {"system": {"state": "booting"}},
           {"enabled": True, "effect": "default", "period": 2}, now=1.2) == (0, 0))
check("默认灯效：周期 0 跟随全局频率",
      pair("power", {"system": {"state": "booting"}},
           {"enabled": True, "effect": "default", "period": 0}, now=0.26) == (0, 0))

# v1 settings migration
cfg.SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
cfg.SETTINGS_FILE.write_text(json.dumps({
    "schema": 1,
    "leds": {"power": {"color": "white", "effect": "steady", "brightness": 100, "period": 4}}}),
    encoding="utf-8")
migrated = cfg.load()
check("旧配置迁移到默认灯效", migrated["leds"]["power"]["enabled"] is True and
      migrated["leds"]["power"]["effect"] == "default" and
      migrated["leds"]["power"]["period"] == 0,
      migrated["leds"]["power"])
cfg.save({})
daemon._cfg = cfg.load()

# health probes with deterministic stubs
_real_mapping = hw.disk_mapping
hw.disk_mapping = lambda: [
    {"slot": n, "ata": "ata%d" % n, "device": "sd" + chr(96 + n), "model": "MOCK DISK",
     "temp_c": 35, "white": "white:disk-%d" % n, "red": "red:disk-%d" % n,
     "trigger": "ata%d" % n, "present": True} for n in range(1, 5)]
hw.systemd_state = lambda: "running"
hw.failed_units = lambda: []
hw.shutdown_pending = lambda: False
hw.ipv4_addresses = lambda iface=None: ["192.0.2.10"]
hw.tcp_reachable = lambda *a, **k: True
daemon._smart_cache = {}
daemon._cfg = cfg.load()
daemon.compute_health()
h = service.read_health()
check("health 快照：正常 + 外网 + 4 盘", h["system"]["state"] == "normal" and
      h["network"]["state"] == "internet" and len(h["disks"]) == 4 and
      all(v["present"] and not v["fault"] for v in h["disks"].values()),
      (h["system"]["state"], h["network"]["state"], len(h["disks"])))
hw.ipv4_addresses = lambda iface=None: []
daemon.compute_health()
check("health 快照：无 IP → 红常亮状态", service.read_health()["network"]["state"] == "none")
hw.ipv4_addresses = lambda iface=None: ["192.0.2.10"]
daemon._smart_cache = {"sdc": "failed"}
daemon.compute_health()
check("health 快照：SMART 失败 → 盘位故障",
      service.read_health()["disks"]["3"]["fault"] is True)
daemon._smart_cache = {"sdc": "standby"}
daemon.compute_health()
sd3 = service.read_health()["disks"]["3"]
check("health 快照：SMART 已休眠不判故障且带中文标签",
      sd3["fault"] is False and sd3["smart"] == "standby"
      and sd3["smart_label"] == "已休眠，跳过", sd3)

# The periodic SMART probe must never wake a sleeping disk.
_real_run = hw.subprocess.run
_calls = []


class _FakeProc:
    def __init__(self, out):
        self.stdout, self.stderr, self.returncode = out, "", 0


def _fake_run(args, **kw):
    _calls.append(args)
    return _FakeProc("Device is in STANDBY mode, exit(2)")


hw.subprocess.run = _fake_run
check("SMART 探测带 -n standby 且休眠盘返回 standby",
      hw.smart_health("sdc") == "standby"
      and _calls[-1][:4] == ["smartctl", "-n", "standby", "-H"], _calls[-1])
hw.subprocess.run = lambda *a, **k: _FakeProc("SMART overall-health self-assessment: PASSED")
check("SMART 正常仍判为 passed", hw.smart_health("sda") == "passed")
hw.subprocess.run = _real_run

daemon._smart_cache = {}
hw.disk_mapping = _real_mapping
daemon._cfg = cfg.load()

# ---------------------------------------------------- on / smart / off modes
cfg.save({})
daemon._cfg = cfg.load()
check("默认：全部灯位处于「智能」", all(v.get("smart") is True and v.get("enabled") is True
      and v.get("custom") is False for v in cfg.load()["leds"].values()),
      cfg.load()["leds"]["power"])
check("validate 接受 smart 布尔", cfg.validate({"leds": {"power": {"smart": True}}}) is None)
check("validate 拒绝非布尔 smart", cfg.validate({"leds": {"power": {"smart": "yes"}}}) is not None)
code, r = service.dispatch("POST", "/api/leds", "",
                           json.dumps({"scope": "all", "enabled": True, "smart": True}))
check("全局切「智能」", code == 200 and
      all(v["smart"] is True for v in cfg.load()["leds"].values()), code)
locked = {"enabled": True, "smart": True, "effect": "steady", "color": "red",
          "brightness": 50, "period": 2}
check("智能锁定：忽略自定义颜色 / 灯效 / 亮度 / 周期",
      pair("power", H, locked) == (1, 0) and
      pair("power", {"system": {"state": "fault"}}, locked) == (0, 1))
code, r = service.dispatch("POST", "/api/leds", "", json.dumps({"led": "power", "color": "red"}))
check("智能锁定：API 拒绝编辑灯光", code == 400 and not r.get("ok"), (code, r.get("error")))
code, r = service.dispatch("POST", "/api/leds", "", json.dumps({"led": "power", "smart": False}))
check("退出智能状态", code == 200 and cfg.load()["leds"]["power"]["smart"] is False)
code, r = service.dispatch("POST", "/api/leds", "", json.dumps({"led": "power", "color": "red"}))
check("非智能状态 API 可保存灯光配置", code == 200 and cfg.load()["leds"]["power"]["color"] == "red", code)
code, r = service.dispatch("POST", "/api/leds", "", json.dumps({"scope": "all", "enabled": False}))
check("全局切「关」", code == 200 and
      all(v["enabled"] is False for v in cfg.load()["leds"].values()))
cfg.save({})
daemon._cfg = cfg.load()

# ---------------------------------------------------- on / off / smart / custom
cfg.save({})
daemon._cfg = cfg.load()
on_item = {"enabled": True, "smart": False, "custom": False,
           "effect": "steady", "color": "red", "brightness": 50, "period": 2}
check("默认四态：全部为「智能」", all(v.get("custom") is False and v.get("smart") is True
      and v.get("enabled") is True for v in cfg.load()["leds"].values()),
      cfg.load()["leds"]["power"])
check("「开」：白灯恒常亮、红灯灭，忽略颜色与亮度", pair("power", H, on_item) == (1, 0),
      pair("power", H, on_item))
check("「开」：网络灯无 IP 时熄灭",
      pair("lan", {"network": {"state": "none"}}, on_item) == (0, 0))
check("「开」：硬盘灯无硬盘时熄灭",
      pair("disk3", {"disks": {"3": {"present": False, "fault": False}}}, on_item) == (0, 0))
check("「开」：有硬盘时白灯常亮",
      pair("disk3", {"disks": {"3": {"present": True, "fault": False}}}, on_item) == (1, 0))
check("validate 接受 custom 布尔", cfg.validate({"leds": {"power": {"custom": True}}}) is None)
check("validate 拒绝非布尔 custom", cfg.validate({"leds": {"power": {"custom": "yes"}}}) is not None)
code, r = service.dispatch("POST", "/api/leds", "",
                           json.dumps({"scope": "all", "enabled": True, "smart": False, "custom": True}))
check("全局切「自定义」", code == 200 and
      all(v["custom"] is True for v in cfg.load()["leds"].values()), code)
code, r = service.dispatch("POST", "/api/leds", "", json.dumps({"led": "lan", "color": "red"}))
check("「自定义」可编辑灯光", code == 200 and cfg.load()["leds"]["lan"]["color"] == "red", code)
service.dispatch("POST", "/api/mode", "", json.dumps({"mode": "custom"}))
code, r = service.dispatch("POST", "/api/leds", "", json.dumps({"led": "power", "enabled": False}))
check("「自定义」下单灯关闭不降级为 smart", code == 200
      and cfg.load()["mode"]["global"] == "custom"
      and cfg.load()["leds"]["power"]["enabled"] is False,
      (cfg.load()["mode"]["global"], cfg.load()["leds"]["power"]["enabled"]))
code, r = service.dispatch("POST", "/api/leds", "", json.dumps({"led": "power", "enabled": True}))
check("「自定义」下单灯可重新开启", code == 200
      and cfg.load()["leds"]["power"]["enabled"] is True
      and cfg.load()["mode"]["global"] == "custom", cfg.load()["mode"]["global"])
code, r = service.dispatch("POST", "/api/leds", "",
                           json.dumps({"scope": "all", "enabled": True, "smart": False, "custom": True,
                                       "effect": "default", "color": "white",
                                       "brightness": 100, "period": 0}))
restored = cfg.load()["leds"]
check("恢复到默认设置", code == 200 and all(
      v["effect"] == "default" and v["color"] == "white" and v["brightness"] == 100
      and v["period"] == 0 and v["custom"] is True for v in restored.values()), restored["lan"])
code, r = service.dispatch("POST", "/api/leds", "",
                           json.dumps({"scope": "all", "enabled": False, "smart": False, "custom": False}))
check("全局切「关」", code == 200 and
      all(v["enabled"] is False for v in cfg.load()["leds"].values()))
cfg.save({})
daemon._cfg = cfg.load()

# ---------------------------------------------------- validate 加固边界
check("validate 接受合法曲线", cfg.validate({"fan": {"curve": [[35, 0], [45, 72], [85, 255]]}}) is None)
check("validate 拒绝曲线坏点", cfg.validate({"fan": {"curve": [[35, 0], ["x", 100]]}}) is not None)
check("validate 拒绝曲线点数过少", cfg.validate({"fan": {"curve": [[35, 0]]}}) is not None)
check("validate 拒绝曲线点数过多",
      cfg.validate({"fan": {"curve": [[i, i] for i in range(33)]}}) is not None)
check("validate 拒绝 period 越界",
      cfg.validate({"leds": {"power": {"period": 11}}}) is not None
      and cfg.validate({"leds": {"power": {"period": -1}}}) is not None
      and cfg.validate({"leds": {"power": {"period": True}}}) is not None)
check("validate 拒绝 brightness 越界",
      cfg.validate({"leds": {"power": {"brightness": 101}}}) is not None
      and cfg.validate({"leds": {"power": {"brightness": -1}}}) is not None)
check("validate 拒绝风扇越界",
      cfg.validate({"fan": {"min_pwm": -1}}) is not None
      and cfg.validate({"fan": {"force_full_temp": 200}}) is not None
      and cfg.validate({"fan": {"release_temp": "70"}}) is not None
      and cfg.validate({"fan": {"fixed_pwm": 256}}) is not None)
check("validate 拒绝 activity 非法值",
      cfg.validate({"activity": {"max_hz": 0}}) is not None
      and cfg.validate({"activity": {"hold_seconds": 0}}) is not None
      and cfg.validate({"activity": {"blink_hz": 99}}) is not None
      and cfg.validate({"activity": {"enabled": "yes"}}) is not None)
check("validate 接受合法 activity",
      cfg.validate({"activity": {"max_hz": 4, "blink_hz": 2, "hold_seconds": 1.5}}) is None)
check("validate 拒绝 monitor 非法值",
      cfg.validate({"monitor": {"interval": 1}}) is not None
      and cfg.validate({"monitor": {"history": 5}}) is not None
      and cfg.validate({"monitor": {"history": True}}) is not None)
check("validate 拒绝 health 非法值",
      cfg.validate({"health": {"internet_port": 0}}) is not None
      and cfg.validate({"health": {"internet_hosts": []}}) is not None
      and cfg.validate({"health": {"internet_hosts": [""]}}) is not None
      and cfg.validate({"health": {"critical_units": "nginx"}}) is not None
      and cfg.validate({"health": {"iface": ""}}) is not None
      and cfg.validate({"health": {"fault_on_degraded": 1}}) is not None)
check("validate 接受合法 health",
      cfg.validate({"health": {"internet_hosts": ["223.5.5.5"], "internet_port": 53,
                               "critical_units": ["ssh.service"], "iface": "enp1s0"}}) is None)
check("validate 拒绝未知段（logging 已移除）",
      cfg.validate({"logging": {"level": "debug"}}) is not None)

# ---------------------------------------------------- 已删除功能与非法输入
code, data = service.dispatch("GET", "/api/power")
check("/power 已移除 WOL", code == 200
      and "wol" not in data["status"] and "wol" not in data["capabilities"]
      and "wol_enabled" not in data["settings"], sorted(data["status"]))
code, data = service.dispatch("POST", "/api/power", "", json.dumps({"wol_enabled": True}))
check("/power 忽略已移除字段", code == 200
      and "wol_enabled" not in cfg.load()["power"], code)
code, data = service.dispatch("GET", "/api/status")
check("/status capabilities 已移除 WOL", "wol" not in data.get("capabilities", {}),
      sorted(data.get("capabilities", {})))
code, data = service.dispatch("GET", "/api/about")
check("/about capabilities 已移除 WOL", "wol" not in data.get("capabilities", {}))
check("风扇配置已移除 start_temp", "start_temp" not in cfg.load()["fan"],
      sorted(cfg.load()["fan"]))

code, data = service.dispatch("GET", "/api/logs", "lines=abc")
check("/logs?lines=abc 兜底不报错", code == 200 and data["ok"], code)
code, data = service.dispatch("POST", "/api/leds/test", "", json.dumps({"seconds": "abc"}))
check("/leds/test 非法 seconds → 400", code == 400 and not data["ok"], code)
code, data = service.dispatch("POST", "/api/leds/test", "", json.dumps({"seconds": 0}))
check("/leds/test seconds 下限钳位", code == 200 and data.get("restored") is True, code)
code, data = service.dispatch("POST", "/api/fan/pwm", "", json.dumps({"pwm": True}))
check("/fan/pwm 拒绝布尔", code == 400, code)
code, data = service.dispatch("POST", "/api/activity", "", json.dumps({"max_hz": 0}))
check("/activity 非法值 → 400", code == 400 and not data["ok"], code)
code, data = service.dispatch("POST", "/api/activity", "", json.dumps({"max_hz": 4, "blink_hz": 2}))
check("/activity 合法值可保存", code == 200 and cfg.load()["activity"]["max_hz"] == 4, code)
code, data = service.dispatch("POST", "/api/fan", "", json.dumps({"curve": [[35, 0], ["bad", 1]]}))
check("/fan 拒绝坏曲线", code == 400 and not data["ok"], code)

# ---------------------------------------------------- 空盘位在所有模式下都不亮
_orig_health = daemon._health
daemon._health = {"system": {"state": "normal"}, "network": {"state": "internet"},
                  "disks": {"1": {"present": True, "fault": False},
                            "2": {"present": False, "fault": False},
                            "3": {"present": True, "fault": False},
                            "4": {"present": False, "fault": False}}}
check("强制 on 模式：空盘位白灯熄灭、在位盘位常亮",
      [daemon._led_desired("white:disk-%d" % n, "disk%d" % n, {}, "on", 0.0)
       for n in range(1, 5)] == [("none", 1), ("none", 0), ("none", 1), ("none", 0)],
      [daemon._led_desired("white:disk-%d" % n, "disk%d" % n, {}, "on", 0.0)[1]
       for n in range(1, 5)])
daemon._health = _orig_health

# ---------------------------------------------------- 安装时同步 /boot/board.json
import subprocess

def run_boot_sync(boot_dir):
    env = dict(os.environ, DH4300_BOOT_DIR=str(boot_dir))
    return subprocess.run([sys.executable, str(SERVER / "sync_boot_board.py")],
                          capture_output=True, text=True, env=env)

boot_dir = Path(tempfile.mkdtemp(prefix="dh4300-boot-"))
existing = {"model": {"id": "ugreen,dh4300-plus", "name": "UGREEN DH4300 Plus"},
           "led": [{"name": "DISK%d-LED" % n, "sysfs": "white:disk-%d" % n,
                    "trigger": "ata%d" % n, "default": 0} for n in range(1, 5)]}
(boot_dir / "board.json").write_text(json.dumps(existing), encoding="utf-8")
r1 = run_boot_sync(boot_dir)
published = json.loads((boot_dir / "board.json").read_text(encoding="utf-8"))
check("安装同步 /boot：只投影 model+led，不写入 .fan 对象",
      r1.returncode == 0 and set(published) == {"model", "led"}
      and "fan" not in published and "disk_ports" not in published,
      (r1.returncode, sorted(published)))
check("安装同步 /boot：12 路灯且盘位 trigger 为反序修正值",
      len(published["led"]) == 12 and
      [e["trigger"] for e in published["led"] if e["sysfs"].startswith("white:disk-")]
      == hw.DISK_PORTS,
      [e["trigger"] for e in published["led"] if e["sysfs"].startswith("white:disk-")])
check("安装同步 /boot：原有文件备份为 board.json.bak",
      (boot_dir / "board.json.bak").exists()
      and json.loads((boot_dir / "board.json.bak").read_text(encoding="utf-8")) == existing)
r2 = run_boot_sync(boot_dir)
check("安装同步 /boot：内容一致时跳过写入且不覆盖备份",
      r2.returncode == 0 and "UPTODATE" in r2.stdout
      and json.loads((boot_dir / "board.json.bak").read_text(encoding="utf-8")) == existing,
      r2.stdout.strip())

failed = [name for name, ok, _ in results if not ok]
print("\n%d/%d passed" % (len(results) - len(failed), len(results)))
sys.exit(1 if failed else 0)
