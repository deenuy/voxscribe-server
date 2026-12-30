// What a request does, over a store that the app fills with EventKit and the tests with made-up entries.
// Nothing here asks for permission. No answer holds notes, attendees or a meeting link. An entry's place
// is sent only when it is a plain place: a link or a phone number is left out (see Clues).

import Foundation

enum Kind: String, CaseIterable { case calendar, reminders }

enum Access: String {
    case granted, denied, restricted
    case notAsked = "not_asked"
    case writeOnly = "write_only"
}

struct ListInfo { let id: String, title: String, writable: Bool, isDefault: Bool }

/// An entry. The last four are optional clues: `place` is the entry's place when it is a plain place,
/// `online` says a meeting link is in it (the link is never sent), `recurring` and `tentative` say what
/// the calendar says of it.
struct EventInfo {
    let id: String, title: String, start: Date, end: Date, allDay: Bool, calendar: String
    var place: String? = nil
    var online = false, recurring = false, tentative = false
}

/// What the helper passes on about an entry without passing its text on. A place is kept only when it is
/// a plain place: a link or a phone number is left out. A meeting link is noticed, and never sent.
enum Clues {
    private static let links = ["://", "www.", "zoom.us", "meet.google.com", "teams.microsoft.com", "webex.com"]

    static func isLink(_ text: String) -> Bool {
        let lower = text.lowercased()
        return links.contains { lower.contains($0) }
    }

    static func isPhone(_ text: String) -> Bool {
        text.filter(\.isNumber).count >= 7 && text.allSatisfy { $0.isNumber || " +-().".contains($0) }
    }

    /// The place as it is shown, or nil when there is none, or it is a link or a phone number.
    static func place(_ raw: String?) -> String? {
        let text = cleanTitle(raw)
        return text.isEmpty || isLink(text) || isPhone(text) ? nil : text
    }

    /// True when any of the texts (location, url, notes) holds a meeting link.
    static func online(_ texts: [String?]) -> Bool {
        texts.contains { isLink(cleanTitle($0)) }
    }
}

struct ReminderInfo { let id: String, title: String, list: String, due: String? }

protocol Store {
    var zone: TimeZone { get }                      // the zone the store keeps its days in
    func access(_ kind: Kind) -> Access
    func lists(_ kind: Kind) throws -> [ListInfo]
    func events(from: Date, to: Date) throws -> [EventInfo]
    func openReminders() throws -> [ReminderInfo]
    func create(_ event: NewEvent) throws -> String         // the new entry's id
    func create(_ reminder: NewReminder) throws -> String
}

/// One line for the log: the operation, a code and a count. Never a title, a date or an identifier.
struct Outcome { let operation: String, code: String, count: Int }

final class Handler {
    private let store: Store, token: String, made: CreateLog, version: String

    init(store: Store, token: String, made: CreateLog, version: String) {
        (self.store, self.token, self.made, self.version) = (store, token, made, version)
    }

    func answer(_ line: Data) -> (reply: Data, outcome: Outcome) {
        var id = "", name = "unread"
        do {
            let request = try Request.parse(line, token: token)
            id = request.id
            name = Self.name(request.operation)
            let (result, count) = try run(request.operation)
            return (Self.line(["id": id, "ok": true, "result": result]), Outcome(operation: name, code: "ok", count: count))
        } catch {
            let code = (error as? Code) ?? .failed
            return (Self.refusal(code, id: id), Outcome(operation: name, code: code.rawValue, count: 0))
        }
    }

    static func refusal(_ code: Code, id: String = "") -> Data {
        line(["id": id, "ok": false, "error": code.rawValue])
    }

    private static func line(_ object: [String: Any]) -> Data {
        var whole = object
        whole["v"] = Limits.protocolVersion
        let data = try? JSONSerialization.data(withJSONObject: whole, options: [.sortedKeys, .withoutEscapingSlashes])
        return (data ?? Data(#"{"v":1,"id":"","ok":false,"error":"failed"}"#.utf8)) + Data([10])
    }

    private static func name(_ operation: Operation) -> String {
        switch operation {
        case .status: return "status"
        case .calendars: return "calendars"
        case .events: return "events"
        case .reminderLists: return "reminder_lists"
        case .reminders: return "reminders"
        case .createEvent: return "create_event"
        case .createReminder: return "create_reminder"
        }
    }

    private func need(_ kind: Kind) throws {
        guard store.access(kind) == .granted else { throw Code.notPermitted }
    }

    private func run(_ operation: Operation) throws -> ([String: Any], Int) {
        switch operation {
        case .status:
            return (["version": version, "calendar": store.access(.calendar).rawValue,
                     "reminders": store.access(.reminders).rawValue], 0)
        case .calendars, .reminderLists:
            var kind = Kind.calendar
            if case .reminderLists = operation { kind = .reminders }
            try need(kind)
            return listed(try store.lists(kind), as: "lists") {
                ["id": $0.id, "title": cleanTitle($0.title), "writable": $0.writable, "isDefault": $0.isDefault]
            }
        case .events(let from, let to):
            try need(.calendar)
            let found = try store.events(from: from, to: to).sorted { ($0.start, $0.title) < ($1.start, $1.title) }
            return listed(found, as: "events") { event in
                var start = Instant.text(event.start), end = Instant.text(max(event.start, event.end))
                if event.allDay { (start, end) = Days.covered(from: event.start, to: event.end, in: self.store.zone) }
                return ["id": event.id, "title": cleanTitle(event.title), "start": start, "end": end,
                        "allDay": event.allDay, "calendar": cleanTitle(event.calendar),
                        "place": event.place ?? NSNull(), "online": event.online,
                        "recurring": event.recurring, "tentative": event.tentative]
            }
        case .reminders:
            try need(.reminders)
            // Those with a due date first, soonest first; then the rest by title.
            let found = try store.openReminders().sorted { ($0.due ?? "~", $0.title) < ($1.due ?? "~", $1.title) }
            return listed(found, as: "reminders") {
                ["id": $0.id, "title": cleanTitle($0.title), "list": cleanTitle($0.list), "due": $0.due ?? NSNull()]
            }
        case .createEvent(let event):
            try need(.calendar)
            return (["id": try made.once(event.key) { try store.create(event) }], 1)
        case .createReminder(let reminder):
            try need(.reminders)
            return (["id": try made.once(reminder.key) { try store.create(reminder) }], 1)
        }
    }

    private func listed<T>(_ all: [T], as name: String, _ row: (T) -> [String: Any]) -> ([String: Any], Int) {
        let kept = all.prefix(Limits.items).map(row)
        return ([name: kept, "truncated": all.count > kept.count], kept.count)
    }
}

/// Which creations were already done, so that a retry with the same key makes nothing new. One line per
/// step in a private file: the key, then "?" before the entry is made and its id (or "!") after. A key
/// left at "?" was cut short, so nobody can say whether the entry exists and it is not tried again.
final class CreateLog {
    static let kept = 500
    private let file: URL
    private var known: [String: String] = [:]

    init(file: URL) {
        self.file = file
        let lines = ((try? String(contentsOf: file, encoding: .utf8)) ?? "").split(separator: "\n")
        for line in lines.suffix(Self.kept * 2) {
            let parts = line.split(separator: " ", maxSplits: 1).map(String.init)
            if parts.count == 2 { known[parts[0]] = parts[1] }
        }
        if lines.count > Self.kept * 2 {
            let text = known.map { "\($0.key) \($0.value)\n" }.joined()
            try? Data(text.utf8).write(to: file, options: .atomic)
            chmod(file.path, 0o600)
        }
    }

    func once(_ key: String, _ create: () throws -> String) throws -> String {
        switch known[key] {
        case "?": throw Code.outcomeUnknown
        case .some(let id) where id != "!": return id
        default: break
        }
        try note(key, "?")
        do {
            let id = try create()
            known[key] = id                        // even when the next line cannot be written
            try? note(key, id)
            return id
        } catch {
            try? note(key, "!")
            throw error
        }
    }

    private func note(_ key: String, _ value: String) throws {
        let out = open(file.path, O_WRONLY | O_APPEND | O_CREAT | O_NOFOLLOW, 0o600)
        guard out >= 0 else { throw Code.failed }
        defer { close(out) }
        let line = Array("\(key) \(value.replacingOccurrences(of: "\n", with: " "))\n".utf8)
        guard write(out, line, line.count) == line.count else { throw Code.failed }
        known[key] = value
    }
}
