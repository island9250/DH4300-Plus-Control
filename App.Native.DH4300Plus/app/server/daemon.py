#!/usr/bin/env python3
"""DH4300 Plus Control service: LED effects, fan policy, telemetry, schedules.

One process owns all hardware writes. CGI/API requests only change settings and
signal this process, so two writers can never fight over the same sysfs node.
"""
import datetime
import json
import math
import os
import secrets
try:
    import fcntl
except ImportError:
    fcntl = None
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import api_server
import dh4300 as hw
import settings as cfg
import service

VAR_DIR = hw.VAR_DIR
PID_FILE = VAR_DIR / "run" / "daemon.pid"
HISTORY_FILE = service.HISTORY_FILE
SHUTDOWN_MARKER = VAR_DIR / "run" / "shutdown.done"
DEBUG_API_TOKEN_FILE = VAR_DIR / "run" / "api.token"

_stop = False
_reload = False
_cfg = None
_last_brightness = {}
_last_trigger = {}
_fan_forced = False
_governor_disabled = False
_last_fan_write = 0.0
_last_sample = 0.0
_last_schedule = 0.0
_activity_rates = {"disk": 0.0, "net": 0.0}
_pwm_phase_start = time.monotonic()
_disk_activity = {}
_disk_dev_map = {}
_last_disk_sample = 0.0
_last_map_refresh = 0.0
# Default-profile health snapshot, refreshed by a background probe thread so
# slow checks (systemctl / TCP / smartctl) never stall the LED PWM loop.
_health = {"system": {"state": "normal"}, "network": {"state": "lan"},
           "disks": {}, "ts": 0}
_smart_cache = {}
_internet_miss = 99


def _local_api_enabled():
    """The loopback HTTP API is a debug aid, never the production entry point.

    Everything the UI needs is served by app/ui/api.cgi through the fnOS
    gateway, where nginx enforces the NAS login session. Keeping a second,
    unauthenticated door open on 127.0.0.1 was an avoidable local attack
    surface, so it now needs an explicit opt-in.
    """
    return (os.environ.get("DH4300_LOCAL_API") or "").strip().lower() in (
        "1", "true", "yes", "on")


def _local_api_token():
    """Shared secret for the debug listener: env override or a 0600 file."""
    token = (os.environ.get("DH4300_API_TOKEN") or "").strip()
    if token:
        return token
    token = secrets.token_urlsafe(24)
    try:
        DEBUG_API_TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(DEBUG_API_TOKEN_FILE), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(token + "\n")
    except OSError as exc:
        hw.log("WARN", "service.token_failed", str(exc))
    return token


def _num(value, default, low=None, high=None):
    """Clamp user-supplied numbers so one bad value cannot stop the LED loop."""
    try:
        result = float(value)
    except (TypeError, ValueError):
        result = float(default)
    if low is not None:
        result = max(low, result)
    if high is not None:
        result = min(high, result)
    return result


def on_signal(signum, frame):
    global _stop, _reload
    if signum in (signal.SIGTERM, signal.SIGINT):
        _stop = True
    elif signum == signal.SIGHUP:
        _reload = True


def sample_disk_activity(now):
    """Remember when each bay last saw read or write traffic."""
    global _last_disk_sample, _last_map_refresh, _disk_dev_map
    # Always sampled: both the legacy smart mode and the new default profile
    # need per-bay activity to blink the white LED.
    if now - _last_map_refresh > 5.0:
        try:
            _disk_dev_map = {m["slot"]: m["device"] for m in hw.disk_mapping()
                             if m.get("device") and m["device"] != "-"}
        except (OSError, KeyError, TypeError) as exc:
            hw.log("WARN", "disk.map_failed", str(exc))
        _last_map_refresh = now
    if now - _last_disk_sample < 0.1:
        return
    _last_disk_sample = now
    try:
        rates = hw.disk_rates_by_device()
    except (OSError, ValueError) as exc:
        hw.log("WARN", "disk.rates_failed", str(exc))
        return
    threshold = max(0.05, float(_cfg["activity"].get("min_disk_mb", 0.5)))
    hold = _num(_cfg["activity"].get("hold_seconds", 0.4), 0.4, 0.1, 10)
    for slot, dev in _disk_dev_map.items():
        r = rates.get(dev, {}).get("read_mb_s", 0.0)
        w = rates.get(dev, {}).get("write_mb_s", 0.0)
        entry = _disk_activity.setdefault(int(slot), {"last": 0.0})
        if r > threshold or w > threshold:
            if now - entry["last"] > hold:
                # New burst: restart the phase here so every burst opens with
                # the same immediate dark pulse.
                entry["since"] = now
                entry["tail"] = None
            entry["last"] = now


def _blink(now, item=None):
    """Visible square wave; a per-lamp period (seconds) overrides global Hz."""
    cycle = _blink_cycle(item)
    return 1 if (now - _pwm_phase_start) % cycle < cycle / 2 else 0


def _blink_cycle(item=None):
    """Blink cycle in seconds: a per-lamp period wins over the global Hz."""
    period = _num((item or {}).get("period"), 0, 0, 10)
    if period > 0:
        return max(0.2, period)
    hz = _num(_cfg["activity"].get("blink_hz", 2.0), 2.0, 1, 8)
    return 1.0 / hz


def _disk_blink(slot, now, item=None):
    """Idle: white LED stays on. Active: blink anchored to this bay's own burst.

    The phase origin is the moment the bay was first seen active, not the
    process-wide _pwm_phase_start, so the first reaction is always a dark pulse
    instead of waiting for the shared phase (which used to add up to a full
    half-cycle of delay and made identical bursts look different).

    When the hold window expires in the middle of a dark pulse the pulse is
    allowed to finish; cutting it there produced 20-150 ms fragments that read
    as a twitch rather than a blink.
    """
    act = _disk_activity.get(slot)
    if not act:
        return 1
    hold = _num(_cfg["activity"].get("hold_seconds", 0.4), 0.4, 0.1, 10)
    cycle = _blink_cycle(item)
    half = cycle / 2.0
    since = act.get("since") or _pwm_phase_start

    def lit(at):
        return (at - since) % cycle >= half

    if now - act["last"] <= hold:
        return 1 if lit(now) else 0
    tail = act.get("tail")
    if tail is None:
        # First frame after the hold window: keep a running dark pulse whole.
        if lit(now):
            act["tail"] = 0.0
            return 1
        act["tail"] = since + ((now - since) // cycle) * cycle + half
        return 0
    if tail and now < tail:
        return 0
    return 1


def compute_health():
    """Probe system / network / disk state and publish a JSON snapshot."""
    global _health, _internet_miss
    conf = (_cfg or {}).get("health", {})
    iface = conf.get("iface") or hw.BOARD["power"]["net_interface"]
    hosts = conf.get("internet_hosts") or ["223.5.5.5", "114.114.114.114"]
    if not isinstance(hosts, (list, tuple)):
        hosts = ["223.5.5.5", "114.114.114.114"]
    port = int(_num(conf.get("internet_port", 53), 53, 1, 65535))
    timeout = _num(conf.get("internet_timeout", 0.6), 0.6, 0.1, 10)
    boot_seconds = _num(conf.get("boot_seconds", 120), 120, 0, 3600)
    critical_temp = _num(conf.get("critical_temp_c", 90), 90, 30, 150)
    fault_on_degraded = bool(conf.get("fault_on_degraded", False))
    units = conf.get("critical_units")
    critical_units = set(units) if isinstance(units, (list, tuple)) else set()
    now = time.monotonic()

    # ---- system ---------------------------------------------------------
    sd = hw.systemd_state()
    try:
        uptime = float((hw.read("/proc/uptime", "0 0") or "0").split()[0])
    except (ValueError, IndexError):
        uptime = 0.0
    reason = ""
    failed = []
    if sd == "starting" or uptime < boot_seconds:
        sys_state = "booting"
    elif sd == "stopping" or hw.shutdown_pending():
        sys_state = "shutting_down"
    elif sd in ("maintenance", "offline"):
        sys_state, reason = "fault", "systemd=" + sd
    elif sd == "degraded" and fault_on_degraded:
        sys_state, reason = "fault", "systemd=degraded"
    else:
        failed = hw.failed_units()
        hit = [u for u in failed if u in critical_units]
        if hit:
            sys_state, reason = "fault", "关键服务失败：" + ",".join(hit)
        else:
            try:
                temps = [s["c"] for s in hw.soc_temperatures()] + \
                        [d["c"] for d in hw.disk_temperatures() if d["c"] is not None]
            except (OSError, ValueError, KeyError, TypeError):
                temps = []
            if temps and max(temps) >= critical_temp:
                sys_state, reason = "fault", "温度 %.0f°C ≥ %.0f°C" % (max(temps), critical_temp)
            else:
                sys_state = "normal"

    # ---- network --------------------------------------------------------
    addrs = hw.ipv4_addresses(iface)
    oper = (hw.read("/sys/class/net/%s/operstate" % iface, "") or "").strip()
    carrier = (hw.read("/sys/class/net/%s/carrier" % iface, "1") or "1").strip()
    has_route = hw.has_default_route(iface)
    if not addrs or oper == "down" or carrier == "0":
        net_state = "none"
    elif not has_route:
        net_state = "lan"
    else:
        reachable = any(hw.tcp_reachable(host, port, timeout) for host in hosts)
        _internet_miss = 0 if reachable else _internet_miss + 1
        net_state = "internet" if (reachable or _internet_miss < 2) else "lan"

    # ---- disks ----------------------------------------------------------
    disks = {}
    hold = max(0.1, float(_cfg["activity"].get("hold_seconds", 0.4)))
    for m in hw.disk_mapping():
        slot = int(m["slot"])
        dev = m["device"] or ""
        present = bool(dev) and dev != "-" and os.path.exists(hw.P("/sys/block/" + dev))
        state = hw.disk_device_state(dev) if present else "absent"
        smart = _smart_cache.get(dev, "unknown")
        fault = bool(present and (state not in ("running", "unknown") or smart == "failed"))
        act = _disk_activity.get(slot)
        active = bool(act and now - act["last"] <= hold)
        smart_label = {"passed": "正常", "failed": "异常",
                       "standby": "已休眠，跳过", "unknown": "未知"}.get(smart, "未知")
        disks[str(slot)] = {"present": present, "device": dev, "state": state,
                            "smart": smart, "smart_label": smart_label,
                            "fault": fault, "active": active,
                            "model": m.get("model", "")}

    snapshot = {
        "ts": int(time.time()),
        "system": {"state": sys_state, "systemd": sd, "uptime": int(uptime),
                   "reason": reason, "failed_units": failed if sys_state == "fault" else []},
        "network": {"state": net_state, "interface": iface, "addresses": addrs,
                    "default_route": has_route},
        "disks": disks,
    }
    _health = snapshot
    try:
        path = service.HEALTH_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(snapshot), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def health_worker():
    """Slow probes run off the LED loop; smartctl is checked once a minute."""
    global _smart_cache
    last_smart = 0.0
    while not _stop:
        conf = (_cfg or {}).get("health", {})
        interval = max(3.0, float(conf.get("internet_interval", 10)))
        smart_interval = max(30.0, float(conf.get("smart_interval", 60)))
        try:
            if time.monotonic() - last_smart >= smart_interval:
                last_smart = time.monotonic()
                cache = {}
                for m in hw.disk_mapping():
                    dev = m["device"]
                    if dev and dev != "-" and os.path.exists(hw.P("/sys/block/" + dev)):
                        cache[dev] = hw.smart_health(dev)
                _smart_cache = cache
            compute_health()
        except Exception as exc:  # a probe must never stop the LED loop
            hw.log("WARN", "health.probe_failed", str(exc))
        for _ in range(int(interval * 10)):
            if _stop:
                break
            time.sleep(0.1)


def _default_group(group, now, item):
    """Default profile lamp behaviour: return (white, red) brightness."""
    health = _health
    if group == "power":
        state = health.get("system", {}).get("state", "normal")
        if state == "fault":
            return (0, 1)                        # system fault -> red steady
        if state in ("booting", "shutting_down"):
            return (_blink(now, item), 0)        # boot / reboot / shutdown -> white blink
        return (1, 0)                           # normal -> white steady
    if group == "lan":
        state = health.get("network", {}).get("state", "lan")
        if state == "none":
            return (0, 1)                        # no IP -> red steady
        if state == "lan":
            return (_blink(now, item), 0)        # LAN only -> white blink
        return (1, 0)                           # internet reachable -> white steady
    slot = int(group[4:])
    info = health.get("disks", {}).get(str(slot), {})
    if not info.get("present", True):
        return (0, 0)                           # empty bay -> off
    if info.get("fault"):
        return (0, 1)                           # disk fault -> red steady
    return (_disk_blink(slot, now, item), 0)    # idle white steady, read/write blink


def _steady_group(group):
    """'on' profile: every white LED steady; empty bays / IP-less LAN go dark."""
    health = _health
    if group == "lan" and health.get("network", {}).get("state") == "none":
        return (0, 0)
    if group.startswith("disk"):
        info = health.get("disks", {}).get(str(int(group[4:])), {})
        if info and not info.get("present", True):
            return (0, 0)
    return (1, 0)


def _default_brightness(value, item, now):
    """Software PWM dimming also applies to the automatic profile."""
    if not value:
        return 0
    duty = _num(item.get("brightness", 100), 100, 0, 100) / 100.0
    if duty >= 1.0:
        return 1
    phase = (now - _pwm_phase_start) % 0.04
    return 1 if phase < 0.04 * duty else 0


def _led_desired(name, group, item, mode, now):
    """Return (trigger, brightness) for one sysfs LED name."""
    disk_index = int(group[4:]) if group.startswith("disk") else None
    if mode == "on":
        # Global "on" must still respect empty bays, otherwise pressing
        # 「开启全部」 lights up LEDs for slots with no drive installed.
        white, red = _steady_group(group)
        return ("none", white if name.startswith("white:") else red)
    elif mode == "off":
        color, effect = "off", "steady"
    else:
        # Both "smart" and "custom" are driven by the per-lamp configuration.
        if not item.get("enabled", True):
            return ("none", 0)                                  # off: all dark
        if item.get("smart"):
            # Smart locks every lamp to the automatic default profile.
            white, red = _default_group(group, now, {})
            value = white if name.startswith("white:") else red
            return ("none", _default_brightness(value, {}, now))
        if not item.get("custom"):
            # On: fixed white steady, red off; empty bay / no IP -> dark.
            white, red = _steady_group(group)
            return ("none", white if name.startswith("white:") else red)
        # Custom: the full user profile (colour / effect / brightness / period).
        effect = item.get("effect", "default")
        if effect == "default":
            white, red = _default_group(group, now, item)
            value = white if name.startswith("white:") else red
            return ("none", _default_brightness(value, item, now))
        color = item.get("color", "white")

    if effect == "ata" and disk_index:
        port = (hw.DISK_PORTS[disk_index - 1]
                if 0 < disk_index <= len(hw.DISK_PORTS) else "ata%d" % disk_index)
        return (port, None) if name.startswith("white:") else ("none", 0)
    if effect == "activity":
        rate = _activity_rates["net"] if group in ("lan", "power") else _activity_rates["disk"]
        if group in ("lan", "power"):
            threshold = _num(_cfg["activity"].get("net_threshold_mb", 50), 50, 0, 1000)
        else:
            threshold = _num(_cfg["activity"].get("disk_threshold_mb", 20), 20, 0, 1000)
        if not _cfg["activity"].get("enabled", True) or rate < max(threshold, 0.1):
            effect = "steady"
        else:
            effect = "blink"
            max_hz = _num(_cfg["activity"].get("max_hz", 4), 4, 1, 8)
            item = dict(item, period=max(0.25, 1.0 / max(1, min(8, max_hz))))

    colors = {"off": (0, 0), "white": (1, 0), "red": (0, 1), "both": (1, 1)}
    white, red = colors.get(color, (1, 0))
    base = white if name.startswith("white:") else red
    if base == 0:
        return ("none", 0)

    duty = _num(item.get("brightness", 100), 100, 0, 100) / 100.0
    custom_period = _num(item.get("period"), 0, 0, 10)
    period = custom_period if custom_period > 0 else 4.0
    phase = (now - _pwm_phase_start) % period
    if effect == "breathe":
        duty *= 0.5 - 0.5 * math.cos(2 * math.pi * phase / period)
    elif effect == "blink":
        duty = duty if phase < period / 2 else 0
    # software PWM: 40 ms period, 25 Hz, write only on state changes
    pwm_phase = (now - _pwm_phase_start) % 0.04
    return ("none", 1 if pwm_phase < 0.04 * duty else 0)


def apply_leds(now):
    global _last_trigger, _last_brightness
    sample_disk_activity(now)
    mode = _cfg["mode"]["global"]
    for group, mapping in hw.LEDS.items():
        item = _cfg["leds"].get(group, {})
        for color, name in mapping.items():
            try:
                trigger, brightness = _led_desired(name, group, item, mode, now)
                if _last_trigger.get(name) != trigger:
                    if trigger not in hw.led_triggers(name):
                        trigger = "none"
                    if _last_trigger.get(name) != trigger:
                        hw.led_set_trigger(name, trigger)
                        _last_trigger[name] = trigger
                if trigger == "none" and brightness is not None and _last_brightness.get(name) != brightness:
                    hw.led_set_brightness(name, brightness)
                    _last_brightness[name] = brightness
            except hw.HWError as exc:
                hw.log("WARN", "led.write_failed", str(exc), led=name)


def apply_fan(now):
    global _fan_forced, _last_fan_write, _governor_disabled
    fan = _cfg["fan"]
    interval = min(1.0, _num(fan.get("interval", 2), 2, 0.25, 60))
    if now - _last_fan_write < interval:
        return
    _last_fan_write = now
    mode = fan.get("mode", "kernel")
    if mode == "kernel":
        if _governor_disabled:
            hw.thermal_governor(True)
            _governor_disabled = False
            hw.fan_restore_kernel()
            hw.log("INFO", "fan.kernel_restored", "已恢复内核温控 governor")
        return
    if not _governor_disabled:
        _governor_disabled = hw.thermal_governor(False)
        hw.log("INFO", "fan.governor_paused", "用户态风扇策略启用，暂停 zone0 governor",
               ok=_governor_disabled)
    try:
        status = hw.fan_status()
        if not status["available"]:
            return
        temps = [s["c"] for s in hw.soc_temperatures()] + \
                [d["c"] for d in hw.disk_temperatures() if d["c"] is not None]
        temp = max(temps) if temps else 0
        force_full = _num(fan.get("force_full_temp", 75), 75, 20, 120)
        release = min(_num(fan.get("release_temp", 70), 70, 20, 120), force_full - 1)
        if temp >= force_full:
            _fan_forced = True
        elif temp < release:
            _fan_forced = False
        if _fan_forced:
            target = 255
        elif mode == "fixed":
            target = int(_num(fan.get("fixed_pwm", 128), 128, 0, 255))
        else:
            target = hw.curve_pwm(temp, fan.get("curve", []),
                                  int(_num(fan.get("min_pwm", 72), 72, 0, 255)), force_full)
        # Below the fan's start threshold a duty cycle is a stall, not a slow
        # spin; writing 0 keeps the tach, the config and the log in agreement.
        target = hw.fan_floor(max(0, min(255, int(target))))
        if status["pwm"] != target:
            hw.fan_set_pwm(target)
            hw.log("INFO", "fan.write", "风扇 PWM 已写入", pwm=target, temp=temp, mode=mode)
    except hw.HWError as exc:
        hw.log("WARN", "fan.write_failed", str(exc))


def sample(now):
    global _last_sample
    interval = int(_num(_cfg["monitor"].get("interval", 10), 10, 2, 3600))
    if now - _last_sample < interval:
        return
    _last_sample = now
    try:
        snap = hw.snapshot()
        _activity_rates["disk"] = snap["disk_io"]["read_mb_s"] + snap["disk_io"]["write_mb_s"]
        _activity_rates["net"] = snap["net"]["rx_mb_s"] + snap["net"]["tx_mb_s"]
        entry = {"ts": snap["ts"], "soc_c": snap["soc_c"], "disk_max_c": snap["disk_max_c"],
                 "fan_rpm": snap["fan"]["rpm"], "fan_pwm": snap["fan"]["pwm"],
                 "rx_mb_s": snap["net"]["rx_mb_s"], "tx_mb_s": snap["net"]["tx_mb_s"]}
        history = service.read_history()
        history.append(entry)
        limit = int(_num(_cfg["monitor"].get("history", 180), 180, 10, 10000))
        history = history[-limit:]
        VAR_DIR.mkdir(parents=True, exist_ok=True)
        tmp = HISTORY_FILE.with_name(HISTORY_FILE.name + ".tmp")
        tmp.write_text(json.dumps(history), encoding="utf-8")
        tmp.replace(HISTORY_FILE)
    except (OSError, ValueError, KeyError) as exc:
        hw.log("WARN", "sample.failed", str(exc))


def schedule(now):
    global _last_schedule
    if now - _last_schedule < 30:
        return
    _last_schedule = now
    power = _cfg["power"]
    try:
        if power.get("rtc_enabled"):
            epoch = hw.next_wake_epoch(power.get("days", []), power.get("wake_time", "07:30"))
            current = hw.rtc_status().get("wakealarm_epoch", 0)
            if epoch and abs(epoch - current) > 60:
                hw.rtc_set(epoch)
                hw.log("INFO", "rtc.scheduled", "已设置下次唤醒", epoch=epoch)
    except hw.HWError as exc:
        hw.log("WARN", "rtc.schedule_failed", str(exc))
    if power.get("shutdown_enabled"):
        hhmm = datetime.datetime.now().strftime("%H:%M")
        today = datetime.date.today().isoformat()
        try:
            done = SHUTDOWN_MARKER.read_text(encoding="utf-8").strip() if SHUTDOWN_MARKER.exists() else ""
        except OSError:
            done = ""
        if hhmm == power.get("shutdown_time") and done != today:
            try:
                SHUTDOWN_MARKER.write_text(today, encoding="utf-8")
                hw.log("WARN", "power.scheduled_shutdown", "执行定时关机")
                subprocess.Popen(["systemctl", "poweroff", "--no-block"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError as exc:
                hw.log("ERROR", "power.shutdown_failed", str(exc))


def main():
    global _cfg, _reload, _stop, _governor_disabled, _last_fan_write
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGHUP, on_signal)
    VAR_DIR.joinpath("run").mkdir(parents=True, exist_ok=True)
    VAR_DIR.joinpath("log").mkdir(parents=True, exist_ok=True)
    # A global lock keeps exactly one writer of LED/PWM sysfs nodes even when
    # fnOS App Center and a manual start race, or the var/ symlink changes.
    instance_lock = None
    if fcntl is not None:
        try:
            lock_dir = Path("/run") / hw.APP_NAME
            lock_dir.mkdir(parents=True, exist_ok=True)
            instance_lock = open(str(lock_dir / "instance.lock"), "w")
            fcntl.flock(instance_lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            instance_lock.write(str(os.getpid()) + "\n")
            instance_lock.flush()
        except OSError as exc:
            hw.log("WARN", "service.duplicate", "已有实例运行，本次启动退出", error=str(exc))
            print("daemon already running; exiting", flush=True)
            return
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    _cfg = cfg.load()
    # Hard gate: on any other board the process must never touch sysfs, start
    # the API server or run LED/fan/schedule loops. It stays alive only so fnOS
    # can query the service status; the web UI shows an uninstall notice.
    model = hw.model_info()
    if not model["supported"]:
        hw.log("WARN", "service.unsupported", "机型不匹配，禁用全部硬件操作与 API 服务",
               model=model["model"], compatible=model["compatible"])
        while not _stop:
            time.sleep(1)
            if _reload:
                _reload = False
        try:
            PID_FILE.unlink(missing_ok=True)
        except (OSError, TypeError):
            pass
        return
    # Recover from an unclean exit that may have left zone0 disabled.
    hw.thermal_governor(True)
    threading.Thread(target=health_worker, name="health-probe", daemon=True).start()
    server = None
    if _local_api_enabled():
        try:
            server = api_server.serve_thread(25089, token=_local_api_token())
            hw.log("INFO", "service.debug_api", "本机调试接口已启用（需 X-DH4300-Token）",
                   pid=os.getpid(), port=25089)
        except OSError as exc:
            hw.log("WARN", "service.port_unavailable", str(exc), port=25089)
    hw.log("INFO", "service.started", "服务已启动（对外仅飞牛统一网关）", pid=os.getpid(),
           model=hw.model_info()["model"])

    last_mode = _cfg["fan"]["mode"]
    hw.log("INFO", "service.config", "配置已加载", led_mode=_cfg["mode"]["global"], fan_mode=last_mode)
    while not _stop:
        now = time.monotonic()
        apply_leds(now)
        apply_fan(now)
        sample(now)
        schedule(now)
        time.sleep(0.02)
        if _reload:
            _reload = False
            previous_fan_mode = last_mode
            _cfg = cfg.load()
            last_mode = _cfg["fan"]["mode"]
            _last_brightness.clear()
            _last_trigger.clear()
            _last_fan_write = 0.0
            if previous_fan_mode != "kernel" and last_mode == "kernel":
                hw.fan_restore_kernel()
                _governor_disabled = False
            hw.log("INFO", "service.reloaded", "配置已重新加载", fan_mode=last_mode)

    hw.log("INFO", "service.stopping", "服务停止，交还内核控制")
    try:
        hw.restore_defaults()
    except hw.HWError as exc:
        hw.log("WARN", "service.restore_failed", str(exc))
    if server:
        server.shutdown()
    for path in (PID_FILE, DEBUG_API_TOKEN_FILE):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


if __name__ == "__main__":
    main()
