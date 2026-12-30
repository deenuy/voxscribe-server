// Checks for everything that does not need EventKit, and a way to serve made-up entries over the real
// socket. This program does not link EventKit, so it can neither read a calendar nor ask for permission.
//
//   helper-tests                 run the checks
//   helper-tests serve <folder>  serve the made-up store below, for tests/test_apple_helper_swift.py

import Foundation

var failures = 0
func check(_ ok: Bool, _ what: String, line: Int = #line) {
    if !ok { failures += 1; print("FAILED line \(line): \(what)") }
}
func code(_ body: () throws -> Void) -> Code? {
    do { try body(); return nil } catch { return error as? Code ?? .failed }
}

final class MadeUp: Store {
    var zone = TimeZone(identifier: "America/Toronto")!
    var allowed: [Kind: Access] = [.calendar: .granted, .reminders: .granted]
    var events: [EventInfo] = [], reminders: [ReminderInfo] = []
    var asked: (Date, Date)?, madeEvents: [NewEvent] = [], madeReminders: [NewReminder] = []
    var refuse = false

    func access(_ kind: Kind) -> Access { allowed[kind]! }
    func lists(_ kind: Kind) throws -> [ListInfo] {
        [ListInfo(id: "l1", title: kind == .calendar ? "Home" : "Errands", writable: true, isDefault: true)]
    }
    func events(from: Date, to: Date) throws -> [EventInfo] { asked = (from, to); return events }
    func openReminders() throws -> [ReminderInfo] { reminders }
    func create(_ event: NewEvent) throws -> String {
        if refuse { throw Code.noDefaultList }
        madeEvents.append(event)
        return "event-\(madeEvents.count)"
    }
    func create(_ reminder: NewReminder) throws -> String {
        madeReminders.append(reminder)
        return "reminder-\(madeReminders.count)"
    }
}

let temporary = URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent("helper-tests-\(getpid())")
try! FileManager.default.createDirectory(at: temporary, withIntermediateDirectories: true)
let at = Instant.parse("2026-12-28T15:00:00Z")!

func sample() -> MadeUp {
    let store = MadeUp()
    store.events = [
        EventInfo(id: "e2", title: "Lunch\nwith  Sam", start: at.addingTimeInterval(7200), end: at.addingTimeInterval(10_800),
                  allDay: false, calendar: "Home"),
        EventInfo(id: "e1", title: "Dentist", start: at, end: at.addingTimeInterval(3600), allDay: false, calendar: "Home"),
        EventInfo(id: "e3", title: "Holiday", start: Days.date("2026-12-29", in: store.zone)!,
                  end: Days.date("2026-12-30", in: store.zone)!.addingTimeInterval(-1), allDay: true, calendar: "Home")]
    store.reminders = [ReminderInfo(id: "r1", title: "Milk", list: "Errands", due: nil),
                       ReminderInfo(id: "r2", title: "Post", list: "Errands", due: "2026-12-30")]
    return store
}

if CommandLine.arguments.count == 3, CommandLine.arguments[1] == "serve" {
    let server = Server(folder: URL(fileURLWithPath: CommandLine.arguments[2]))
    do {
        try server.start(log: { print("op=\($0.operation) code=\($0.code) count=\($0.count)"); fflush(stdout) },
                         handler: { Handler(store: sample(), token: $0, made: $1, version: "test") })
    } catch { print("not serving: \(error)"); exit(1) }
    print("serving"); fflush(stdout)
    while true { sleep(60) }
}

let key = String(repeating: "ab", count: 16)
var logs = 0
func handler(_ store: Store) -> Handler {
    logs += 1
    return Handler(store: store, token: "secret", made: CreateLog(file: temporary.appendingPathComponent("log\(logs)")), version: "9")
}
func ask(_ handler: Handler, _ op: String, _ args: String = "{}", token: String = "secret", v: String = "1",
         extra: String = "") -> [String: Any] {
    let line = Data(#"{"v":\#(v),"id":"q1","token":"\#(token)","op":"\#(op)","args":\#(args)\#(extra)}"#.utf8)
    let reply = handler.answer(line).reply
    check(reply.last == 10 && !reply.dropLast().contains(10), "an answer is one line")
    return try! JSONSerialization.jsonObject(with: reply) as! [String: Any]
}
func error(_ answer: [String: Any]) -> String? { answer["error"] as? String }
func result(_ answer: [String: Any]) -> [String: Any] { answer["result"] as? [String: Any] ?? [:] }

// The envelope
do {
    let h = handler(sample())
    let answer = ask(h, "status")
    check(answer["id"] as? String == "q1" && answer["ok"] as? Bool == true && answer["v"] as? Int == 1, "envelope")
    check(result(answer)["calendar"] as? String == "granted", "status")
    check(error(ask(h, "status", token: "wrong!")) == "unauthorized", "wrong token")
    check(error(ask(h, "nonsense", token: "")) == "unauthorized", "the token is judged first")
    check(error(ask(h, "status", v: "2")) == "unsupported_version", "version")
    check(error(ask(h, "status", v: "true")) == "bad_request", "a flag is not a version")
    check(error(ask(h, "delete_event")) == "unknown_op", "there is no delete")
    check(error(ask(h, "update_event")) == "unknown_op", "there is no update")
    check(error(ask(h, "status", extra: #","more":1"#)) == "bad_request", "unknown field")
    check(error(ask(h, "status", #"{"x":1}"#)) == "bad_request", "unknown argument")
    for bad in ["", "[]", "nothing", "{", #"{"token":"secret"}"#, String(repeating: "[", count: 9000)] {
        let reply = String(decoding: h.answer(Data(bad.utf8)).reply, as: UTF8.self)
        check(reply.contains(#""ok":false"#), "malformed is refused: \(bad.prefix(12))")
    }
    check(!sameToken("", "") && !sameToken("a", "ab") && sameToken("ab", "ab"), "token comparison")
}

// Events
do {
    let store = sample(), h = handler(store)
    let day = #"{"start":"2026-12-28T05:00:00Z","end":"2026-12-29T05:00:00Z"}"#
    let found = result(ask(h, "events", day))
    let events = found["events"] as! [[String: Any]]
    check(events.map { $0["id"] as! String } == ["e1", "e2", "e3"], "in time order")
    check(events[0]["start"] as? String == "2026-12-28T15:00:00Z", "an instant in UTC")
    check(events[1]["title"] as? String == "Lunch with Sam", "a title is one line")
    check(events[2]["start"] as? String == "2026-12-29" && events[2]["end"] as? String == "2026-12-30", "all day as days")
    check(Set(events[0].keys) == ["id", "title", "start", "end", "allDay", "calendar", "place", "online", "recurring", "tentative"], "and the clues, nothing more")
    check(events[0]["place"] is NSNull && events[0]["online"] as? Bool == false, "no clue is set when there is none")
    check(found["truncated"] as? Bool == false, "not cut")
    check(store.asked! == (Instant.parse("2026-12-28T05:00:00Z")!, Instant.parse("2026-12-29T05:00:00Z")!), "window")
    check(error(ask(h, "events", #"{"start":"2026-12-28T05:00:00Z","end":"2027-12-29T05:00:00Z"}"#)) == "window_too_wide", "wide")
    check(error(ask(h, "events", #"{"start":"2026-12-29T05:00:00Z","end":"2026-12-28T05:00:00Z"}"#)) == "bad_request", "backwards")
    check(error(ask(h, "events", #"{"start":"tomorrow","end":"2026-12-28T05:00:00Z"}"#)) == "bad_request", "not a date")
    store.events = (0..<500).map { EventInfo(id: "\($0)", title: String(repeating: "x", count: 999), start: at, end: at,
                                             allDay: false, calendar: "Home") }
    let many = result(ask(h, "events", day))
    let kept = many["events"] as! [[String: Any]]
    check(kept.count == Limits.items && many["truncated"] as? Bool == true, "bounded")
    check((kept[0]["title"] as! String).count == Limits.title, "a title is bounded")
}

// Permission
do {
    let store = sample(), h = handler(store)
    for state in [Access.notAsked, .denied, .restricted, .writeOnly] {
        store.allowed = [.calendar: state, .reminders: state]
        check(result(ask(h, "status"))["reminders"] as? String == state.rawValue, "status says \(state)")
        for (op, args) in [("calendars", "{}"), ("reminder_lists", "{}"), ("reminders", "{}"),
                           ("events", #"{"start":"2026-12-28T05:00:00Z","end":"2026-12-29T05:00:00Z"}"#),
                           ("create_reminder", #"{"key":"\#(key)","title":"Milk","timeZone":"UTC"}"#)] {
            check(error(ask(h, op, args)) == "not_permitted", "\(op) while \(state)")
        }
    }
    check(store.asked == nil && store.madeReminders.isEmpty, "the store is not touched without access")
}

// Reminders and lists
do {
    let h = handler(sample())
    let reminders = result(ask(h, "reminders"))["reminders"] as! [[String: Any]]
    check(reminders.map { $0["id"] as! String } == ["r2", "r1"], "due ones first")
    check(reminders[0]["due"] as? String == "2026-12-30" && reminders[1]["due"] is NSNull, "due")
    let lists = result(ask(h, "calendars"))["lists"] as! [[String: Any]]
    check(lists[0]["isDefault"] as? Bool == true, "lists")
}

// Creating
do {
    let store = sample(), h = handler(store)
    let event = #"{"key":"\#(key)","title":"Dentist","allDay":false,"start":"2026-12-28T15:00:00Z","end":"2026-12-28T16:00:00Z","timeZone":"America/Toronto"}"#
    check(result(ask(h, "create_event", event))["id"] as? String == "event-1", "created")
    check(result(ask(h, "create_event", event))["id"] as? String == "event-1" && store.madeEvents.count == 1, "a retry makes none")
    let other = event.replacingOccurrences(of: key, with: String(repeating: "cd", count: 16))
    for (from, to) in [("Dentist", ""), ("Dentist", #"a\nb"#), ("Dentist", String(repeating: "x", count: 201)),
                       ("16:00", "14:00"), ("America/Toronto", "Nowhere/Here"), ("false", "0"), ("false", "true"),
                       ("2026-12-28T16", "2027-12-28T16")] {
        check(error(ask(h, "create_event", other.replacingOccurrences(of: from, with: to))) == "bad_request", "refused: \(to.prefix(12))")
    }
    check(store.madeEvents.count == 1, "nothing was made by a refused request")
    let days = #"{"key":"\#(String(repeating: "ef", count: 16))","title":"Trip","allDay":true,"start":"2026-12-30","end":"2027-01-02","timeZone":"UTC"}"#
    check(result(ask(h, "create_event", days))["id"] as? String == "event-2", "all day")
    check(store.madeEvents[1].when == .days(start: "2026-12-30", end: "2027-01-02"), "over a new year")
    store.refuse = true
    check(error(ask(h, "create_event", other)) == "no_default_list", "the store's refusal")
    store.refuse = false
    check(result(ask(h, "create_event", other))["id"] as? String == "event-3", "a try that made nothing can be repeated")
    let due = #"{"key":"\#(String(repeating: "12", count: 16))","title":"Milk","due":"2026-12-28T15:00:00Z","timeZone":"UTC"}"#
    check(result(ask(h, "create_reminder", due))["id"] as? String == "reminder-1" && store.madeReminders[0].due == at, "reminder")
}

// A creation that was cut short is never tried again, in this process or the next
do {
    let file = temporary.appendingPathComponent("cut")
    try! Data("\(key) ?\n".utf8).write(to: file)
    check(code { _ = try CreateLog(file: file).once(key) { "new" } } == .outcomeUnknown, "cut short")
    let log = CreateLog(file: temporary.appendingPathComponent("again"))
    _ = try! log.once(key) { "made here" }
    check(try! CreateLog(file: temporary.appendingPathComponent("again")).once(key) { "twice" } == "made here", "kept over a restart")
    check(code { _ = try CreateLog(file: URL(fileURLWithPath: "/nowhere/log")).once(key) { "new" } } == .failed, "no log, no entry")
    let long = temporary.appendingPathComponent("long")
    try! Data((0..<3000).map { "\($0) id\($0)\n" }.joined().utf8).write(to: long)
    _ = CreateLog(file: long)
    check(try! String(contentsOf: long, encoding: .utf8).split(separator: "\n").count == CreateLog.kept * 2, "the log is bounded")
}

// Days: zones, both ends EventKit uses, and the clocks changing
do {
    let toronto = TimeZone(identifier: "America/Toronto")!, tokyo = TimeZone(identifier: "Asia/Tokyo")!
    let start = Days.date("2026-12-24", in: toronto)!, midnight = Days.date("2026-12-26", in: toronto)!
    for end in [midnight, midnight.addingTimeInterval(-1)] {
        check(Days.covered(from: start, to: end, in: toronto) == ("2026-12-24", "2026-12-26"), "two days")
    }
    check(Days.covered(from: start, to: start, in: toronto) == ("2026-12-24", "2026-12-25"), "no length is one day")
    check(Instant.text(Days.date("2026-12-24", in: tokyo)!) == "2026-12-23T15:00:00Z", "a day starts by its zone")
    let spring = Days.date("2026-03-08", in: toronto)!, fall = Days.date("2026-11-01", in: toronto)!
    check(Days.date("2026-03-09", in: toronto)!.timeIntervalSince(spring) == 23 * 3600, "a 23 hour day")
    check(Days.date("2026-11-02", in: toronto)!.timeIntervalSince(fall) == 25 * 3600, "a 25 hour day")
    check(Days.covered(from: spring, to: spring.addingTimeInterval(23 * 3600 - 1), in: toronto) == ("2026-03-08", "2026-03-09"), "all day, 23 hours")
    check(Days.covered(from: fall, to: fall.addingTimeInterval(25 * 3600 - 1), in: toronto) == ("2026-11-01", "2026-11-02"), "all day, 25 hours")
    check(Days.between("2026-03-07", "2026-03-09") == 2, "days are counted without a zone")
    for bad in ["2026-02-30", "2026-13-01", "26-1-1", "2026-1-011", "2026/01/01", ""] { check(Days.date(bad) == nil, "no such day \(bad)") }
    check(Days.due(DateComponents(year: 2026, month: 12, day: 30), zone: toronto) == "2026-12-30", "due on a day")
    check(Days.due(DateComponents(year: 2026, month: 12, day: 30, hour: 9), zone: toronto) == "2026-12-30T14:00:00Z", "due here")
    check(Days.due(DateComponents(timeZone: tokyo, year: 2026, month: 12, day: 30, hour: 9), zone: toronto) == "2026-12-30T00:00:00Z", "due in its own zone")
    check(Days.due(nil, zone: toronto) == nil && Days.due(DateComponents(hour: 9), zone: toronto) == nil, "no due date")
    check(cleanTitle("a\u{0}b\u{2028}c") == "a b c" && cleanTitle(nil) == "", "titles")
    check(Clues.place("Room 4, Main Street") == "Room 4, Main Street" && Clues.place(nil) == nil && Clues.place("  ") == nil,
          "a plain place is kept")
    check(Clues.place("https://zoom.us/j/123") == nil && Clues.place("+1 (416) 555-0100") == nil,
          "a link or a phone number is not a place")
    check(Clues.online([nil, "meet.google.com/abc-defg-hij", nil]) && Clues.online(["Join: https://example.org/x", nil, nil]),
          "a meeting link is online")
    check(!Clues.online(["Dentist, floor 2", nil, "Bring the forms"]), "no link is not online")
    // A meeting entry: the clues come through, and the link text does not.
    let clued = MadeUp()
    clued.events = [EventInfo(id: "c1", title: "Call", start: at, end: at.addingTimeInterval(600), allDay: false,
                              calendar: "Home", place: Clues.place("12 Main Street"), online: true, recurring: true,
                              tentative: true)]
    let shown = (result(ask(handler(clued), "events", #"{"start":"2026-12-28T05:00:00Z","end":"2026-12-29T05:00:00Z"}"#))["events"] as! [[String: Any]])[0]
    check(shown["place"] as? String == "12 Main Street" && shown["online"] as? Bool == true
          && shown["recurring"] as? Bool == true && shown["tentative"] as? Bool == true, "the clues are sent")
    check(!shown.values.contains { ($0 as? String ?? "").contains("zoom") }, "a link never leaves the helper")
}

try? FileManager.default.removeItem(at: temporary)
print(failures == 0 ? "ok" : "\(failures) failed")
exit(failures == 0 ? 0 : 1)
