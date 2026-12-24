#!/usr/bin/env python3
"""按网卡、出口、地区和浏览器策略检查联网条件。"""
import ipaddress
import json
import os
import secrets
import re
import subprocess
import sys
import time

RUN = "/run/cbox"
CONF = "/etc/cbox/config.env"
BASE = "/etc/cbox/exit-base.json"
HERE = os.path.dirname(os.path.abspath(__file__))
CHECKER = 65533          # 检查专用身份：受透明转发约束，但不受闸门约束
IP_URLS = ("https://api4.ipify.org", "https://ipv4.icanhazip.com", "https://ipinfo.io/ip",
           "http://ip-api.com/line/?fields=query", "https://api.ipify.org")


def load_env(path):
    out = {}
    try:
        for line in open(path, encoding="utf-8"):
            m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line.strip())
            if m:
                v = m.group(2).strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                    v = v[1:-1]
                out[m.group(1)] = v
    except OSError:
        pass
    return out


def run(cmd, timeout=15, uid=None):
    if uid is not None:
        cmd = ["setpriv", "--reuid", str(uid), "--regid", str(uid), "--clear-groups"] + cmd
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "").strip()
    except (subprocess.TimeoutExpired, OSError) as exc:
        return 124, str(exc)


def curl(url, uid=None, timeout=10, extra=()):
    cmd = ["curl", "-q", "-fsS", "--max-time", str(timeout)] + ["--noproxy", "*"] + list(extra) + [url]
    return run(cmd, timeout + 3, uid)


def exit_ip(uid=None):
    for u in IP_URLS:
        code, out = curl(u, uid, timeout=5)
        if code == 0 and re.fullmatch(r"[0-9a-fA-F.:]+", out):
            return out
    return ""


def geo_lookup(ip):
    """出口所在地：ipinfo.io，查不到再用 ip-api.com（都经网络）"""
    try:
        g = json.load(open(os.path.join(RUN, "geo.json")))
        if g.get("ip") == ip and time.time() - g.get("at", 0) < 120 and g.get("cc"):
            return g      # cbox-net 刚查过
    except (OSError, ValueError):
        pass
    code, out = curl("https://ipinfo.io/%s/json" % ip, timeout=12)
    try:
        j = json.loads(out) if code == 0 else {}
    except ValueError:
        j = {}
    if j.get("country"):
        return {"ip": ip, "cc": j["country"].upper(), "region": j.get("region", ""), "city": j.get("city", ""),
                "tz": j.get("timezone", ""), "src": "ipinfo", "at": time.time()}
    code, out = curl("http://ip-api.com/json/%s?fields=status,countryCode,regionName,city,timezone" % ip, timeout=12)
    try:
        j = json.loads(out) if code == 0 else {}
    except ValueError:
        j = {}
    if j.get("countryCode"):
        return {"ip": ip, "cc": j["countryCode"].upper(), "region": j.get("regionName", ""), "city": j.get("city", ""),
                "tz": j.get("timezone", ""), "src": "ip-api", "at": time.time()}
    return {}


def second_opinion(ip, geo):
    """另一家定位服务的国家（交叉核对，查不到返回空，不影响结论）"""
    if geo.get("src") == "ipinfo":
        code, out = curl("http://ip-api.com/json/%s?fields=countryCode" % ip, timeout=8)
        key = "countryCode"
    else:
        code, out = curl("https://ipinfo.io/%s/country" % ip, timeout=8)
        return out.strip().upper() if code == 0 and re.fullmatch(r"[A-Za-z]{2}", out.strip()) else ""
    try:
        return (json.loads(out).get(key) or "").upper() if code == 0 else ""
    except ValueError:
        return ""


def dns_resolvers():
    """网站看到的 DNS 解析服务器（和 DNS 泄漏检测网站同一个原理）：让几个随机域名经网络被解析，再问对方是谁来查的。
    返回 ([(ip, 国家代码或空, 说明)], ECS 子网或空, 来源)；都查不到返回 None"""
    code, tid = curl("https://bash.ws/id", timeout=10)
    tid = tid.strip()
    if code == 0 and re.fullmatch(r"[0-9a-f]{8,64}", tid):
        for i in range(3):
            curl("http://%d.%s.bash.ws" % (i, tid), timeout=6)
        code, out = curl("https://bash.ws/dnsleak/test/%s?json" % tid, timeout=12)
        try:
            items = json.loads(out) if code == 0 else []
        except ValueError:
            items = []
        res = [(x.get("ip", ""), (x.get("country") or "").upper()[:2], "%s %s" % (x.get("country_name", ""), x.get("asn", "")))
               for x in items if isinstance(x, dict) and x.get("type") == "dns" and x.get("ip")]
        if res:
            return res, "", "bash.ws"
    # 备用：ip-api 的 EDNS 检测（子域名必须是 32 位随机十六进制）
    code, out = curl("http://%s.edns.ip-api.com/json" % secrets.token_hex(16), timeout=12)
    try:
        j = json.loads(out) if code == 0 else {}
    except ValueError:
        j = {}
    d = j.get("dns") or {}
    if d.get("ip"):
        ecs = (j.get("edns") or {}).get("ip", "")
        return [(d["ip"], country_of(d["ip"]), d.get("geo", ""))], ecs, "edns.ip-api.com"
    return None


def country_of(ip):
    code, out = curl("https://ipinfo.io/%s/country" % ip, timeout=8)
    out = out.strip().upper()
    if code == 0 and re.fullmatch(r"[A-Z]{2}", out):
        return out
    code, out = curl("http://ip-api.com/json/%s?fields=countryCode" % ip, timeout=8)
    try:
        return (json.loads(out).get("countryCode") or "").upper() if code == 0 else ""
    except ValueError:
        return ""


_nets = None


def in_mainland(ip):
    global _nets
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if a.version != 4:
        return False
    if _nets is None:
        _nets = []
        for line in open(os.path.join(HERE, "mainland-ipv4.txt")):
            line = line.strip()
            if line and not line.startswith("#"):
                n = ipaddress.ip_network(line, strict=False)
                _nets.append((int(n.network_address), int(n.broadcast_address)))
    x = int(a)
    return any(lo <= x <= hi for lo, hi in _nets)


def norm(s):
    return " ".join((s or "").split()).lower()


def main():
    rebase = "--rebase" in sys.argv
    c = load_env(CONF)
    st = load_env(os.path.join(RUN, "status.env"))
    checks = []

    def add(cid, title, ok, evidence, remedy=""):
        # ok：True 通过 / False 明确不通过 / None 没拿到证据 / "warn" 有风险提示但不挡外网
        checks.append({"id": cid, "title": title,
                       "state": "passed" if ok is True else "failed" if ok is False else "warning" if ok == "warn" else "unknown",
                       "evidence": evidence, "remedy": "" if ok is True else remedy, "at": time.strftime("%F %T")})

    # 1. 防火墙
    code, out = run(["/usr/local/sbin/cbox-firewall", "check"])
    add("firewall", "网卡隔离", code == 0, "只有 eth0 和本地回环" if code == 0 else "规则或网卡异常", "重启环境")
    ip = exit_ip(CHECKER)
    add("network", "网络连接", True if ip else None, "出口 %s" % ip if ip else "无法连接外网", "在客户端检查网卡")
    code, out = run(["dig", "+short", "+time=4", "+tries=1", "example.com"], 8, CHECKER)
    add("dns", "域名解析", True if code == 0 and out and not out.startswith("198.18.") else None, out or "无结果", "检查网卡")
    code, out = run(["ip", "-6", "route", "show", "default"])
    add("ipv6", "IPv6", code == 0 and not out, out or "没有默认路由", "重启环境")

    # 7. 出口地区（中国大陆不放行，查不到也不放行）
    geo = geo_lookup(ip) if ip else {}
    if geo:
        json.dump(geo, open(os.path.join(RUN, "geo.json"), "w"))
    where = " / ".join(x for x in (geo.get("cc"), geo.get("region"), geo.get("city")) if x)
    second = second_opinion(ip, geo) if geo else ""
    if not ip:
        add("region", "出口地区", None, "网络不通，无法确认出口地区")
    elif not geo:
        add("region", "出口地区", None, "查不到出口 %s 所在地区（定位服务经网络访问失败）" % ip, "稍后会自动重试，或换一个网络")
    elif second and second != geo["cc"]:
        add("region", "出口地区", False, "两家定位服务对出口 %s 的国家结论不一致（%s：%s，另一家：%s），无法确认真实位置" % (ip, geo.get("src"), geo["cc"], second),
            "这类 IP 的位置在各家数据库里不一致，网站也可能判成别的国家：建议换一个位置明确的节点")
    elif geo["cc"] == "CN" or second == "CN" or in_mainland(ip):
        add("region", "出口地区", False, "出口 %s 在中国大陆（%s），不放行" % (ip, where or "命中大陆网段表"),
            "网络没有真正出境：换一个境外节点，或检查网络服务商的设置")
    else:
        add("region", "出口地区", True, "出口 %s 位于 %s" % (ip, where))

    # 8. 出口规则
    expect = c.get("EXPECT_IP", "").strip()
    rule = (c.get("EXIT_RULE", "") or "country").strip().lower()
    network_id = c.get("NETWORK_ID", "")
    region_ok = checks[-1]["state"] == "passed"
    if not ip or not geo:
        add("rule", "出口规则", None, "出口未确认，无法核对规则")
    elif not region_ok and not expect:
        add("rule", "出口规则", None, "出口地区没通过，不核对也不记基准")
    elif expect:
        add("rule", "出口规则", ip == expect, "固定 IP：出口 %s%s预期 %s" % (ip, " 与" if ip == expect else " 不是", expect),
            "网络换了出口：联系网络服务商，或在客户端里修改预期 IP")
    elif rule == "any":
        add("rule", "出口规则", True, "动态 IP，不限地区")
    else:
        if rebase:
            try:
                os.remove(BASE)
            except OSError:
                pass
        try:
            base = json.load(open(BASE))
        except (OSError, ValueError):
            base = {}
        if base.get("network") != network_id or not base.get("cc"):
            base = {"network": network_id, "ip": ip, "cc": geo["cc"], "region": geo.get("region", ""), "city": geo.get("city", ""),
                    "src": geo.get("src", ""), "at": time.strftime("%F %T")}
            tmp = BASE + ".tmp"
            json.dump(base, open(tmp, "w"), ensure_ascii=False)
            os.replace(tmp, BASE)
            add("rule", "出口规则", True, "已记下出口基准：%s（之后出口只能在同一%s内变化）" % (
                where, {"city": "城市", "region": "州省"}.get(rule, "国家 / 地区")))
        else:
            levels = {"country": ("cc",), "region": ("cc", "region"), "city": ("cc", "region", "city")}.get(rule, ("cc",))
            if base.get("src") and geo.get("src") != base.get("src"):
                levels = ("cc",)      # 两家定位服务的州省 / 城市写法不一样，只比国家
            diff = [k for k in levels if norm(geo.get(k)) != norm(base.get(k))]
            bw = " / ".join(x for x in (base.get("cc"), base.get("region"), base.get("city")) if x)
            add("rule", "出口规则", not diff, "出口 %s 在基准范围内（基准 %s）" % (where, bw) if not diff
                else "出口从 %s 变到了 %s，超出允许范围" % (bw, where),
                "网络换了地区：换回原地区的节点；确认要用新地区，在客户端里点「以当前出口为准」")

    # 8b. Anthropic 自己怎么看这个出口：不带有效密钥请求 API，正常地区回 401；地区不支持回 403
    if ip:
        code, out = run(["curl", "-q", "-sS", "--max-time", "12", "-o", "/dev/null", "-w", "%{http_code}",
                         "-H", "x-api-key: easycc-probe", "-H", "anthropic-version: 2023-06-01", "-H", "content-type: application/json",
                         "-d", "{}", "https://api.anthropic.com/v1/messages"], 16)
        if out in ("401", "400", "404", "405"):
            add("anthropic", "Anthropic 地区", True, "api.anthropic.com 正常响应（HTTP %s），出口地区受支持" % out)
        elif out == "403":
            add("anthropic", "Anthropic 地区", False, "api.anthropic.com 拒绝了这个出口（HTTP 403，多为地区不受支持）",
                "换一个 Claude 支持地区的节点")
        else:
            add("anthropic", "Anthropic 地区", None, "api.anthropic.com 没有正常响应（%s）" % (out if out and out != "000" else "超时"))
    else:
        add("anthropic", "Anthropic 地区", None, "网络不通，无法确认")

    # 8c. DNS 出口：网站（和 DNS 泄漏检测）看到的解析服务器在哪
    CHAIN = "请在客户端检查网卡和域名解析服务"
    if not ip or not geo:
        add("dns_exit", "DNS 出口", None, "出口未确认，无法检测 DNS 出口")
    else:
        r = dns_resolvers()
        if not r:
            add("dns_exit", "DNS 出口", None, "DNS 泄漏检测服务经网络访问失败，无法确认解析服务器位置", "稍后会自动重试")
        else:
            res, ecs, src = r
            desc = "、".join("%s（%s）" % (rip, info.strip() or rcc or "未知") for rip, rcc, info in res[:3])
            cn = [rip for rip, rcc, _ in res if rcc == "CN" or in_mainland(rip)]
            other = sorted({rcc for _, rcc, _ in res if rcc and rcc != geo["cc"]})
            if cn or (ecs and in_mainland(ecs.split("/")[0])):
                add("dns_exit", "DNS 出口", False, "域名解析经过中国大陆的服务器（%s）%s，网站能据此判断你在国内" % (
                    desc, "，并带上了国内网段 %s" % ecs if ecs and in_mainland(ecs.split("/")[0]) else ""), CHAIN)
            elif other:
                add("dns_exit", "DNS 出口", "warn", "解析服务器在 %s，出口在 %s（%s）：DNS 泄漏检测会看到两个国家" % (
                    "、".join(other), geo["cc"], desc), CHAIN)
            else:
                add("dns_exit", "DNS 出口", True, "解析服务器与出口同在 %s：%s（%s 检测）" % (geo["cc"], desc, src))

    # 9. 系统时区、语言与出口一致
    tz_want = c.get("TZ_OVERRIDE", "").strip() or geo.get("tz", "")
    tz_sys = open("/etc/timezone").read().strip() if os.path.exists("/etc/timezone") else ""
    env_sh = open("/etc/profile.d/cbox-env.sh").read() if os.path.exists("/etc/profile.d/cbox-env.sh") else ""
    tz_env = (re.search(r"^export TZ='([^']*)'", env_sh, re.M) or [None, ""])[1]
    if not tz_want:
        add("timezone", "系统时区", None, "查不到出口所在时区，当前 %s" % (tz_sys or "未设置"), "稍后会自动重试")
    else:
        ok = tz_sys == tz_want and tz_env == tz_want
        add("timezone", "系统时区", ok, "系统时区 %s，与出口所在地一致" % tz_sys if ok else "系统时区 %s，出口所在时区 %s" % (tz_sys or "?", tz_want),
            "重新应用网络会按出口重新设置")

    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from region import region
    loc, tag, _ = region(geo.get("cc", ""), tz_sys, c.get("ACCEPT_LANGUAGE", ""))
    add("language", "系统语言", st.get("SYSTEM_LOCALE") == loc + ".UTF-8" if geo.get("cc") else None,
        "当前 %s，预期 %s" % (st.get("SYSTEM_LOCALE", ""), tag), "重新应用网络以匹配出口语言")

    # 10. 浏览器（Firefox 或 Chrome）：关 WebRTC、语言与出口一致；正在运行的浏览器时区也要对
    try:
        engine = open("/run/cbox/browser").read().strip() or "firefox"
    except OSError:
        engine = "firefox"
    al = st.get("ACCEPT_LANGUAGE", "")
    bad = []
    try:
        if engine == "chrome":
            pol = json.load(open("/etc/opt/chrome/policies/managed/easycc.json"))
            if pol.get("WebRtcIPHandling") != "disable_non_proxied_udp":
                bad.append("WebRTC 没关")
            want = [x.strip().split(";")[0] for x in al.split(",") if x.strip()]
            if al and pol.get("ForcedLanguages") != want:
                bad.append("语言与出口不一致")
        else:
            pol = json.load(open("/etc/firefox/policies/policies.json"))["policies"]
            pref = pol.get("Preferences", {})
            if pref.get("media.peerconnection.enabled", {}).get("Value") is not False:
                bad.append("WebRTC 没关")
            if al and pref.get("intl.accept_languages", {}).get("Value") != al:
                bad.append("语言与出口不一致")
    except (OSError, ValueError, KeyError, AttributeError):
        bad = ["浏览器策略缺失"]
    code, pids = run(["pgrep", "-o", "-u", "dev", "-f", "/opt/google/chrome/chrome( |$)" if engine == "chrome" else "/usr/lib/firefox/firefox-bin"])
    ff_tz = []
    for pid in pids.split()[:1]:       # 主进程（容器里 root 读不了别的用户进程的环境变量，用 dev 身份读）
        _, env = run(["runuser", "-u", "dev", "--", "sh", "-c", "tr '\\0' '\\n' < /proc/%s/environ" % pid], 5)
        ff_tz += [e[3:] for e in env.splitlines() if e.startswith("TZ=")]
    if tz_want and ff_tz and any(t != tz_want for t in ff_tz):
        bad.append("正在运行的浏览器时区是 %s" % ff_tz[0])
    add("browser", "浏览器时区与语言", not bad,
        "%s 已关 WebRTC，语言 %s%s" % ("Chrome" if engine == "chrome" else "Firefox", al, "，时区 %s" % ff_tz[0] if ff_tz else "")
        if not bad else "；".join(bad), "重新应用网络（会重启环境里的浏览器，标签页会恢复）")

    passed = all(x["state"] in ("passed", "warning") for x in checks)
    first_bad = next((x for x in checks if x["state"] not in ("passed", "warning")), None)
    res = {"open": passed, "checkedAt": time.strftime("%F %T"), "checkedTs": int(time.time()), "exitIP": ip,
           "reason": "" if passed else "%s%s：%s" % (first_bad["title"], "未通过" if first_bad["state"] == "failed" else "无法确认", first_bad["evidence"]),
           "checks": checks}
    tmp = os.path.join(RUN, "gate.json.tmp")
    json.dump(res, open(tmp, "w"), ensure_ascii=False)
    os.chmod(tmp, 0o644)
    os.replace(tmp, os.path.join(RUN, "gate.json"))
    if ip:
        open(os.path.join(RUN, "last-exit-ip"), "w").write("%s %d\n" % (ip, time.time()))
    print(json.dumps(res, ensure_ascii=False))
    sys.exit(0 if passed else 3)


if __name__ == "__main__":
    main()
