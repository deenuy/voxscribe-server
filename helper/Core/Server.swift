// A Unix socket in a folder that only this user can open. A connection must come from the same user, and
// every request must carry the token that is in the folder's token file.

import Foundation

enum ServerError: Error { case alreadyRunning, folder, socket }

final class Server {
    static let connections = 8
    static let patienceS = 5.0            // for a request to arrive whole, and for its answer to be taken

    private let folder: URL
    private var lock: Int32 = -1, listener: Int32 = -1
    private let free = DispatchSemaphore(value: Server.connections)
    private let work = DispatchQueue(label: "requests")         // the store is used by one request at a time
    private let clients = DispatchQueue(label: "clients", attributes: .concurrent)

    init(folder: URL) { self.folder = folder }

    /// Takes the folder, writes a new token, and answers until the process ends. `handler` is made with
    /// the token once the folder is ours.
    func start(log: @escaping (Outcome) -> Void, handler make: (_ token: String, _ made: CreateLog) -> Handler) throws {
        signal(SIGPIPE, SIG_IGN)
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true,
                                                 attributes: [.posixPermissions: 0o700])
        var about = stat()
        guard lstat(folder.path, &about) == 0, about.st_mode & S_IFMT == S_IFDIR, about.st_uid == getuid(),
              chmod(folder.path, 0o700) == 0 else { throw ServerError.folder }
        lock = open(path("lock"), O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard lock >= 0 else { throw ServerError.folder }
        guard flock(lock, LOCK_EX | LOCK_NB) == 0 else { throw ServerError.alreadyRunning }

        let token = try writeToken()
        let handler = make(token, CreateLog(file: folder.appendingPathComponent("created")))
        listener = try listen()
        Thread.detachNewThread { [self] in
            while true {
                let client = accept(listener, nil, nil)
                if client < 0 {
                    if errno != EINTR { usleep(100_000) }       // out of descriptors: wait, do not spin
                    continue
                }
                guard free.wait(timeout: .now()) == .success else { close(client); continue }
                clients.async { [self] in
                    serve(client, handler, log)
                    close(client)
                    free.signal()
                }
            }
        }
    }

    private func path(_ name: String) -> String { folder.appendingPathComponent(name).path }

    private func writeToken() throws -> String {
        var random = SystemRandomNumberGenerator()
        let token = (0..<32).map { _ in String(format: "%02x", UInt8.random(in: 0...255, using: &random)) }.joined()
        let new = path("token.new")
        unlink(new)
        let out = open(new, O_CREAT | O_EXCL | O_WRONLY | O_NOFOLLOW, 0o600)
        guard out >= 0 else { throw ServerError.folder }
        defer { close(out) }
        guard write(out, token, token.utf8.count) == token.utf8.count, rename(new, path("token")) == 0
        else { throw ServerError.folder }
        return token
    }

    private func listen() throws -> Int32 {
        let name = path("socket")
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let room = MemoryLayout.size(ofValue: address.sun_path)
        guard name.utf8.count < room else { throw ServerError.socket }
        withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: Array(name.utf8)) }
        unlink(name)
        let made = socket(AF_UNIX, SOCK_STREAM, 0)
        guard made >= 0 else { throw ServerError.socket }
        let before = umask(0o177)
        let bound = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                bind(made, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        umask(before)
        guard bound == 0, Darwin.listen(made, 16) == 0 else { close(made); throw ServerError.socket }
        return made
    }

    private func serve(_ client: Int32, _ handler: Handler, _ log: (Outcome) -> Void) {
        var user = uid_t(), group = gid_t()
        guard getpeereid(client, &user, &group) == 0, user == getuid() else { return }
        var wait = timeval(tv_sec: Int(Self.patienceS), tv_usec: 0)
        setsockopt(client, SOL_SOCKET, SO_SNDTIMEO, &wait, socklen_t(MemoryLayout<timeval>.size))
        var held = Data()
        while let line = next(client, &held) {
            guard line.count <= Limits.requestBytes else {
                send(client, Handler.refusal(.tooLarge))
                return log(Outcome(operation: "unread", code: Code.tooLarge.rawValue, count: 0))
            }
            let (reply, outcome) = work.sync { handler.answer(line) }
            log(outcome)
            guard send(client, reply), outcome.code != Code.unauthorized.rawValue else { return }
        }
    }

    /// The next line, or everything read once that is more than a request may be; nil when the caller
    /// has gone or took too long.
    private func next(_ client: Int32, _ held: inout Data) -> Data? {
        let until = Date().addingTimeInterval(Self.patienceS)
        var chunk = [UInt8](repeating: 0, count: 4096)
        while true {
            if let end = held.firstIndex(of: 10) {
                let line = Data(held[held.startIndex..<end])
                held = Data(held[(end + 1)...])
                return line
            }
            if held.count > Limits.requestBytes { return held }
            let left = until.timeIntervalSinceNow
            guard left > 0 else { return nil }
            var ready = pollfd(fd: client, events: Int16(POLLIN), revents: 0)
            let found = poll(&ready, 1, Int32(left * 1000) + 1)
            if found < 0, errno == EINTR { continue }
            guard found > 0 else { return nil }
            let count = read(client, &chunk, chunk.count)
            guard count > 0 else { return nil }
            held.append(contentsOf: chunk[0..<count])
        }
    }

    @discardableResult
    private func send(_ client: Int32, _ data: Data) -> Bool {
        let bytes = Array(data)
        var sent = 0
        while sent < bytes.count {
            let count = bytes[sent...].withUnsafeBytes { write(client, $0.baseAddress, $0.count) }
            if count < 0, errno == EINTR { continue }
            guard count > 0 else { return false }
            sent += count
        }
        return true
    }
}
