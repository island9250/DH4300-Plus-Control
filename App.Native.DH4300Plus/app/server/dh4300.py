#!/usr/bin/env python3
"""Hardware access layer for UGREEN DH4300 Plus (RK3588), Linux sysfs only.

No compiled binaries, no I2C, no /dev/port: every capability of this board is
already exposed by the mainline kernel (gpio-leds, pwm-fan, tsadc, drivetemp,
rtc-hym8563). This module is architecture independent and runs on any Python 3.
"""
import datetime
import glob
import json
import math
import os
import platform
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_NAME = "App.Native.DH4300Plus"
MODEL_ID = "ugreen,dh4300-plus"
VAR_DIR = Path(os.environ.get("TRIM_PKGVAR") or ("/var/apps/" + APP_NAME + "/var"))
LOG_FILE = VAR_DIR / "log" / "app.log"
BOARD = json.loads((HERE / "board" / "dh4300-plus.json").read_text(encoding="utf-8"))
SYS_ROOT = os.environ.get("DH4300_SYS_ROOT", "").rstrip("/")
try:
    import fcntl  # POSIX only; the package targets fnOS, this keeps the module importable on Windows
except ImportError:
    fcntl = None

LEDS = {}
for _entry in BOARD["led"]:
    _color, _, _key = _entry["sysfs"].partition(":")
    _key = _key.replace("disk-", "disk")
    LEDS.setdefault(_key, {})[_color] = _entry["sysfs"]
LED_SYSFS = [e["sysfs"] for e in BOARD["led"]]
# Physical bay 1..4 -> kernel ATA port. On the DH4300 Plus the kernel enumerates
# the ports in the opposite order to the silk-screen bay numbers; this table is
# the single source of truth for mapping, LED triggers and ATA effects.
DISK_PORTS = list(BOARD.get("disk_ports") or ["ata1", "ata2", "ata3", "ata4"])


class HWError(Exception):
    pass


def P(path):
    """Allow a fake sysfs tree for offline unit tests.

    LED sysfs names contain colons, which Windows cannot use in directory
    names. Mock trees use ``__`` instead; real Linux deployments never set
    DH4300_SYS_ROOT and therefore keep the original path untouched.
    """
    if SYS_ROOT:
        return SYS_ROOT + "/" + path.lstrip("/").replace(":", "__")
    return path


def read(path, default=None):
    try:
        with open(P(path), "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().strip()
    except (OSError, UnicodeError):
        return default


def write(path, value):
    # Single choke point: on any board other than DH4300 Plus no sysfs write
    # may ever happen, regardless of which API or lifecycle hook called us.
    if not model_supported():
        raise HWError("当前设备不是 UGREEN DH4300 Plus，已拒绝所有硬件写入")
    try:
        with open(P(path), "w", encoding="utf-8") as fh:
            fh.write(str(value))
        return True
    except OSError as exc:
        raise HWError("写入 %s 失败: %s" % (path, exc))


def log(level, event, message, **fields):
    VAR_DIR.joinpath("log").mkdir(parents=True, exist_ok=True)
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 1024 * 1024:
            LOG_FILE.replace(LOG_FILE.with_suffix(".log.1"))
        with open(str(LOG_FILE), "a", encoding="utf-8") as fh:
            extra = " ".join("%s=%s" % (k, v) for k, v in fields.items())
            fh.write("[%s] [%s] [%s] %s %s\n" % (
                datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), level, event, message, extra))
    except OSError:
        pass


# --------------------------------------------------------------------------
# model / capabilities
# --------------------------------------------------------------------------
def model_info():
    compat = (read("/proc/device-tree/compatible", "") or "").replace("\x00", " ").strip()
    model = (read("/proc/device-tree/model", "") or "").replace("\x00", "").strip()
    supported = MODEL_ID in compat or model == BOARD["model"]["name"]
    kernel = read("/proc/sys/kernel/osrelease", "")
    version = read("/usr/trim/etc/version") or read("/etc/fnos-version") or ""
    return {
        "compatible": compat, "model": model or BOARD["model"]["name"],
        "model_id": BOARD["model"]["id"], "supported": supported,
        "platform": platform.machine() or (os.uname().machine if hasattr(os, "uname") else "unknown"),
        "kernel": kernel, "fnos_version": version,
        "python": sys.version.split()[0],
        "capabilities": dict(BOARD["capabilities"], ac_recovery=False, bios=False,
                             rtc_wake=True),
    }


_MODEL_CACHE = None


def model_supported(reset=False):
    """Cached model gate. Reset it after changing the mock device tree in tests."""
    global _MODEL_CACHE
    if reset or _MODEL_CACHE is None:
        _MODEL_CACHE = bool(model_info()["supported"])
    return _MODEL_CACHE


def require_model():
    if not model_supported():
        info = model_info()
        raise HWError("机型不匹配（%s），仅启用只读监控" % (info["compatible"] or info["model"]))


UNSUPPORTED_MESSAGE = "当前设备不是 UGREEN DH4300 Plus，不支持使用该应用，请卸载！！！"


# --------------------------------------------------------------------------
# LEDs
# --------------------------------------------------------------------------
def _led_dir(name):
    if name not in LED_SYSFS:
        raise HWError("LED 名称不在白名单中: %s" % name)
    return "/sys/class/leds/" + name


def led_triggers(name):
    raw = read(_led_dir(name) + "/trigger", "") or ""
    return [t.strip("[]") for t in raw.split() if t.strip()]


def led_current_trigger(name):
    raw = read(_led_dir(name) + "/trigger", "") or ""
    match = re.search(r"\[([^\]]+)\]", raw)
    return match.group(1) if match else "none"


def led_brightness(name):
    raw = read(_led_dir(name) + "/brightness")
    return int(raw) if raw and raw.isdigit() else 0


def led_max_brightness(name):
    raw = read(_led_dir(name) + "/max_brightness", "1")
    return int(raw) if raw and raw.isdigit() else 1


def led_set_brightness(name, value):
    """Write brightness and read it back. Only whitelisted LEDs are touched."""
    value = int(value)
    if led_max_brightness(name) == 1:
        value = 1 if value > 0 else 0
    else:
        value = max(0, min(255, value))
    write(_led_dir(name) + "/brightness", value)
    actual = led_brightness(name)
    if actual != value:
        raise HWError("LED %s 回读失败 (%s != %s)" % (name, actual, value))
    return actual


def led_set_trigger(name, trigger):
    if trigger not in led_triggers(name):
        raise HWError("LED %s 不支持触发器 %s" % (name, trigger))
    write(_led_dir(name) + "/trigger", trigger)
    if led_current_trigger(name) != trigger:
        raise HWError("LED %s 触发器回读失败" % name)
    return trigger


def leds_status():
    out = {}
    for group, mapping in LEDS.items():
        item = {"name": group}
        for color, sysfs in mapping.items():
            item[color] = {
                "sysfs": sysfs, "brightness": led_brightness(sysfs),
                "max_brightness": led_max_brightness(sysfs),
                "trigger": led_current_trigger(sysfs), "available": os.path.exists(P(_led_dir(sysfs))),
            }
        out[group] = item
    return out


def apply_led_defaults():
    """Restore the kernel's factory LED behaviour (used on service stop)."""
    result = {"ok": True, "errors": []}
    for entry in BOARD["led"]:
        name = entry["sysfs"]
        if not os.path.exists(P(_led_dir(name))):
            continue
        try:
            trigger = entry.get("trigger", "none")
            if name.startswith("white:disk-"):
                try:
                    idx = int(name.rsplit("-", 1)[1]) - 1
                except ValueError:
                    idx = -1
                if 0 <= idx < len(DISK_PORTS):
                    trigger = DISK_PORTS[idx]
            led_set_trigger(name, trigger)
            if trigger == "none":
                led_set_brightness(name, entry.get("default", 0))
        except HWError as exc:
            result["errors"].append(str(exc))
    result["ok"] = not result["errors"]
    return result


def led_test(name, seconds=3):
    """Briefly light one LED then restore its previous state."""
    require_model()
    name = str(name)
    if name not in LED_SYSFS:
        # allow logical ids like disk1/white:power
        for group, mapping in LEDS.items():
            if name == group:
                name = mapping.get("white", mapping.get("red"))
                break
    before_trigger = led_current_trigger(name)
    before_value = led_brightness(name)
    try:
        led_set_trigger(name, "none")
        led_set_brightness(name, 1)
        time.sleep(min(max(float(seconds), 0.5), 10))
    finally:
        led_set_brightness(name, before_value)
        led_set_trigger(name, before_trigger)
    return {"led": name, "restored": True}


# --------------------------------------------------------------------------
# fan / thermal
# --------------------------------------------------------------------------
def _hwmon_by_name(name):
    for path in sorted(glob.glob(P("/sys/class/hwmon/hwmon*"))):
        if read(path[len(SYS_ROOT):] + "/name" if SYS_ROOT else path + "/name") == name:
            return path
    return None


def fan_paths():
    hwmon = _hwmon_by_name("pwmfan")
    if not hwmon:
        return None
    rel = hwmon[len(SYS_ROOT):] if SYS_ROOT else hwmon
    return {"hwmon": rel, "pwm": rel + "/pwm1", "rpm": rel + "/fan1_input",
            "enable": rel + "/pwm1_enable"}


def cooling_state():
    state = read("/sys/class/thermal/cooling_device0/cur_state")
    max_state = read("/sys/class/thermal/cooling_device0/max_state", "5")
    ctype = read("/sys/class/thermal/cooling_device0/type", "")
    return {"state": int(state) if (state or "").isdigit() else 0,
            "max_state": int(max_state) if (max_state or "").isdigit() else 5,
            "type": ctype}


def fan_status():
    paths = fan_paths()
    if not paths:
        return {"available": False, "rpm": 0, "pwm": 0, "pwm_enable": 0,
                "cooling": cooling_state(), "levels": BOARD["fan"]["cooling_levels"]}
    pwm = read(paths["pwm"], "0")
    rpm = read(paths["rpm"], "0")
    enable = read(paths["enable"], "0")
    return {
        "available": True, "hwmon": paths["hwmon"],
        "rpm": int(rpm) if (rpm or "").isdigit() else 0,
        "pwm": int(pwm) if (pwm or "").isdigit() else 0,
        "pwm_enable": int(enable) if (enable or "").isdigit() else 0,
        "cooling": cooling_state(), "levels": BOARD["fan"]["cooling_levels"],
        "trip_temperatures_c": BOARD["fan"]["trip_temperatures_c"],
    }


# The 4-wire fan cannot overcome its own bearing friction below this duty: on
# the DH4300 Plus every value in 1..37 behaves exactly like 0 (the tach stays
# at 0 RPM), so writing them would only report a duty the hardware ignores.
FAN_MIN_PWM = int(BOARD["fan"].get("min_pwm_start", 38))


def fan_floor(value):
    """Map a requested duty onto what the fan can actually do.

    Anything between 1 and FAN_MIN_PWM-1 is not "very slow", it is a stall, so
    it is reported as 0 instead of pretending the fan is being driven.
    """
    value = max(0, min(255, int(value)))
    return 0 if value < FAN_MIN_PWM else value


def fan_set_pwm(value):
    require_model()
    value = fan_floor(value)
    paths = fan_paths()
    if not paths:
        raise HWError("未找到 pwm-fan hwmon 设备")
    write(paths["pwm"], value)
    actual = read(paths["pwm"], "")
    if actual != str(value):
        raise HWError("风扇 PWM 回读失败 (%s != %s)" % (actual, value))
    return value


THERMAL_MODE = "/sys/class/thermal/thermal_zone0/mode"


def thermal_governor(enable):
    """Pause/resume the package thermal zone (its cooling maps only drive pwm-fan).

    While a user-space fan policy is active the kernel step_wise governor would
    otherwise overwrite pwm1 every second. Disabling only zone0 leaves the CPU
    thermal zones (and therefore CPU frequency throttling) untouched.
    """
    value = "enabled" if enable else "disabled"
    try:
        write(THERMAL_MODE, value)
    except HWError as exc:
        log("WARN", "thermal.governor_failed", str(exc), mode=value)
        return False
    actual = read(THERMAL_MODE, "")
    if actual != value:
        log("WARN", "thermal.governor_readback", "回读不一致", expected=value, actual=actual)
        return False
    return True


def fan_restore_kernel():
    """Hand control back to the thermal governor by matching its cooling state."""
    thermal_governor(True)
    try:
        cur = cooling_state()
        levels = BOARD["fan"]["cooling_levels"]
        idx = min(cur["state"], len(levels) - 1)
        return fan_set_pwm(levels[idx])
    except (HWError, ValueError) as exc:
        log("WARN", "fan.restore_failed", str(exc))
        return None


def curve_pwm(temp, curve, min_pwm=0, force_full=75):
    points = []
    for point in curve or []:
        try:
            if len(point) >= 2:
                points.append((float(point[0]), float(point[1])))
        except (TypeError, ValueError):
            continue
    points.sort()
    if not points:
        return 0
    if temp >= force_full:
        return 255
    if temp <= points[0][0]:
        value = points[0][1]
    elif temp >= points[-1][0]:
        value = points[-1][1]
    else:
        value = points[-1][1]
        for i in range(len(points) - 1):
            t0, p0 = points[i]
            t1, p1 = points[i + 1]
            if t0 <= temp <= t1:
                ratio = 0 if t1 == t0 else (temp - t0) / (t1 - t0)
                value = p0 + (p1 - p0) * ratio
                break
    return int(max(min_pwm if value > 0 else 0, min(255, value)))


# --------------------------------------------------------------------------
# sensors / telemetry
# --------------------------------------------------------------------------
def soc_temperatures():
    out = []
    for path in sorted(glob.glob(P("/sys/class/thermal/thermal_zone*")),
                       key=lambda p: int(re.search(r"(\d+)$", p).group(1)) if re.search(r"(\d+)$", p) else 0):
        rel = path[len(SYS_ROOT):] if SYS_ROOT else path
        name = read(rel + "/type", Path(path).name)
        raw = read(rel + "/temp", "0")
        try:
            out.append({"name": name, "c": round(int(raw) / 1000.0, 1)})
        except ValueError:
            pass
    return out


_DISK_MODEL_CACHE = {}


def _udev_id_model(dev):
    """Full model string from udev's database, i.e. what lsblk would print.

    /run/udev/data is a plain file read; lsblk is a ~12 ms fork. The web UI
    shows this string, so it is worth avoiding a fork per probe. udev stores
    spaces as underscores in ID_MODEL and as \\x20 in ID_MODEL_ENC; the latter
    is the exact string lsblk prints.
    """
    mm = read("/sys/block/%s/dev" % dev, "")
    if not mm:
        return ""
    plain = ""
    for line in (read("/run/udev/data/b" + mm, "") or "").splitlines():
        if line.startswith("E:ID_MODEL_ENC="):
            raw = line.split("=", 1)[1]
            return re.sub(r"\\x([0-9a-fA-F]{2})",
                          lambda m: chr(int(m.group(1), 16)), raw).strip()
        if line.startswith("E:ID_MODEL="):
            plain = line.split("=", 1)[1].replace("_", " ").strip()
    return plain


def _lsblk_model(dev):
    try:
        full = subprocess.check_output(["lsblk", "-no", "MODEL", "/dev/" + dev],
                                       text=True, timeout=2).strip()
        return full.splitlines()[0].strip() if full else ""
    except (OSError, subprocess.SubprocessError, IndexError):
        return ""


def _full_model(dev, short):
    """Cache the untruncated model per drive instead of forking on every read.

    The 16-byte SCSI field is the cache key: swapping a drive changes it, and an
    identical replacement model is indistinguishable anyway. A miss is retried
    after ten minutes because udev may not have filled its database at boot.
    """
    key = (dev, short)
    now = time.monotonic()
    hit = _DISK_MODEL_CACHE.get(key)
    if hit is not None and (hit[1] or now - hit[0] < 600):
        return hit[1]
    full = _udev_id_model(dev) or _lsblk_model(dev)
    if len(_DISK_MODEL_CACHE) > 32:
        _DISK_MODEL_CACHE.clear()
    _DISK_MODEL_CACHE[key] = (now, full)
    return full


def disk_temperatures():
    out = []
    for path in sorted(glob.glob(P("/sys/class/hwmon/hwmon*"))):
        rel = path[len(SYS_ROOT):] if SYS_ROOT else path
        if read(rel + "/name") != "drivetemp":
            continue
        raw = read(rel + "/temp1_input", "0")
        try:
            temp = round(int(raw) / 1000.0, 1)
        except ValueError:
            temp = None
        # resolve the SCSI device (e.g. 0:0:0:0) back to a block device
        dev = ""
        try:
            target = os.path.realpath(path + "/device")
            scsi_id = target.rstrip("/").rsplit("/", 1)[-1]
            for block in sorted(glob.glob(P("/sys/block/sd*"))):
                try:
                    if os.path.realpath(block + "/device").rstrip("/").rsplit("/", 1)[-1] == scsi_id:
                        dev = Path(block).name
                        break
                except OSError:
                    continue
        except OSError:
            pass
        model = ""
        if dev:
            # scsi_device.model is a 16-byte field in the kernel; udev carries
            # the full ATA IDENTIFY string. Both are cached per drive so a
            # 10 s telemetry loop never spawns lsblk.
            model = (read("/sys/block/%s/device/model" % dev, "") or "").strip()
            if len(model) <= 16:
                model = _full_model(dev, model) or model
        out.append({"hwmon": Path(path).name, "device": dev, "model": model, "c": temp})
    return out


def _ata_port_devices():
    """Map kernel ATA port name -> block device name, using sysfs links only.

    Reading the SCSI host path under /sys/class/ata_port is more reliable than
    matching a literal '/ataN/' fragment in a resolved /sys/block path: the
    latter silently misses drives behind a PCIe SATA bridge.
    """
    found = {}
    pattern = "/sys/class/ata_port/ata*/device/host*/target*/*/block/sd*"
    for path in glob.glob(P(pattern)):
        m = re.search(r"[/\\](ata\d+)[/\\]", path)
        if m:
            found.setdefault(m.group(1), Path(path).name)
    return found


def disk_mapping(disks=None):
    """Resolve physical bays 1..4 to their block devices.

    A bay is only marked present when its ATA port really has a block device.
    The old implementation fell back to the Nth temperature sensor whenever a
    port had no match, which reported the same disk in two bays and invented
    drives in empty bays.
    """
    if disks is None:
        disks = disk_temperatures()
    disks = {d["device"]: d for d in disks if d["device"]}
    by_port = _ata_port_devices()
    mapping = []
    for n, port in enumerate(DISK_PORTS, start=1):
        dev = by_port.get(port, "")
        present = bool(dev) and os.path.exists(P("/sys/block/" + dev))
        info = disks.get(dev, {}) if present else {}
        mapping.append({"slot": n, "ata": port, "device": dev if present else "-",
                        "model": info.get("model", ""), "temp_c": info.get("c"),
                        "white": "white:disk-%d" % n, "red": "red:disk-%d" % n,
                        "trigger": port, "present": present})
    return mapping


_RATE_LOCK = threading.Lock()
_NET_LAST = {"ts": 0.0, "rx": 0, "tx": 0}
_DISK_LAST = {"ts": 0.0, "r": 0, "w": 0}


def network_rates(iface=None):
    iface = iface or BOARD["power"]["net_interface"]
    rx = read("/sys/class/net/%s/statistics/rx_bytes" % iface, "0")
    tx = read("/sys/class/net/%s/statistics/tx_bytes" % iface, "0")
    try:
        rx, tx = int(rx), int(tx)
    except ValueError:
        rx = tx = 0
    now = time.time()
    # In-memory baseline: no file writes from a 10 s telemetry loop, and the
    # lock keeps the API thread and the daemon from losing each other's sample.
    with _RATE_LOCK:
        last = _NET_LAST
        if last["ts"]:
            elapsed = max(now - last["ts"], 0.001)
            rx_rate = round(max(0, rx - last["rx"]) / elapsed / 1048576, 2)
            tx_rate = round(max(0, tx - last["tx"]) / elapsed / 1048576, 2)
        else:
            rx_rate = tx_rate = 0.0
        last.update({"ts": now, "rx": rx, "tx": tx})
    return {"interface": iface, "rx_bytes": rx, "tx_bytes": tx,
            "rx_mb_s": rx_rate, "tx_mb_s": tx_rate}


def disk_rates():
    total_read = total_write = 0
    raw = read("/proc/diskstats", "") or ""
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) >= 10 and re.match(r"^sd[a-z]+$", parts[2]):
            try:
                total_read += int(parts[5]) * 512
                total_write += int(parts[9]) * 512
            except ValueError:
                continue
    now = time.time()
    with _RATE_LOCK:
        last = _DISK_LAST
        if last["ts"]:
            elapsed = max(now - last["ts"], 0.001)
            read_rate = round(max(0, total_read - last["r"]) / elapsed / 1048576, 2)
            write_rate = round(max(0, total_write - last["w"]) / elapsed / 1048576, 2)
        else:
            read_rate = write_rate = 0.0
        last.update({"ts": now, "r": total_read, "w": total_write})
    return {"read_mb_s": read_rate, "write_mb_s": write_rate}


_DISK_IO_LAST = {}


def disk_rates_by_device():
    """Per-block-device read/write rates (MB/s) since the previous sample.

    The kernel ATA LED trigger emits sub-millisecond off-pulses with no tunable
    frequency. The daemon uses these counters to decide when a bay is active,
    then drives the white LED at a visible, configurable blink rate.
    """
    raw = read("/proc/diskstats", "") or ""
    now = time.time()
    current = {}
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) >= 10 and re.match(r"^sd[a-z]+$", parts[2]):
            try:
                current[parts[2]] = (int(parts[5]) * 512, int(parts[9]) * 512, now)
            except ValueError:
                continue
    rates = {}
    for dev, (rbytes, wbytes, ts) in current.items():
        prev = _DISK_IO_LAST.get(dev)
        if prev:
            elapsed = max(ts - prev[2], 0.001)
            rates[dev] = {"read_mb_s": max(0, rbytes - prev[0]) / elapsed / 1048576,
                          "write_mb_s": max(0, wbytes - prev[1]) / elapsed / 1048576}
        else:
            rates[dev] = {"read_mb_s": 0.0, "write_mb_s": 0.0}
        _DISK_IO_LAST[dev] = (rbytes, wbytes, ts)
    return rates


# --------------------------------------------------------------------------
# default LED profile: read-only health probes (no sysfs writes here)
# --------------------------------------------------------------------------
def systemd_state():
    """systemd's own view: running / degraded / starting / stopping / ..."""
    try:
        return subprocess.run(["systemctl", "is-system-running"], capture_output=True,
                              text=True, timeout=2).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def failed_units():
    try:
        out = subprocess.run(["systemctl", "--failed", "--no-legend", "--plain"],
                             capture_output=True, text=True, timeout=3).stdout or ""
        return [line.split()[0] for line in out.splitlines() if line.strip()]
    except (OSError, subprocess.SubprocessError, IndexError):
        return []


def shutdown_pending():
    """systemd creates /run/nologin at the start of a shutdown/reboot."""
    if os.path.exists("/run/nologin") or os.path.exists(P("/run/systemd/shutdown/scheduled")):
        return True
    return systemd_state() == "stopping"


def ipv4_addresses(iface=None):
    """IPv4 addresses of the primary NIC; no dependency on external tools."""
    iface = iface or BOARD["power"]["net_interface"]
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "dev", iface],
                             capture_output=True, text=True, timeout=2).stdout or ""
        addrs = [a for a in re.findall(r"inet\s+(\d+\.\d+\.\d+\.\d+)/", out)
                 if not a.startswith("127.")]
        if addrs:
            return addrs
    except (OSError, subprocess.SubprocessError):
        pass
    if fcntl is not None:
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            raw = fcntl.ioctl(sock.fileno(), 0x8915,
                              struct.pack("256s", iface.encode("utf-8")[:15]))
            addr = socket.inet_ntoa(raw[20:24])
            sock.close()
            if addr and not addr.startswith("127."):
                return [addr]
        except (OSError, struct.error):
            pass
    return []


def has_default_route(iface=None):
    iface = iface or BOARD["power"]["net_interface"]
    for line in (read("/proc/net/route", "") or "").splitlines()[1:]:
        parts = line.split()
        if (len(parts) >= 3 and parts[1] == "00000000" and parts[2] != "00000000"
                and (not iface or parts[0] == iface)):
            return True
    return False


def tcp_reachable(host, port=53, timeout=0.6):
    """Short TCP connect probe; used only from the daemon's health thread."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def smart_health(dev):
    """'passed' / 'failed' / 'standby' / 'unknown' from smartctl -H.

    -n standby makes smartctl skip the SMART command (exit 2) when the drive is
    asleep, so a periodic health probe can never spin up a sleeping disk.
    Drives that do answer SMART while in standby simply return 'passed'.
    """
    try:
        result = subprocess.run(["smartctl", "-n", "standby", "-H", "/dev/" + dev],
                                capture_output=True, text=True, timeout=6)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    out = (result.stdout or "") + (result.stderr or "")
    if re.search(r"STANDBY|sleep(ing)? mode", out, re.I):
        return "standby"
    if re.search(r"SMART overall-health self-assessment.*PASSED", out, re.I) or "Health Status: OK" in out:
        return "passed"
    if re.search(r"SMART overall-health self-assessment.*FAILED", out, re.I) or "FAILURE" in out:
        return "failed"
    return "unknown"


def disk_device_state(dev):
    return (read("/sys/block/%s/device/state" % dev, "") or "unknown").lower()


def cpu_memory():
    load1 = read("/proc/loadavg", "0 0 0").split()[0]
    meminfo = {}
    for line in (read("/proc/meminfo", "") or "").splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            meminfo[key] = int(value.strip().split()[0]) if value.strip().split()[0].isdigit() else 0
    total = meminfo.get("MemTotal", 0) // 1024
    available = meminfo.get("MemAvailable", 0) // 1024
    uptime = float((read("/proc/uptime", "0 0") or "0").split()[0])
    return {"load1": load1, "memory_total_mb": total, "memory_available_mb": available,
            "memory_used_mb": max(0, total - available), "uptime_seconds": int(uptime),
            "cpu_model": (read("/proc/cpuinfo", "") or "").split("model name")[-1][:80]}


def snapshot():
    soc = soc_temperatures()
    disks = disk_temperatures()
    temps = [d["c"] for d in disks if d["c"] is not None]
    soc_c = next((s["c"] for s in soc if s["name"] == "package-thermal"), (soc[0]["c"] if soc else 0))
    return {
        "ts": int(time.time()), "soc": soc, "disks": disks,
        "soc_c": soc_c, "disk_max_c": max(temps) if temps else None,
        "max_c": max([soc_c] + [t for t in temps if t is not None]),
        "fan": fan_status(), "net": network_rates(), "disk_io": disk_rates(),
        "system": cpu_memory(), "mapping": disk_mapping(disks),
    }


# --------------------------------------------------------------------------
# power: RTC / shutdown
# --------------------------------------------------------------------------
def rtc_status():
    path = BOARD["power"]["wakealarm"]
    value = read(path, "")
    epoch = int(value) if value and value.isdigit() else 0
    return {"rtc": read("/sys/class/rtc/rtc0/name", "rtc-hym8563"),
            "wakealarm_epoch": epoch,
            "wakealarm_local": datetime.datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M:%S") if epoch else None,
            "writable": os.access(P(path), os.W_OK)}


def rtc_set(epoch):
    require_model()
    path = BOARD["power"]["wakealarm"]
    write(path, "0")
    write(path, int(epoch))
    actual = read(path, "")
    if actual != str(int(epoch)):
        raise HWError("RTC wakealarm 回读失败 (%s)" % actual)
    return rtc_status()


def rtc_clear():
    require_model()
    write(BOARD["power"]["wakealarm"], "0")
    return rtc_status()


def next_wake_epoch(days, hhmm):
    """Next matching weekday/time; days are 0=Mon .. 6=Sun."""
    hour, minute = [int(x) for x in hhmm.split(":")]
    now = datetime.datetime.now()
    for offset in range(0, 8):
        candidate = now + datetime.timedelta(days=offset)
        if candidate.weekday() not in days:
            continue
        target = candidate.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if target > now:
            return int(target.timestamp())
    return None


def power_action(action):
    """Shutdown/reboot. The caller must have verified a single-use nonce."""
    if action not in ("shutdown", "reboot"):
        raise HWError("不支持的电源操作")
    require_model()
    cmd = ["systemctl", "poweroff", "--no-block"] if action == "shutdown" else ["systemctl", "reboot", "--no-block"]
    log("WARN", "power.action", "执行电源操作", action=action)
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"scheduled": True, "action": action}


def power_status():
    return {"rtc": rtc_status(),
            "ac_recovery": {"supported": False, "reason": "ARM 平台无 BIOS/EC，来电恢复由硬件决定"},
            "bios": {"supported": False}, "shutdown": {"supported": True, "reboot": True}}


# --------------------------------------------------------------------------
# diagnostics
# --------------------------------------------------------------------------
def diagnostics():
    lines = ["DH4300 Plus Control diagnostic bundle",
             "generated_at=%s" % datetime.datetime.now().isoformat(timespec="seconds"),
             "", "===== model ====="]
    lines += ["%s=%s" % (k, v) for k, v in model_info().items() if k != "capabilities"]
    lines += ["", "===== capabilities ====="] + ["%s=%s" % kv for kv in BOARD["capabilities"].items()]
    lines += ["", "===== leds ====="]
    for name in LED_SYSFS:
        lines.append("%s brightness=%s max=%s trigger=%s" % (
            name, led_brightness(name), led_max_brightness(name), led_current_trigger(name)))
    lines += ["", "===== fan =====", json.dumps(fan_status(), ensure_ascii=False)]
    lines += ["", "===== snapshot =====", json.dumps(snapshot(), ensure_ascii=False)]
    lines += ["", "===== power =====", json.dumps(power_status(), ensure_ascii=False)]
    lines += ["", "===== recent logs ====="]
    try:
        lines += (LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-120:])
    except OSError:
        lines.append("<no logs>")
    return "\n".join(lines) + "\n"


def tail_logs(lines=200, level=None):
    try:
        data = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        data = []
    if level and level.lower() != "all":
        data = [line for line in data if "[%s]" % level.upper() in line]
    try:
        limit = int(lines)
    except (TypeError, ValueError):
        limit = 200
    return "\n".join(data[-max(20, min(1000, limit)):])


def restore_defaults():
    if not model_supported():
        log("WARN", "service.restore_skipped", "机型不匹配，跳过 LED/风扇恢复")
        return {"ok": False, "unsupported": True, "errors": [], "fan_restored_pwm": None}
    result = apply_led_defaults()
    result["fan_restored_pwm"] = fan_restore_kernel()
    log("INFO", "service.restore", "已恢复内核默认灯光与风扇策略", ok=result["ok"])
    return result


def check():
    return {"model": model_info(), "leds": leds_status(), "fan": fan_status(),
            "snapshot": snapshot(), "power": power_status()}


def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--restore", action="store_true")
    parser.add_argument("--selftest", action="store_true")
    args = parser.parse_args()
    if args.check:
        print(json.dumps(check(), ensure_ascii=False, indent=2))
    elif args.restore:
        print(json.dumps(restore_defaults(), ensure_ascii=False, indent=2))
    elif args.selftest:
        require_model()
        print(json.dumps(leds_status(), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(model_info(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
