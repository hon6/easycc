#!/usr/bin/env python3
"""电脑端的端口转发（每个运行中的环境一个，后台常驻）。兼容 Python 3.9。

1. 固定映射：本机端口 → 环境发布出来的 unix 套接字（管理后台 / 浏览器桌面 / SSH）
     127.0.0.1:7681=unix:/路径/admin.sock
2. 端口映射（像 VS Code 的「端口」面板）：用户添加的端口写在环境配置里 FORWARD_PORTS='8000,3000:13000'
   （环境端口[:电脑端口]），这里每隔几秒读一次，电脑上的 localhost:端口 经隧道转到环境里的端口；
   电脑端口被占用就往后找空闲的。同时经隧道列出环境里正在监听的端口（给界面当「检测到的端口」），
   --auto 时检测到的也自动转发。结果写进 --state，客户端读它显示。
     --tunnel unix:/路径/tunnel.sock 或 tcp:127.0.0.1:7782   --token 令牌   --ports-file 环境的 config.env

3. 独立网卡。经本地套接字传输以太网帧，网关配置经标准输入传递。
"""
import asyncio
import getpass
import glob
import json
import os
import platform
import re
import subprocess
import signal
import socket
import sys
import time

POLL = 3


async def pipe(r, w):
    try:
        while True:
            data = await r.read(65536)
            if not data:
                break
            w.write(data)
            await w.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        try:
            w.close()
        except OSError:
            pass


class Forwarder:
    def __init__(self, tunnel, token, state, ports_file="", auto=False):
        self.tunnel, self.token, self.state = tunnel, token, state
        self.ports_file, self.auto_mode = ports_file, auto
        self.conf_dir = os.path.dirname(ports_file) if ports_file else ""
        self.name = os.path.basename(os.path.dirname(self.conf_dir)) if self.conf_dir else ""
        self.fwd = {}       # 环境端口 → (电脑端口, [servers], 想要的电脑端口)
        self.reserved = set()

    def manual_ports(self):
        """读 FORWARD_PORTS='8000,3000:13000' → {环境端口: 想要的电脑端口}"""
        try:
            text = open(self.ports_file, encoding="utf-8").read()
        except OSError:
            return {}
        m = re.search(r"^FORWARD_PORTS=['\"]?([0-9:, ]*)", text, re.M)
        out = {}
        for item in (m.group(1) if m else "").replace(" ", "").split(","):
            if not item:
                continue
            a, _, b = item.partition(":")
            if a.isdigit() and 0 < int(a) < 65536:
                out[int(a)] = int(b) if b.isdigit() and 0 < int(b) < 65536 else int(a)
        return out

    async def open_tunnel(self):
        kind, addr = self.tunnel.split(":", 1)
        if kind == "unix":
            return await asyncio.open_unix_connection(addr)
        host, port = addr.rsplit(":", 1)
        return await asyncio.open_connection(host, int(port))

    async def request(self, cmd):
        r, w = await asyncio.wait_for(self.open_tunnel(), 5)
        w.write(("%s %s\n" % (self.token, cmd)).encode())
        await w.drain()
        return r, w

    async def list_ports(self):
        r, w = await self.request("LIST")
        try:
            line = await asyncio.wait_for(r.readline(), 8)
            return json.loads(line.decode() or "[]")
        finally:
            w.close()

    def connect_handler(self, env_port):
        async def handle(cr, cw):
            try:
                r, w = await self.request("CONNECT %d" % env_port)
                ok = await asyncio.wait_for(r.readline(), 8)
                if ok.strip() != b"OK":
                    raise ConnectionError("环境里连不上端口 %d" % env_port)
            except (OSError, asyncio.TimeoutError, ConnectionError):
                cw.close()
                return
            await asyncio.gather(pipe(cr, w), pipe(r, cw))
        return handle

    @staticmethod
    def port_free(p):
        for fam, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
            s = socket.socket(fam, socket.SOCK_STREAM)
            try:
                s.bind((host, p))
            except OSError as exc:
                if fam == socket.AF_INET6 and exc.errno in (99, 47, 49):   # 没有 IPv6 回环
                    continue
                return False
            finally:
                s.close()
        return True

    async def listen(self, env_port, want_host):
        """电脑上优先用指定的端口（默认同号），被占用就往后找"""
        candidates = [want_host] + list(range(max(want_host + 1, 1024), min(want_host + 200, 65535)))
        for hp in candidates:
            if hp in self.reserved or not self.port_free(hp):
                continue
            servers = []
            try:
                servers.append(await asyncio.start_server(self.connect_handler(env_port), "127.0.0.1", hp))
                try:   # 浏览器常把 localhost 解析成 ::1，也监听一份
                    servers.append(await asyncio.start_server(self.connect_handler(env_port), "::1", hp))
                except OSError:
                    pass
                return hp, servers
            except OSError:
                for s in servers:
                    s.close()
        return None, []

    async def sync_loop(self):
        while True:
            err, detected, info = "", [], {}
            try:
                info = await self.list_ports()
                if isinstance(info, list):          # 旧版环境
                    info = {"ports": info}
                detected = info.get("ports", [])
            except Exception as exc:  # noqa: BLE001
                err = "连不上环境（%s）" % (str(exc) or type(exc).__name__)
            procs = {p["port"]: p.get("proc", "") for p in detected}
            want = dict(self.manual_ports())
            if self.auto_mode:
                for p in procs:
                    want.setdefault(p, p)
            try:
                for ep in list(self.fwd):
                    hp, servers, wh = self.fwd[ep]
                    if ep not in want or want[ep] != wh:
                        for srv in servers:
                            srv.close()
                        self.reserved.discard(hp)
                        del self.fwd[ep]
                for ep, wh in want.items():
                    if ep in self.fwd:
                        continue
                    hp, servers = await self.listen(ep, wh)
                    if hp:
                        self.reserved.add(hp)
                        self.fwd[ep] = (hp, servers, wh)
            except Exception as exc:  # noqa: BLE001
                err = err or str(exc)
            self.write_state(not err, err, want, procs)
            await asyncio.sleep(2)

    def write_state(self, ok, err, want, procs):
        if not self.state:
            return
        manual = self.manual_ports()
        ports = []
        for ep in sorted(want):
            hp = self.fwd.get(ep, (None,))[0]
            ports.append({"env": ep, "host": hp, "wantHost": want[ep], "proc": procs.get(ep, ""), "listening": ep in procs,
                          "manual": ep in manual})
        data = {"ok": ok, "error": err, "at": int(time.time()), "pid": os.getpid(), "auto": self.auto_mode, "ports": ports,
                "detected": [{"port": p, "proc": procs[p]} for p in sorted(procs) if p not in want]}
        tmp = self.state + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, self.state)


def fixed_handler(target):
    async def handle(r, w):
        try:
            if target.startswith("unix:"):
                ur, uw = await asyncio.open_unix_connection(target[5:])
            else:
                host, port = target.split(":", 1)[1].rsplit(":", 1)
                ur, uw = await asyncio.open_connection(host, int(port))
        except OSError:
            w.close()
            return
        await asyncio.gather(pipe(r, uw), pipe(ur, w))
    return handle


async def ethernet(opts):
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    from cbox_nic import route
    config = route(opts["ports-file"])
    if config is None:
        # Only the host-initiated local management sockets stay up.
        await asyncio.Future()
        return
    import cbox_clash
    while route(opts["ports-file"]) == config:
        try:
            with cbox_clash.gateway(config) as (live, worker):
                await run_gateway(opts, live, worker, config, route)
        except (OSError, ValueError):
            # No relay means no external network. Keep desktop and SSH available.
            await asyncio.sleep(5)
        await asyncio.sleep(.5)


async def run_gateway(opts, live, worker, config, route):
    if route(opts["ports-file"]) != config:
        return
    child = await asyncio.create_subprocess_exec(opts["gateway"], opts["nic"], opts["mac"], stdin=asyncio.subprocess.PIPE)
    try:
        child.stdin.write(json.dumps(live).encode())
        await child.stdin.drain()
        child.stdin.close()
        while child.returncode is None and (worker is None or worker.poll() is None):
            await asyncio.sleep(.5)
            # A changed configuration needs a new gate check. Disconnect first.
            if route(opts["ports-file"]) != config:
                return
    finally:
        if child.returncode is None:
            child.terminate()
        await child.wait()


async def main(opts, fixed):
    servers = []
    for hostport, target in fixed:
        host, port = hostport.rsplit(":", 1)
        servers.append(await asyncio.start_server(fixed_handler(target), host, int(port)))
    if opts.get("pidfile"):
        with open(opts["pidfile"], "w") as f:
            f.write(str(os.getpid()))
        opts["owns_ports"] = True
    tasks = [s.serve_forever() for s in servers]
    if opts.get("tunnel") and opts.get("token"):
        tasks.append(Forwarder(opts["tunnel"], opts["token"], opts.get("state"), opts.get("ports-file", ""), opts.get("auto") == "1").sync_loop())
    tasks.append(ethernet(opts))
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    args, opts, fixed = sys.argv[1:], {}, []
    while args:
        a = args.pop(0)
        if a in ("--pidfile", "--state", "--tunnel", "--token", "--ports-file", "--gateway", "--nic", "--mac"):
            opts[a[2:]] = args.pop(0)
        elif a == "--auto":
            opts["auto"] = "1"
        else:
            hp, target = a.split("=", 1)
            fixed.append((hp, target if ":" in target.split("/")[0] else "unix:" + target))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        asyncio.run(main(opts, fixed))
    finally:
        for k in ("pidfile", "state"):
            if opts.get("owns_ports") and opts.get(k):
                try:
                    os.remove(opts[k])
                except OSError:
                    pass
