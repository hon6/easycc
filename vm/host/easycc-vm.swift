// easyCC 虚拟机（macOS 12–25 上代替 Apple container）：用苹果虚拟化框架跑一台 Alpine + Docker 的小虚拟机。
//
//   easycc-vm run   --dir <状态目录> --kernel <内核> --initrd <启动盘> --rootfs <系统盘.img.gz> [--cpus N] [--memory MB] [--disk GB]
//   easycc-vm stop  --dir <状态目录>
//
// 状态目录里：disk.img（系统盘，首次从 rootfs.img.gz 展开成稀疏文件）、docker.sock（Mac 上的 docker 命令连它）、
// docker.sock 和环境服务经 vsock 连接。仅共享各环境指定目录。
import Foundation
import Virtualization

setvbuf(stdout, nil, _IOLBF, 0)
func log(_ s: String) { print("[easycc-vm \(ISO8601DateFormatter().string(from: Date()))] \(s)") }
func die(_ s: String) -> Never { log("错误：" + s); exit(1) }

var args: [String: String] = [:]
let argv = CommandLine.arguments
guard argv.count >= 2 else { die("用法：easycc-vm run|stop --dir 状态目录 ...") }
let cmd = argv[1]
var i = 2
while i < argv.count { if argv[i].hasPrefix("--"), i + 1 < argv.count { args[String(argv[i].dropFirst(2))] = argv[i + 1]; i += 2 } else { i += 1 } }
let dir: String = args["dir"] ?? ""
if dir.isEmpty { die("缺少 --dir") }
let fm = FileManager.default
try? fm.createDirectory(atPath: dir, withIntermediateDirectories: true)
let pidFile = dir + "/vm.pid"

// ---------- stop：让运行中的进程优雅关机 ----------
if cmd == "stop" {
    guard let s = try? String(contentsOfFile: pidFile, encoding: .utf8), let pid = Int32(s.trimmingCharacters(in: .whitespacesAndNewlines)), kill(pid, 0) == 0 else {
        log("虚拟机没在运行"); exit(0)
    }
    kill(pid, SIGTERM)
    for _ in 0..<900 { if kill(pid, 0) != 0 { log("已关机"); exit(0) }; usleep(100_000) }
    kill(pid, SIGKILL); log("关机超时，已强制结束"); exit(0)
}
guard cmd == "run" else { die("未知命令 \(cmd)") }

// 脱离启动它的程序（easyCC 客户端退出时虚拟机和环境照常在后台跑，和 Apple container 一样）
setsid()
signal(SIGHUP, SIG_IGN)

// 同一个状态目录只跑一台
if let s = try? String(contentsOfFile: pidFile, encoding: .utf8), let pid = Int32(s.trimmingCharacters(in: .whitespacesAndNewlines)), pid != getpid(), kill(pid, 0) == 0 {
    die("已经在运行（pid \(pid)）")
}
try? "\(getpid())".write(toFile: pidFile, atomically: true, encoding: .utf8)

guard let kernel = args["kernel"], let initrd = args["initrd"], let rootfsGz = args["rootfs"] else { die("缺少 --kernel / --initrd / --rootfs") }
let cpus = max(2, min(Int(args["cpus"] ?? "") ?? max(2, ProcessInfo.processInfo.processorCount / 2), VZVirtualMachineConfiguration.maximumAllowedCPUCount))
let memMB = UInt64(args["memory"] ?? "") ?? UInt64(min(8192, max(2048, Int(ProcessInfo.processInfo.physicalMemory >> 20) / 3)))
let diskGB = UInt64(args["disk"] ?? "") ?? 64

// ---------- 磁盘：系统盘（disk.img，从 rootfs.img.gz 展开，App 升级了虚拟机系统就整个换新）+ 数据盘（data.img，稀疏大文件，Docker 数据都在这） ----------
let disk = dir + "/disk.img"
let dataDisk = dir + "/data.img"
let stamp = dir + "/disk.version"
let wantVer = (try? String(contentsOfFile: (rootfsGz as NSString).deletingLastPathComponent + "/VERSION", encoding: .utf8)) ?? ""
let haveVer = (try? String(contentsOfFile: stamp, encoding: .utf8)) ?? ""
if fm.fileExists(atPath: disk) && !wantVer.isEmpty && haveVer != wantVer {
    log("虚拟机系统有新版本：换新系统盘（Docker 数据在数据盘上，不受影响）")
    try? fm.removeItem(atPath: disk)
}
if !fm.fileExists(atPath: disk) {
    log("首次启动：展开系统盘")
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/bin/sh")
    p.arguments = ["-c", "/usr/bin/gunzip -c \"$0\" > \"$1.tmp\" && mv \"$1.tmp\" \"$1\"", rootfsGz, disk]
    try? p.run(); p.waitUntilExit()
    if p.terminationStatus != 0 { die("展开系统盘失败") }
    try? wantVer.write(toFile: stamp, atomically: true, encoding: .utf8)
}
if !fm.fileExists(atPath: dataDisk) { fm.createFile(atPath: dataDisk, contents: nil) }
if let h = FileHandle(forUpdatingAtPath: dataDisk) {
    let size = h.seekToEndOfFile()
    let want = diskGB << 30
    if size < want { h.truncateFile(atOffset: want) }   // 稀疏文件：用多少占多少
    h.closeFile()
}

// ---------- 虚拟机配置 ----------
let boot = VZLinuxBootLoader(kernelURL: URL(fileURLWithPath: kernel))
boot.initialRamdiskURL = URL(fileURLWithPath: initrd)
boot.commandLine = "console=hvc0 root=/dev/vda rw quiet"
let cfg = VZVirtualMachineConfiguration()
cfg.bootLoader = boot
cfg.cpuCount = cpus
cfg.memorySize = memMB << 20

do {
    let att = try VZDiskImageStorageDeviceAttachment(url: URL(fileURLWithPath: disk), readOnly: false)
    let datt = try VZDiskImageStorageDeviceAttachment(url: URL(fileURLWithPath: dataDisk), readOnly: false)
    cfg.storageDevices = [VZVirtioBlockDeviceConfiguration(attachment: att), VZVirtioBlockDeviceConfiguration(attachment: datt)]
} catch { die("系统盘打不开：\(error.localizedDescription)") }

// No NAT, bridge or host network. Per-environment NIC frames travel over vsock.
cfg.networkDevices = []
let share = VZVirtioFileSystemDeviceConfiguration(tag: "users")
share.share = VZMultipleDirectoryShare(directories: [:])
// Use a second superblock in the guest while sharing the original Mac files.
let projects = VZVirtioFileSystemDeviceConfiguration(tag: "projects")
projects.share = VZMultipleDirectoryShare(directories: [:])
var shares: [VZDirectorySharingDeviceConfiguration] = [share, projects]
// macOS 13+ 的 Apple 芯片：Rosetta 共享给虚拟机，amd64 的环境镜像（含 Kiteline）也能跑
#if arch(arm64)
if #available(macOS 13.0, *) {
    if VZLinuxRosettaDirectoryShare.availability == .installed, let r = try? VZLinuxRosettaDirectoryShare() {
        let rs = VZVirtioFileSystemDeviceConfiguration(tag: "rosetta")
        rs.share = r
        shares.append(rs)
        log("已启用 Rosetta")
    } else {
        log("Rosetta 没装（softwareupdate --install-rosetta），只能跑 arm64 镜像")
    }
}
#endif
cfg.directorySharingDevices = shares

let console = VZVirtioConsoleDeviceSerialPortConfiguration()
fm.createFile(atPath: dir + "/console.log", contents: nil)
console.attachment = VZFileHandleSerialPortAttachment(fileHandleForReading: nil, fileHandleForWriting: FileHandle(forWritingAtPath: dir + "/console.log"))
cfg.serialPorts = [console]
cfg.socketDevices = [VZVirtioSocketDeviceConfiguration()]
cfg.entropyDevices = [VZVirtioEntropyDeviceConfiguration()]
cfg.memoryBalloonDevices = [VZVirtioTraditionalMemoryBalloonDeviceConfiguration()]

do { try cfg.validate() } catch { die("配置不对：\(error.localizedDescription)") }

let vm = VZVirtualMachine(configuration: cfg)   // 用主队列
final class Delegate: NSObject, VZVirtualMachineDelegate {
    func guestDidStop(_ vm: VZVirtualMachine) { log("虚拟机已关机"); cleanup(); exit(0) }
    func virtualMachine(_ vm: VZVirtualMachine, didStopWithError error: Error) { log("虚拟机出错停止：\(error.localizedDescription)"); cleanup(); exit(1) }
}
let delegate = Delegate()
vm.delegate = delegate

func cleanup() {
    unlink(dir + "/docker.sock"); unlink(pidFile)
    try? fm.removeItem(atPath: dir + "/isolated")
}

// ---------- 字节搬运 ----------
func pump(_ from: Int32, _ to: Int32, done: @escaping () -> Void) {
    Thread.detachNewThread {
        var buf = [UInt8](repeating: 0, count: 65536)
        while true {
            let n = read(from, &buf, buf.count)
            if n <= 0 { break }
            var off = 0
            while off < n { let w = buf.withUnsafeBytes { write(to, $0.baseAddress! + off, n - off) }; if w <= 0 { off = -1; break }; off += w }
            if off < 0 { break }
        }
        shutdown(to, SHUT_WR)
        done()
    }
}

var live: [ObjectIdentifier: VZVirtioSocketConnection] = [:]
let liveLock = NSLock()

/// 把一个已接受的本机连接接到虚拟机 vsock 1024，先发一行命令
func bridge(_ client: Int32, _ header: String) {
    DispatchQueue.main.async {
        guard let dev = vm.socketDevices.first as? VZVirtioSocketDevice, vm.state == .running else { close(client); return }
        dev.connect(toPort: 1024) { result in
            switch result {
            case .failure: close(client)
            case .success(let conn):
                let vfd = conn.fileDescriptor
                _ = header.withCString { write(vfd, $0, strlen($0)) }
                liveLock.lock(); live[ObjectIdentifier(conn)] = conn; liveLock.unlock()
                var left = 2
                let lock = NSLock()
                let fin = {
                    lock.lock(); left -= 1; let last = left == 0; lock.unlock()
                    if last { close(client); conn.close(); liveLock.lock(); live.removeValue(forKey: ObjectIdentifier(conn)); liveLock.unlock() }
                }
                pump(client, vfd, done: fin)
                pump(vfd, client, done: fin)
            }
        }
    }
}

func listenUnix(_ path: String) -> Int32 {
    guard path.utf8.count <= 103 else { die("套接字路径过长") }
    unlink(path)
    let fd = socket(AF_UNIX, SOCK_STREAM, 0)
    var addr = sockaddr_un()
    addr.sun_family = sa_family_t(AF_UNIX)
    let bytes = Array(path.utf8.prefix(103))
    withUnsafeMutableBytes(of: &addr.sun_path) { p in for (k, b) in bytes.enumerated() { p[k] = b }; p[bytes.count] = 0 }
    let ok = withUnsafePointer(to: &addr) { $0.withMemoryRebound(to: sockaddr.self, capacity: 1) { bind(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size)) } }
    if ok != 0 { die("监听 \(path) 失败") }
    chmod(path, 0o600)
    listen(fd, 128)
    return fd
}

func acceptLoop(_ fd: Int32, header: String) {
    Thread.detachNewThread {
        while true {
            let c = accept(fd, nil, nil)
            if c < 0 { if errno == EINTR { continue }; break }
            var on: Int32 = 1
            setsockopt(c, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
            bridge(c, header)
        }
    }
}

// Host writes one manifest for each active environment. No HOME or VM
// state directory is exposed through virtiofs. Reconcile on the VM queue.
var listeners: [String: Int32] = [:]
var mounts: [String: String] = [:]
func syncShares() {
    let path = dir + "/shares"
    var next: [String: String] = [:]
    var sockets: [String: String] = [:]
    for file in (try? fm.contentsOfDirectory(atPath: path)) ?? [] {
        guard file.hasSuffix(".json"),
              let data = fm.contents(atPath: path + "/" + file),
              let spec = try? JSONDecoder().decode([String: String].self, from: data),
              let id = spec["id"], id.range(of: "^[a-f0-9]{16}$", options: .regularExpression) != nil else { continue }
        for key in ["home","projects","conf"] { next[id + "-" + key] = spec[key] }
        for service in ["admin","vnc","ssh","tunnel","nic"] {
            sockets[dir + "/" + id + "-" + service] = "SOCK " + id + " " + service + "\n"
        }
    }
    if next != mounts {
        let devices = vm.directorySharingDevices.compactMap { $0 as? VZVirtioFileSystemDevice }
        guard let users = devices.first(where: { $0.tag == "users" }),
              let projectsDevice = devices.first(where: { $0.tag == "projects" }) else {
            log("缺少用户盘或项目盘共享设备")
            return
        }
        // Leave unrelated shares alone when switching a project's root.
        for (device, isProject) in [(users, false), (projectsDevice, true)] {
            let dirs = next.filter { $0.key.hasSuffix("-projects") == isProject }
            let previous = mounts.filter { $0.key.hasSuffix("-projects") == isProject }
            if dirs != previous {
                device.share = VZMultipleDirectoryShare(directories: dirs.mapValues {
                    VZSharedDirectory(url: URL(fileURLWithPath: $0), readOnly: false)
                })
            }
        }
        mounts = next
    }
    for (path, fd) in listeners where sockets[path] == nil {
        shutdown(fd, SHUT_RDWR)
        close(fd)
        unlink(path)
        listeners.removeValue(forKey: path)
    }
    for (path, header) in sockets where listeners[path] == nil {
        let fd = listenUnix(path)
        listeners[path] = fd
        acceptLoop(fd, header: header)
    }
}

// ---------- 启动 ----------
signal(SIGPIPE, SIG_IGN)
let term = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
signal(SIGTERM, SIG_IGN)
term.setEventHandler {
    log("收到关机请求")
    // 先让虚拟机里停容器、正常关机；60 秒没关就强制停
    if let dev = vm.socketDevices.first as? VZVirtioSocketDevice, vm.state == .running {
        dev.connect(toPort: 1024) { r in
            if case .success(let conn) = r {
                _ = "POWEROFF\n".withCString { write(conn.fileDescriptor, $0, strlen($0)) }
                liveLock.lock(); live[ObjectIdentifier(conn)] = conn; liveLock.unlock()   // 连接留到关机完成，提前释放会把命令截断
            }
        }
    }
    DispatchQueue.main.asyncAfter(deadline: .now() + 60) {
        log("正常关机超时，强制停止")
        vm.stop { _ in cleanup(); exit(0) }
    }
}
term.resume()
let intr = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
signal(SIGINT, SIG_IGN)
intr.setEventHandler { term.cancel(); kill(getpid(), SIGTERM) }
intr.resume()

log("启动虚拟机：\(cpus) 核 / \(memMB) MB / 磁盘 \(diskGB) GB")
vm.start { result in
    switch result {
    case .failure(let e): die("虚拟机启动失败：\(e.localizedDescription)")
    case .success:
        try? "\(getpid())".write(toFile: dir + "/isolated", atomically: true, encoding: .utf8)
        log("虚拟机已启动")
        acceptLoop(listenUnix(dir + "/docker.sock"), header: "DOCKER\n")
        syncShares()
        Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { _ in syncShares() }
    }
}
RunLoop.main.run()
