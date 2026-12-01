"""设备列表：安卓走 adb，iOS 走 tidevice（没有就退到 go-ios）"""
import json
import shutil
import subprocess


def _run(cmd, timeout=6):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return (p.stdout or "").strip()
    except Exception:
        return ""


def android_devices():
    out = _run(["adb", "devices", "-l"])
    res = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        extra = {}
        for p in parts[2:]:
            if ":" in p:
                k, v = p.split(":", 1)
                extra[k] = v
        res.append({
            "platform": "android",
            "id": serial,
            "name": (extra.get("model") or serial).replace("_", " "),
            "detail": extra.get("product", ""),
            "state": state,          # device / offline / unauthorized
        })
    return res


def _pick(d, *keys):
    for k in keys:
        v = d.get(k)
        if v:
            return str(v)
    return ""


def _ios_items(cmd):
    raw = _run(cmd)
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except Exception:
        return []
    return data if isinstance(data, list) else (data.get("deviceList") or [])


def ios_devices():
    """
    tidevice 优先（没配对成功时它会漏设备），再拿 go-ios 补一遍，按 udid 去重

    两边取并集而不是二选一：tidevice 的 json 要逐台读 name，个别机器在锁屏/未信任
    时会 MuxError 把整行丢掉，这时 go-ios 往往还能看到。
    """
    items = _ios_items([shutil.which("tidevice") or "tidevice", "list", "--json"])
    ios_bin = shutil.which("ios")
    if ios_bin:
        items = items + _ios_items([ios_bin, "list"])

    res, seen = [], set()
    for d in items:
        if not isinstance(d, dict):
            continue
        udid = _pick(d, "udid", "UDID", "UniqueDeviceID", "serial")
        if not udid or udid in seen:
            continue
        seen.add(udid)
        res.append({
            "platform": "ios",
            "id": udid,
            "name": _pick(d, "name", "deviceName", "MarketName", "market_name") or "iPhone",
            "detail": _pick(d, "product_version", "ProductVersion", "productVersion"),
            "state": "device",
        })
    return res


def list_all():
    return {"android": android_devices(), "ios": ios_devices()}
