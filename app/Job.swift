// Work that outlives the services, and sometimes the app itself: changing the model, updating Righthand. It cannot run
// inside a service (they are restarted by it) nor as a child of the app (which must not open anything in Righthand's
// folder, see ModelSettings.swift). So it is a job of its own under launchd, with the services' Python. What it says,
// one JSON object a line, goes to a file that is read here as it grows, also by a copy of the app that started later.
import Foundation

final class Job {
    let label: String
    let said: URL
    private var target: String { "\(LoginAgent.domain)/\(label)" }

    init(_ name: String) {
        label = "app.righthand.\(name)"
        said = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Righthand/\(name).log")
    }

    var running: Bool { LoginAgent.launchctl(["print", target]).contains("\tpid = ") }

    /// Starts a script of Righthand's scripts folder. One that is still running is left to run; follow it instead.
    func start(_ script: String, _ args: [String]) -> Bool {
        if running { return true }
        guard let service = ModelChoice.service else { return false }
        let path = URL(fileURLWithPath: service.script).deletingLastPathComponent().appendingPathComponent(script).path
        let folder = said.deletingLastPathComponent(), plist = said.deletingPathExtension().appendingPathExtension("plist")
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        FileManager.default.createFile(atPath: said.path, contents: Data(), attributes: [.posixPermissions: 0o600])
        let what: [String: Any] = ["Label": label, "ProgramArguments": [service.python, "-I", path] + args,
                                   "RunAtLoad": true, "StandardOutPath": said.path, "StandardErrorPath": "/dev/null", "ProcessType": "Interactive",
                                   "EnvironmentVariables": ["PYTHONUNBUFFERED": "1", "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"]]
        guard (what as NSDictionary).write(to: plist, atomically: true) else { return false }
        _ = LoginAgent.launchctl(["bootout", target])
        _ = LoginAgent.launchctl(["bootstrap", LoginAgent.domain, plist.path])
        return !LoginAgent.launchctl(["print", target]).isEmpty
    }

    /// Passes on everything it has said and says, on the main thread, until it has ended.
    func follow(heard: @escaping ([String: Any]) -> Void, ended: @escaping () -> Void) {
        DispatchQueue.global(qos: .userInitiated).async { [self] in
            var at = 0, rest = Data(), quiet = 0
            func read() {
                guard let h = try? FileHandle(forReadingFrom: said) else { return }
                defer { try? h.close() }
                try? h.seek(toOffset: UInt64(at))
                guard let d = try? h.readToEnd(), !d.isEmpty else { return }
                at += d.count; rest.append(d)
                while let nl = rest.firstIndex(of: 10) {
                    let one = rest.subdata(in: rest.startIndex..<nl)
                    rest.removeSubrange(rest.startIndex...nl)
                    if let obj = try? JSONSerialization.jsonObject(with: one) as? [String: Any] { DispatchQueue.main.async { heard(obj) } }
                }
            }
            while quiet < 2 {  // twice not running, so that its last words are in
                usleep(500_000); read()
                quiet = running ? 0 : quiet + 1
            }
            read()
            _ = LoginAgent.launchctl(["bootout", target])
            DispatchQueue.main.async { ended() }
        }
    }

    /// How it ended, by its own last words; nil when it left none.
    var last: [String: Any]? {
        guard let d = try? Data(contentsOf: said) else { return nil }
        return d.split(separator: 10).compactMap { try? JSONSerialization.jsonObject(with: Data($0)) as? [String: Any] }.last { $0["done"] != nil || $0["error"] != nil }
    }
    func forget() { try? FileManager.default.removeItem(at: said) }

    func stop() { _ = LoginAgent.launchctl(["kill", "TERM", target]) }
}

/// Settings > General: which version this is, and a newer one when he asks for it. Nothing looks for updates by itself.
final class Updates: ObservableObject {
    static let shared = Updates()
    @Published var version = ""
    @Published var new: [String] = []        // what a newer version brings, one line each
    @Published var checked = false
    @Published var busy = false
    @Published var step = ""
    @Published var error = ""
    private let job = Job("update")
    private var finished = false
    var said: (String, String) -> Void = { _, _ in }   // a notification: title, words

    /// As the app starts. An update replaces the app that began it, so the new copy sees it through and says how it went.
    func goOn() {
        DispatchQueue.global(qos: .utility).async { [self] in
            let running = job.running, last = running ? nil : job.last
            DispatchQueue.main.async {
                if running { self.go() } else if let last { self.tell(done: last["done"] as? Bool == true, last["error"] as? String ?? "") }
            }
        }
    }

    private func tell(done: Bool, _ why: String) {
        job.forget()
        if done { said("Righthand is up to date", "The newer version is installed and running.") }
        else { error = why; said("Righthand could not be updated", why) }
    }

    /// look: also ask GitHub. Without it only the version is read, which needs no network.
    func check(look: Bool) {
        guard !busy else { return }
        if job.running { go(); return }     // begun by the copy of the app that this one has replaced
        if look { busy = true; step = "Looking for a newer version"; error = "" }
        var req = URLRequest(url: AGENT.appendingPathComponent("update"))
        req.httpMethod = "POST"; req.timeoutInterval = 60
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try? JSONSerialization.data(withJSONObject: ["look": look])
        URLSession.shared.dataTask(with: req) { data, _, _ in
            let got = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            DispatchQueue.main.async {
                if look { self.busy = false }
                self.version = got?["version"] as? String ?? self.version
                guard look else { return }
                self.error = got == nil ? "The assistant service is not answering." : got?["error"] as? String ?? ""
                self.new = got?["new"] as? [String] ?? []
                self.checked = self.error.isEmpty
            }
        }.resume()
    }

    func update() {
        guard !busy else { return }
        guard job.start("update.py", ["apply"]) else { error = "The update could not be started."; return }
        go()
    }

    private func go() {
        busy = true; step = "Updating"; error = ""; finished = false
        job.follow(heard: { [weak self] s in
            guard let self else { return }
            if let e = s["error"] as? String { self.error = e }
            if let t = s["step"] as? String { self.step = t }
            if s["done"] as? Bool == true { self.finished = true }
        }, ended: { [weak self] in
            guard let self else { return }
            self.busy = false
            if self.finished { self.new = []; self.checked = true } else if self.error.isEmpty { self.error = "The update stopped before it was done. In Terminal, righthand doctor says how things stand." }
            self.tell(done: self.finished, self.error)
            self.check(look: false)
        })
    }
}
