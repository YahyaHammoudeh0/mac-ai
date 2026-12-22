// The last conversations with Ask Righthand, so that closing the island does not throw an answer away. They are kept
// in one file only this account can read, on this Mac, and can be switched off or cleared in Settings.

import Foundation

struct Conversation: Codable, Identifiable, Equatable {
    struct Turn: Codable, Equatable { let role: String; let content: String }
    var id = UUID()
    var at = Date()
    var app = ""             // the app he was in
    var turns: [Turn] = []

    var question: String { turns.last { $0.role == "user" }?.content ?? "" }
    var answer: String { turns.last { $0.role == "assistant" }?.content ?? "" }
    var title: String { (turns.first { $0.role == "user" }?.content ?? "").replacingOccurrences(of: "\n", with: " ") }
}

enum Conversations {
    static let keep = 30
    static let file = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Righthand/conversations.json")
    private static var read: [Conversation]?

    /// The newest first.
    static var all: [Conversation] {
        if let read { return read }
        let got = (try? Data(contentsOf: file)).flatMap { try? JSONDecoder().decode([Conversation].self, from: $0) } ?? []
        read = got
        return got
    }

    static func save(_ c: Conversation) {
        guard Pref.keepConversations, !c.turns.isEmpty else { return }
        write(Array(([c] + all.filter { $0.id != c.id }).prefix(keep)))
    }

    static func clear() { read = []; try? FileManager.default.removeItem(at: file); FindModel.changed() }

    private static func write(_ list: [Conversation]) {
        read = list
        guard let data = try? JSONEncoder().encode(list) else { return }
        try? FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        do {
            try data.write(to: file, options: .atomic)
            try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file.path)
        } catch { log("conversations not saved: \(error.localizedDescription)") }
    }
}
