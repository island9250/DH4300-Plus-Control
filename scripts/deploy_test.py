#!/usr/bin/env python3
"""Deploy the arm FPK to the test NAS and run end-to-end verification."""
import hashlib
import json
import os
import re
import secrets
import shlex
import sys
import time
from pathlib import Path

import paramiko

ROOT = Path(__file__).resolve().parent.parent
APP = "App.Native.DH4300Plus"
# Connection details are supplied by the environment; no credentials live here.
#   DH4300_NAS_HOST       NAS address, e.g. 192.0.2.10
#   DH4300_NAS_USER       SSH account
#   DH4300_NAS_PASSWORD   SSH password; leave empty when using key-based auth
HOST = os.environ.get("DH4300_NAS_HOST", "192.0.2.10")
USER = os.environ.get("DH4300_NAS_USER", "nas-user")
PWD = os.environ.get("DH4300_NAS_PASSWORD", "")
FPK = ROOT / "dist" / (APP + ".fpk")
VERIFY = ROOT / "scripts" / "remote_verify.py"
REMOTE_FPK = "/tmp/" + APP + ".fpk"
REMOTE_VERIFY = "/tmp/dh4300plus_verify.py"
APP_ROOT = "/var/apps/" + APP
# Per-run token for the loopback debug API; production never opens that port.
TOKEN = secrets.token_urlsafe(24)
VAR_DIR = APP_ROOT + "/var"

client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
client.connect(HOST, username=USER, password=PWD, timeout=20, look_for_keys=False, allow_agent=False)


def run(cmd, sudo=False, timeout=180):
    if sudo:
        cmd = "sudo -S -p '' bash -c " + shlex.quote(cmd)
    _, out, err = client.exec_command(cmd, timeout=timeout)
    if sudo:
        try:
            out.channel.sendall(PWD + "\n")
        except Exception:
            pass
    stdout = out.read().decode("utf-8", "replace").strip()
    stderr = err.read().decode("utf-8", "replace").strip()
    stderr = re.sub(r"Could not chdir to home directory \S+: No such file or directory", "", stderr).strip()
    return stdout, stderr


def step(title, cmd, sudo=True, timeout=180):
    print("\n=== %s ===" % title, flush=True)
    out, err = run(cmd, sudo=sudo, timeout=timeout)
    if out:
        print(out[:2500], flush=True)
    if err:
        print("[stderr] " + err[:800], flush=True)
    return out, err


def main():
    print("上传 FPK 与联调脚本…", flush=True)
    sftp = client.open_sftp()
    sftp.put(str(FPK), REMOTE_FPK)
    sftp.put(str(VERIFY), REMOTE_VERIFY)
    sftp.close()
    step("校验安装包", "sha256sum %s; tar -tzf %s | head -20" % (REMOTE_FPK, REMOTE_FPK))

    step("解压并部署到 /var/apps（等效于应用中心安装目录）", """
set -e
rm -rf /tmp/dh4300-fpk-extract
mkdir -p /tmp/dh4300-fpk-extract "{app}"
tar -xzf {fpk} -C /tmp/dh4300-fpk-extract
tar -xzf /tmp/dh4300-fpk-extract/app.tgz -C "{app}"
cp /tmp/dh4300-fpk-extract/manifest /tmp/dh4300-fpk-extract/LICENSE "{app}/"
cp -r /tmp/dh4300-fpk-extract/cmd /tmp/dh4300-fpk-extract/config "{app}/"
cp /tmp/dh4300-fpk-extract/ICON.PNG /tmp/dh4300-fpk-extract/ICON_256.PNG "{app}/"
chmod 755 "{app}"/cmd/* "{app}"/ui/*.cgi
chmod 755 "{app}/config" 2>/dev/null || true
if [[ -d "{app}/target" ]]; then
  mkdir -p "{app}/target/server" "{app}/target/ui" "{app}/target/www"
  cp -a "{app}"/server/. "{app}/target/server/"
  cp -a "{app}"/ui/. "{app}/target/ui/"
  cp -a "{app}"/www/. "{app}/target/www/"
  echo "app-center target synced"
fi
mkdir -p "{var}"/log "{var}"/run
chown -R root:root "{app}"
echo deployed
ls -la "{app}" | head -20
""".format(fpk=REMOTE_FPK, app=APP_ROOT, var=VAR_DIR))

    step("图标与机型图片部署校验", """
file "{app}"/ICON.PNG "{app}"/ICON_256.PNG "{app}"/ui/images/icon-64.png "{app}"/ui/images/icon-256.png "{app}"/www/images/dh4300-plus.png
sha256sum "{app}"/www/images/dh4300-plus.png "{app}"/ui/images/icon-256.png
""".format(app=APP_ROOT))

    step("CGI 静态机型图片可访问性", """
cd "{app}/ui"
env TRIM_APPDEST="{app}" REQUEST_URI='/cgi/ThirdParty/{name}/index.cgi/images/dh4300-plus.png' \
    python3 index.cgi > /tmp/dh4300-img.out
strings /tmp/dh4300-img.out | head -6
wc -c /tmp/dh4300-img.out
""".format(app=APP_ROOT, name=APP))

    step("启动应用服务（仅联调时打开本机调试接口）", """
export TRIM_APPDEST="{app}" TRIM_PKGVAR="{var}"
"{app}/cmd/main" stop || true
sleep 1
# Production runs without these two variables: the only entry point is the
# fnOS gateway CGI. The verification harness needs the loopback listener.
DH4300_LOCAL_API=1 DH4300_API_TOKEN={token} "{app}/cmd/main" start
sleep 2
"{app}/cmd/main" status; echo status_rc=$?
echo "daemon_count=$(ps -eo pid=,comm=,args= | awk -v app='{name}' '$2 ~ /^python/ && index($0, "/daemon.py")>0 && index($0,app)>0 {{print $1}}' | wc -l)"
ss -ltnp 2>/dev/null | grep 25089 || true
""".format(app=APP_ROOT, var=VAR_DIR, name=APP, token=TOKEN))

    step("硬件层只读自检", """
export TRIM_PKGVAR="{var}"
python3 "{app}/server/dh4300.py" --check > /tmp/dh4300-check.json
python3 -c "import json;d=json.load(open('/tmp/dh4300-check.json'));print('model',d['model']['model'],d['model']['supported']);print('leds',len(d['leds']));print('fan',d['fan']['available'],d['fan']['rpm'],d['fan']['pwm']);print('soc',len(d['snapshot']['soc']),'disks',len(d['snapshot']['disks']));print('mapping',[(m['ata'],m['device']) for m in d['snapshot']['mapping']])"
""".format(app=APP_ROOT, var=VAR_DIR))

    step("本机调试接口（需令牌）", "curl -s -H 'X-DH4300-Token: %s' http://127.0.0.1:25089/status | head -c 400; echo" % TOKEN)
    step("CGI JSON 网关", """
cd "{app}/ui"
env TRIM_APPDEST="{app}" TRIM_PKGVAR="{var}" REQUEST_METHOD=GET \
    REQUEST_URI='/cgi/ThirdParty/{name}/api.cgi/status' PATH_INFO='/status' QUERY_STRING='' \
    python3 api.cgi | head -c 600
""".format(app=APP_ROOT, var=VAR_DIR, name=APP))
    step("CGI 静态页面托管", """
cd "{app}/ui"
env TRIM_APPDEST="{app}" REQUEST_URI='/cgi/ThirdParty/{name}/index.cgi/' \
    python3 index.cgi | head -c 260
""".format(app=APP_ROOT, name=APP))
    web_cmd = ("curl -sk -o /tmp/dh4300-web.out -w 'http_code=%{http_code}\\n' "
               "'https://127.0.0.1/cgi/ThirdParty/__APP__/index.cgi/'; "
               "head -c 160 /tmp/dh4300-web.out; echo").replace("__APP__", APP)
    step("fnOS Web 路径可达性（未登录会话）", web_cmd)

    print("\n=== 端到端联调（含硬件写入与恢复） ===", flush=True)
    out, err = run("env DH4300_API_TOKEN=%s DH4300_TEST_HOST=%s python3 %s" % (TOKEN, HOST, REMOTE_VERIFY),
                   sudo=True, timeout=300)
    print(out[-14000:], flush=True)
    if err:
        print("[stderr] " + err[:1000], flush=True)
    match = re.search(r"RESULT_JSON_START\s*(\{.*?\})\s*RESULT_JSON_END", out, re.S)
    report = None
    if match:
        try:
            report = json.loads(match.group(1))
        except ValueError as exc:
            print("解析报告失败:", exc)
    if report:
        (ROOT / "dist").mkdir(exist_ok=True)
        (ROOT / "dist" / "联调报告.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        lines = ["DH4300 Plus Control 实机联调报告",
                 "时间: " + time.strftime("%Y-%m-%d %H:%M:%S"),
                 "主机: %s (%s)" % (HOST, APP_ROOT),
                 "结果: %d/%d 通过" % (report["passed"], report["total"]), ""]
        for item in report["results"]:
            lines.append(("PASS " if item["pass"] else "FAIL ") + item["name"] + "  " + item["detail"])
        extra = ROOT / "dist" / "联调说明.txt"
        if extra.exists():
            lines += ["", "================ 结论与限制 ================"]
            lines += extra.read_text(encoding="utf-8").splitlines()
        lines += ["", "安装包 SHA256: " + hashlib.sha256(FPK.read_bytes()).hexdigest()]
        (ROOT / "dist" / "联调报告.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\n保存报告: dist/联调报告.txt / dist/联调报告.json")
    else:
        print("未捕获结构化报告，请查看上面的原始输出", flush=True)

    step("生产模式复核：不开本地端口，仅飞牛统一网关", """
export TRIM_APPDEST="{app}" TRIM_PKGVAR="{var}"
"{app}/cmd/main" stop || true
sleep 1
"{app}/cmd/main" start
sleep 2
"{app}/cmd/main" status; echo "status_rc=$?"
if ss -ltnp 2>/dev/null | grep -q ':25089'; then
  echo "PROD_CHECK=PORT_OPEN_FAIL"
else
  echo "PROD_CHECK=PORT_CLOSED_OK"
fi
cd "{app}/ui" && env TRIM_APPDEST="{app}" TRIM_PKGVAR="{var}" REQUEST_METHOD=GET \
    PATH_INFO='/status' QUERY_STRING='' python3 api.cgi | head -c 200; echo
""".format(app=APP_ROOT, var=VAR_DIR))

    step("最终日志尾部", "tail -n 25 '%s/log/app.log'" % VAR_DIR)
    client.close()
    return 0 if report and report["passed"] == report["total"] else 1


if __name__ == "__main__":
    sys.exit(main())
