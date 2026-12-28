// The wire format: one JSON object per line, one answer per request. Strict on the way in: an unknown
// field, a missing field or a wrong type is refused, and nothing is repaired.
//
//   {"v":1,"id":"<caller's>","token":"<from the token file>","op":"events","args":{...}}
//   {"v":1,"id":"<the same>","ok":true,"result":{...}}
//   {"v":1,"id":"<the same>","ok":false,"error":"<code>"}
//
// An instant is ISO 8601 in UTC with whole seconds. A day is yyyy-MM-dd. When allDay is true, start and
// end are days and end is the day after the last one.

import Foundation

enum Limits {
    static let protocolVersion = 1
    static let requestBytes = 16 * 1024
    static let windowDays = 35.0          // the widest range of events one request may ask for
    static let items = 200                // events or reminders in one answer
    static let title = 200                // characters
    static let eventDays = 31.0
}

enum Code: String, Error {
    case badRequest = "bad_request"
    case tooLarge = "too_large"
    case unauthorized
    case unsupportedVersion = "unsupported_version"
    case unknownOp = "unknown_op"
    case windowTooWide = "window_too_wide"
    case notPermitted = "not_permitted"
    case noDefaultList = "no_default_list"      // nowhere to put a new entry
    case outcomeUnknown = "outcome_unknown"     // an earlier try with this key may have made it
    case failed
}

enum When: Equatable {
    case instants(start: Date, end: Date)
    case days(start: String, end: String)
}

struct NewEvent {
    let key: String, title: String, when: When, zone: TimeZone
}

struct NewReminder {
    let key: String, title: String, due: Date?, zone: TimeZone
}

enum Operation {
    case status
    case calendars
    case events(from: Date, to: Date)
    case reminderLists
    case reminders
    case createEvent(NewEvent)
    case createReminder(NewReminder)
}

struct Request {
    let id: String
    let operation: Operation

    /// The token is checked before anything else about the request is looked at.
    static func parse(_ line: Data, token: String) throws -> Request {
        guard let whole = try? JSONSerialization.jsonObject(with: line), let object = whole as? [String: Any]
        else { throw Code.badRequest }
        guard let sent = object["token"] as? String, sameToken(sent, token) else { throw Code.unauthorized }
        var top = Fields(object)
        _ = try top.text("token", max: 128)
        let id = try top.text("id", max: 64)
        guard try top.integer("v") == Limits.protocolVersion else { throw Code.unsupportedVersion }
        let name = try top.text("op", max: 32)
        var args = Fields(try top.object("args"))
        try top.nothingElse()

        let operation: Operation
        switch name {
        case "status": operation = .status
        case "calendars": operation = .calendars
        case "reminder_lists": operation = .reminderLists
        case "reminders": operation = .reminders
        case "events":
            let from = try args.instant("start"), to = try args.instant("end")
            guard from < to else { throw Code.badRequest }
            guard to.timeIntervalSince(from) <= Limits.windowDays * 86_400 else { throw Code.windowTooWide }
            operation = .events(from: from, to: to)
        case "create_event":
            let key = try args.key("key"), title = try args.title("title"), zone = try args.zone("timeZone")
            let when: When
            if try args.flag("allDay") {
                let start = try args.day("start"), end = try args.day("end")
                guard let length = Days.between(start, end), length >= 1, Double(length) <= Limits.eventDays
                else { throw Code.badRequest }
                when = .days(start: start, end: end)
            } else {
                let start = try args.instant("start"), end = try args.instant("end")
                guard start < end, end.timeIntervalSince(start) <= Limits.eventDays * 86_400
                else { throw Code.badRequest }
                when = .instants(start: start, end: end)
            }
            operation = .createEvent(NewEvent(key: key, title: title, when: when, zone: zone))
        case "create_reminder":
            operation = .createReminder(NewReminder(
                key: try args.key("key"), title: try args.title("title"),
                due: args.has("due") ? try args.instant("due") : nil, zone: try args.zone("timeZone")))
        default: throw Code.unknownOp
        }
        try args.nothingElse()
        return Request(id: id, operation: operation)
    }
}

/// Compared in full whatever the first difference is.
func sameToken(_ a: String, _ b: String) -> Bool {
    let x = Array(a.utf8), y = Array(b.utf8)
    guard x.count == y.count, !y.isEmpty else { return false }
    return zip(x, y).reduce(UInt8(0)) { $0 | ($1.0 ^ $1.1) } == 0
}

/// One JSON object, read field by field; nothingElse() refuses what was not asked for.
struct Fields {
    private var left: [String: Any]

    init(_ object: [String: Any]) { left = object }

    func has(_ name: String) -> Bool { left[name] != nil }

    private mutating func take<T>(_ name: String, _ type: T.Type) throws -> T {
        guard let value = left.removeValue(forKey: name) as? T else { throw Code.badRequest }
        return value
    }

    mutating func object(_ name: String) throws -> [String: Any] { try take(name, [String: Any].self) }

    mutating func text(_ name: String, max: Int) throws -> String {
        let value = try take(name, String.self)
        guard !value.isEmpty, value.count <= max, value.utf8.count <= max * 4 else { throw Code.badRequest }
        return value
    }

    mutating func integer(_ name: String) throws -> Int {
        let value = try take(name, NSNumber.self)
        guard CFGetTypeID(value) != CFBooleanGetTypeID(), let whole = Int(exactly: value.doubleValue)
        else { throw Code.badRequest }
        return whole
    }

    mutating func flag(_ name: String) throws -> Bool {
        let value = try take(name, NSNumber.self)
        guard CFGetTypeID(value) == CFBooleanGetTypeID() else { throw Code.badRequest }
        return value.boolValue
    }

    mutating func key(_ name: String) throws -> String {
        let value = try text(name, max: 64)
        guard value.utf8.count >= 16, value.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) })
        else { throw Code.badRequest }
        return value
    }

    mutating func title(_ name: String) throws -> String {
        let value = try text(name, max: Limits.title)
        guard value == cleanTitle(value) else { throw Code.badRequest }
        return value
    }

    mutating func zone(_ name: String) throws -> TimeZone {
        guard let zone = TimeZone(identifier: try text(name, max: 64)) else { throw Code.badRequest }
        return zone
    }

    mutating func instant(_ name: String) throws -> Date {
        guard let date = Instant.parse(try text(name, max: 40)) else { throw Code.badRequest }
        return date
    }

    mutating func day(_ name: String) throws -> String {
        let value = try text(name, max: 10)
        guard Days.date(value) != nil else { throw Code.badRequest }
        return value
    }

    func nothingElse() throws {
        guard left.isEmpty else { throw Code.badRequest }
    }
}

/// A title as one line of bounded text: no control characters, single spaces.
func cleanTitle(_ raw: String?) -> String {
    let plain = String(String.UnicodeScalarView((raw ?? "").unicodeScalars.map {
        CharacterSet.controlCharacters.contains($0) || CharacterSet.newlines.contains($0) ? " " : $0
    }))
    return String(plain.split(separator: " ").joined(separator: " ").prefix(Limits.title))
}

enum Instant {
    private static func formatter() -> ISO8601DateFormatter {
        let made = ISO8601DateFormatter()
        made.formatOptions = [.withInternetDateTime]
        return made
    }

    static func parse(_ text: String) -> Date? { formatter().date(from: text) }
    static func text(_ date: Date) -> String { formatter().string(from: date) }
}

/// Calendar days as yyyy-MM-dd, which is what an all-day event is: it has no time zone.
enum Days {
    private static func calendar(_ zone: TimeZone) -> Calendar {
        var made = Calendar(identifier: .gregorian)
        made.timeZone = zone
        return made
    }

    private static let utc = TimeZone(identifier: "UTC")!

    /// The first moment of a day in `zone`; nil when there is no such day.
    static func date(_ text: String, in zone: TimeZone = utc) -> Date? {
        let parts = text.split(separator: "-", omittingEmptySubsequences: false)
        guard text.utf8.count == 10, parts.map(\.count) == [4, 2, 2],
              text.utf8.allSatisfy({ (48...57).contains($0) || $0 == 45 }) else { return nil }
        let numbers = parts.compactMap { Int($0) }
        let wanted = DateComponents(year: numbers[0], month: numbers[1], day: numbers[2])
        guard let found = calendar(zone).date(from: wanted), self.text(found, in: zone) == text else { return nil }
        return calendar(zone).startOfDay(for: found)
    }

    static func text(_ date: Date, in zone: TimeZone) -> String {
        let c = calendar(zone).dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", c.year!, c.month!, c.day!)
    }

    static func between(_ start: String, _ end: String) -> Int? {
        guard let a = date(start), let b = date(end) else { return nil }
        return Int((b.timeIntervalSince(a) / 86_400).rounded())
    }

    /// The days an all-day event covers, the last one excluded. EventKit keeps such an event as moments
    /// in the Mac's zone and ends it either a second before midnight or at midnight.
    static func covered(from start: Date, to end: Date, in zone: TimeZone) -> (start: String, end: String) {
        let last = max(start, end.addingTimeInterval(-1))
        let after = calendar(zone).date(byAdding: .day, value: 1, to: calendar(zone).startOfDay(for: last))!
        return (text(start, in: zone), text(after, in: zone))
    }

    /// A reminder's due date: a day, or an instant when it has a time of day.
    static func due(_ parts: DateComponents?, zone: TimeZone) -> String? {
        guard let parts, let year = parts.year, let month = parts.month, let day = parts.day else { return nil }
        guard let hour = parts.hour else { return String(format: "%04d-%02d-%02d", year, month, day) }
        let wanted = DateComponents(year: year, month: month, day: day, hour: hour, minute: parts.minute ?? 0)
        return calendar(parts.timeZone ?? zone).date(from: wanted).map(Instant.text)
    }
}
