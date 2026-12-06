#!/usr/bin/env python3
"""Thread-safe JSON settings for DH4300 Plus Control."""
import copy
import json
import os
import tempfile
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None

HERE = Path(__file__).resolve().parent
APP_NAME = "App.Native.DH4300Plus"
VAR_DIR = Path(os.environ.get("TRIM_PKGVAR") or ("/var/apps/" + APP_NAME + "/var"))
SETTINGS_FILE = VAR_DIR / "settings.json"
LOCK_FILE = VAR_DIR / "settings.lock"
DEFAULTS = json.loads((HERE / "default_settings.json").read_text(encoding="utf-8"))


def _merge(base, patch):
    out = copy.deepcopy(base)
    for key, value in (patch or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load():
    try:
        raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    merged = _merge(DEFAULTS, raw)
    # v1 -> v2: older profiles had no per-lamp on/off switch and used the
    # "steady" effect as the built-in behaviour. Adopt the new auto profile.
    if int(raw.get("schema", 1)) < 2:
        old_leds = raw.get("leds") if isinstance(raw.get("leds"), dict) else {}
        for name, item in merged["leds"].items():
            old = old_leds.get(name) if isinstance(old_leds.get(name), dict) else {}
            if "enabled" not in old:
                item["enabled"] = True
            if old.get("effect") in (None, "steady"):
                item["effect"] = "default"
                item["period"] = 0  # follow the global blink frequency
    return merged


def save(data):
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    merged = _merge(DEFAULTS, data)
    merged["schema"] = DEFAULTS["schema"]
    payload = json.dumps(merged, ensure_ascii=False, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix="settings-", dir=str(VAR_DIR))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, str(SETTINGS_FILE))
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def update(patch):
    VAR_DIR.mkdir(parents=True, exist_ok=True)
    with open(str(LOCK_FILE), "a+") as lock:
        if fcntl:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        current = load()
        merged = _merge(current, patch)
        save(merged)
        if fcntl:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    return merged


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _in_range(value, low, high):
    return _is_number(value) and low <= value <= high


def validate(patch):
    """Reject unknown sections and values that could crash the daemon."""
    if not isinstance(patch, dict):
        return "settings patch must be an object"
    allowed = {"schema", "mode", "leds", "activity", "fan", "power", "monitor", "health"}
    for section in patch:
        if section not in allowed:
            return "unknown settings section: %s" % section

    mode_cfg = patch.get("mode")
    if mode_cfg is not None and not isinstance(mode_cfg, dict):
        return "mode must be an object"
    mode = (mode_cfg or {}).get("global")
    if mode is not None and mode not in ("on", "off", "smart", "custom"):
        return "invalid global mode"

    fan = patch.get("fan")
    if fan is not None:
        if not isinstance(fan, dict):
            return "fan must be an object"
        fan_mode = fan.get("mode")
        if fan_mode is not None and fan_mode not in ("kernel", "fixed", "curve"):
            return "invalid fan mode"
        pwm = fan.get("fixed_pwm")
        if pwm is not None and (not isinstance(pwm, int) or isinstance(pwm, bool)
                                or not 0 <= pwm <= 255):
            return "fixed_pwm must be 0..255"
        for key, low, high in (("min_pwm", 0, 255), ("force_full_temp", 20, 120),
                               ("release_temp", 20, 120), ("interval", 0.5, 60)):
            if key in fan and not _in_range(fan[key], low, high):
                return "%s out of range" % key
        curve = fan.get("curve")
        if curve is not None:
            if not isinstance(curve, list) or not 2 <= len(curve) <= 32:
                return "curve must contain 2..32 points"
            for point in curve:
                if (not isinstance(point, (list, tuple)) or len(point) < 2
                        or not _in_range(point[0], 0, 120) or not _in_range(point[1], 0, 255)):
                    return "curve points must be [temp, pwm]"

    leds = patch.get("leds")
    if leds is not None:
        if not isinstance(leds, dict):
            return "leds must be an object"
        for name, cfg in leds.items():
            if name not in DEFAULTS["leds"]:
                return "unknown led: %s" % name
            if not isinstance(cfg, dict):
                return "led %s must be an object" % name
            if cfg.get("color") not in (None, "off", "white", "red", "both"):
                return "invalid led color"
            if cfg.get("effect") not in (None, "default", "steady", "breathe", "blink", "activity", "ata"):
                return "invalid led effect"
            for key in ("enabled", "smart", "custom"):
                if key in cfg and not isinstance(cfg[key], bool):
                    return "%s must be a boolean" % key
            br = cfg.get("brightness")
            if br is not None and (not isinstance(br, int) or isinstance(br, bool)
                                   or not 0 <= br <= 100):
                return "brightness must be 0..100"
            period = cfg.get("period")
            if period is not None and not _in_range(period, 0, 10):
                return "period must be 0..10 seconds"

    activity = patch.get("activity")
    if activity is not None:
        if not isinstance(activity, dict):
            return "activity must be an object"
        if "enabled" in activity and not isinstance(activity["enabled"], bool):
            return "enabled must be a boolean"
        for key, low, high in (("disk_threshold_mb", 0, 1000), ("net_threshold_mb", 0, 1000),
                               ("max_hz", 1, 8), ("blink_hz", 1, 8),
                               ("min_disk_mb", 0, 100), ("hold_seconds", 0.1, 10)):
            if key in activity and not _in_range(activity[key], low, high):
                return "%s out of range" % key

    monitor = patch.get("monitor")
    if monitor is not None:
        if not isinstance(monitor, dict):
            return "monitor must be an object"
        if "interval" in monitor and not _in_range(monitor["interval"], 2, 3600):
            return "monitor interval out of range"
        if "history" in monitor and (not isinstance(monitor["history"], int)
                                     or isinstance(monitor["history"], bool)
                                     or not 10 <= monitor["history"] <= 10000):
            return "monitor history out of range"

    health = patch.get("health")
    if health is not None:
        if not isinstance(health, dict):
            return "health must be an object"
        if "fault_on_degraded" in health and not isinstance(health["fault_on_degraded"], bool):
            return "fault_on_degraded must be a boolean"
        hosts = health.get("internet_hosts")
        if hosts is not None and (not isinstance(hosts, list) or not 1 <= len(hosts) <= 8
                                  or any(not isinstance(h, str) or not h for h in hosts)):
            return "internet_hosts must be a list of hosts"
        units = health.get("critical_units")
        if units is not None and (not isinstance(units, list)
                                  or any(not isinstance(u, str) for u in units)):
            return "critical_units must be a list of unit names"
        if "internet_port" in health and (not isinstance(health["internet_port"], int)
                                          or isinstance(health["internet_port"], bool)
                                          or not 1 <= health["internet_port"] <= 65535):
            return "internet_port out of range"
        for key, low, high in (("internet_timeout", 0.1, 10), ("internet_interval", 3, 600),
                               ("smart_interval", 30, 3600), ("boot_seconds", 0, 3600),
                               ("critical_temp_c", 30, 150)):
            if key in health and not _in_range(health[key], low, high):
                return "%s out of range" % key
        iface = health.get("iface")
        if iface is not None and (not isinstance(iface, str) or not iface or len(iface) > 15):
            return "iface must be a network interface name"
    return None
