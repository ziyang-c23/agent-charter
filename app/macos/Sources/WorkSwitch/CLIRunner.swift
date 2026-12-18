import Darwin
import Foundation

enum CLIError: String, Error {
  case cancelled = "已停止测活"
  case python = "charter 需要 Python 3.11+，请安装 python@3.12 或检查 CHARTER_PYTHON"
  case failed = "状态命令不可用"
  case timeout = "查询超时"
  case invalid = "快照格式无效"
}

/// Non-blocking drains terminate at the deadline even if a descendant inherits a pipe.
final class PipeDrainer {
  let pipe = Pipe()
  private var bytes = Data()
  private let keep: Bool
  init(keep: Bool) {
    self.keep = keep
    _ = fcntl(pipe.fileHandleForReading.fileDescriptor, F_SETFL, O_NONBLOCK)
  }
  func start(until deadline: DispatchTime, group: DispatchGroup) {
    DispatchQueue.global(qos: .utility).async(group: group) { [self] in
      let fd = pipe.fileHandleForReading.fileDescriptor
      defer { try? pipe.fileHandleForReading.close() }
      var buffer = [UInt8](repeating: 0, count: 32768)
      while DispatchTime.now() < deadline {
        let n = read(fd, &buffer, buffer.count)
        if n > 0 {
          if keep && bytes.count < 16 * 1024 * 1024 { bytes.append(contentsOf: buffer.prefix(n)) }
        } else if n < 0 && (errno == EAGAIN || errno == EINTR) {
          usleep(5000)
        } else {
          return
        }
      }
    }
  }
  var output: Data { bytes }
}

final class CancelHandle: @unchecked Sendable {
  private let lock = NSLock()
  private var process: Process?
  private var stopped = false
  var cancelled: Bool { lock.withLock { stopped } }

  func start(_ proc: Process) throws {
    try lock.withLock {
      guard !stopped else { throw CLIError.cancelled }
      try proc.run()
      process = proc
    }
  }
  func finish() { lock.withLock { process = nil } }
  func cancel() {
    lock.withLock {
      guard !stopped else { return }
      stopped = true
      guard let proc = process, proc.isRunning else { return }
      proc.terminate()
      DispatchQueue.global().asyncAfter(deadline: .now() + 1.5) { [self] in
        lock.withLock {
          if process === proc && proc.isRunning { kill(proc.processIdentifier, SIGKILL) }
        }
      }
    }
  }
}

enum CLIRunner {
  static func execute(_ path: String, _ args: [String], timeout: Double, stdin: String? = nil, cancel: CancelHandle? = nil)
    throws -> Data
  {
    let proc = Process()
    let out = PipeDrainer(keep: true)
    let err = PipeDrainer(keep: false)
    let group = DispatchGroup()
    let done = DispatchSemaphore(value: 0)
    let home = FileManager.default.homeDirectoryForCurrentUser.path
    var env = ProcessInfo.processInfo.environment
    env["TMPDIR"] = URL(fileURLWithPath: home).appendingPathComponent("tmp").path
    env["PATH"] =
      home + "/.local/bin:" + (env["PATH"] ?? "/usr/bin:/bin")
      + ":/Applications/Orca.app/Contents/Resources/bin:/opt/homebrew/bin:/usr/local/bin"
    proc.environment = env
    proc.executableURL = URL(fileURLWithPath: path)
    proc.arguments = args
    proc.standardOutput = out.pipe
    proc.standardError = err.pipe
    let input = Pipe()
    if stdin != nil {
      proc.standardInput = input
    } else {
      proc.standardInput = FileHandle.nullDevice
    }
    proc.terminationHandler = { _ in done.signal() }
    let model = args.first == "model"
    let probe = model && ModelRequest.isProbe(Array(args.dropFirst()))
    let handle = probe ? (cancel ?? CancelHandle()) : nil
    do {
      if let handle { try handle.start(proc) } else { try proc.run() }
    } catch let e as CLIError { throw e } catch { throw CLIError.failed }
    defer { handle?.finish() }
    // A mutation owns its connection until the CLI reports a definite result.
    let waitForWrite = model && !probe && !["status", "list", "detail", "catalog"].contains(args.dropFirst(2).first ?? "")
    let limit = waitForWrite ? DispatchTime.distantFuture : .now() + timeout
    let drainLimit = waitForWrite ? DispatchTime.distantFuture : limit + 2
    for drainer in [out, err] { drainer.start(until: drainLimit, group: group) }
    if let stdin {
      DispatchQueue.global(qos: .utility).async {
        let handle = input.fileHandleForWriting
        _ = fcntl(handle.fileDescriptor, F_SETNOSIGPIPE, 1)
        defer { try? handle.close() }
        try? handle.write(contentsOf: Data(stdin.utf8))
      }
    }
    guard done.wait(timeout: limit) == .success else {
      if let handle {
        handle.cancel()
        done.wait()
        throw CLIError.timeout
      }
      if proc.isRunning { proc.terminate() }
      if done.wait(timeout: .now() + 0.2) == .timedOut && proc.isRunning {
        kill(proc.processIdentifier, SIGKILL)
      }
      throw CLIError.timeout
    }
    if handle?.cancelled == true { throw CLIError.cancelled }
    guard group.wait(timeout: waitForWrite ? .now() + 0.5 : drainLimit) == .success else { throw CLIError.timeout }
    guard proc.terminationStatus == 0 else {
      // The checkout launcher reports interpreter configuration errors without exposing stderr.
      if proc.terminationStatus == 78 { throw CLIError.python }
      if args.first == "model",
        let failure = try? JSONDecoder().decode(ModelFailure.self, from: out.output)
      {
        throw failure
      }
      throw CLIError.failed
    }
    return out.output
  }

  static func setting(_ key: String, env: [String: String] = ProcessInfo.processInfo.environment) -> String? {
    env["CHARTER_" + key]
  }

  static var binary: String {
    setting("BIN") ?? FileManager.default.homeDirectoryForCurrentUser.path + "/.local/bin/charter"
  }
  static func loadCore() throws -> StatusFrame {
    let env = ProcessInfo.processInfo.environment
    let scan = setting("SCAN_DIR", env: env)
      ?? FileManager.default.homeDirectoryForCurrentUser.path + "/orca/workspaces"
    return try load("ledger,runtime", extra: ["--scan-dir", scan])
  }

  static func loadQuota() throws -> StatusFrame { try load("quota", extra: []) }

  private static func load(_ group: String, extra: [String]) throws -> StatusFrame {
    let data = try execute(binary, ["status", "--json", "--only", group] + extra, timeout: 30)
    return try StatusFrame.decode(data, group: group)
  }

  static func model(_ args: [String], stdin: String? = nil, cancel: CancelHandle? = nil) throws -> ModelReply {
    let data = try execute(
      binary, ["model"] + args + ["--json"], timeout: ModelRequest.isProbe(args) ? 600 : 180,
      stdin: stdin, cancel: cancel)
    let reply = try JSONDecoder().decode(ModelReply.self, from: data)
    guard reply.ok else { throw CLIError.failed }
    return reply
  }
}
