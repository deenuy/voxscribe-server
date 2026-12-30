// The real store. It never asks for permission: Handler checks access() first, and only the button in
// the window calls ask().

import EventKit
import Foundation

final class EventKitStore: Store {
    static let reminderWaitS = 4.0

    private let guarded = NSLock()
    private var made: (store: EKEventStore, access: [Access])?

    var zone: TimeZone { TimeZone.current }

    func access(_ kind: Kind) -> Access {
        switch EKEventStore.authorizationStatus(for: kind == .calendar ? .event : .reminder) {
        case .fullAccess: return .granted
        case .writeOnly: return .writeOnly
        case .restricted: return .restricted
        case .denied: return .denied
        case .notDetermined: return .notAsked
        @unknown default: return .denied
        }
    }

    /// A store opened before permission was given stays empty, so a change of access opens a new one.
    private func opened() -> EKEventStore {
        guarded.lock()
        defer { guarded.unlock() }
        let now = Kind.allCases.map(access)
        if let made, made.access == now { return made.store }
        let store = EKEventStore()
        made = (store, now)
        return store
    }

    /// The system's own question, for the button in the window.
    func ask(_ kind: Kind, then: @escaping () -> Void) {
        let done: (Bool, Error?) -> Void = { _, _ in DispatchQueue.main.async(execute: then) }
        if kind == .calendar {
            opened().requestFullAccessToEvents(completion: done)
        } else {
            opened().requestFullAccessToReminders(completion: done)
        }
    }

    func lists(_ kind: Kind) throws -> [ListInfo] {
        let store = opened()
        let preferred = kind == .calendar ? store.defaultCalendarForNewEvents : store.defaultCalendarForNewReminders()
        return store.calendars(for: kind == .calendar ? .event : .reminder).map {
            ListInfo(id: $0.calendarIdentifier, title: $0.title, writable: $0.allowsContentModifications,
                     isDefault: $0.calendarIdentifier == preferred?.calendarIdentifier)
        }
    }

    /// Repeating events come back as their occurrences. Cancelled events and invitations the person has
    /// declined are left out, as Calendar does.
    func events(from: Date, to: Date) throws -> [EventInfo] {
        let store = opened()
        let found = store.events(matching: store.predicateForEvents(withStart: from, end: to, calendars: nil))
        return found.compactMap { event in
            guard event.status != .canceled, let start = event.startDate, let end = event.endDate,
                  !(event.attendees ?? []).contains(where: { $0.isCurrentUser && $0.participantStatus == .declined })
            else { return nil }
            // The location, link and notes are read only to find a place and a meeting link: none of them is sent.
            let tentative = event.availability == .tentative
                || (event.attendees ?? []).contains { $0.isCurrentUser && $0.participantStatus == .tentative }
            return EventInfo(id: event.eventIdentifier ?? event.calendarItemIdentifier, title: event.title ?? "",
                             start: start, end: end, allDay: event.isAllDay, calendar: event.calendar?.title ?? "",
                             place: Clues.place(event.location),
                             online: Clues.online([event.location, event.url?.absoluteString, event.notes]),
                             recurring: event.hasRecurrenceRules, tentative: tentative)
        }
    }

    func openReminders() throws -> [ReminderInfo] {
        let store = opened(), here = zone
        let wanted = store.predicateForIncompleteReminders(withDueDateStarting: nil, ending: nil, calendars: nil)
        let arrived = DispatchSemaphore(value: 0)
        let box = Box<[ReminderInfo]?>(nil)
        let request = store.fetchReminders(matching: wanted) { found in
            box.value = found?.map {
                ReminderInfo(id: $0.calendarItemIdentifier, title: $0.title ?? "", list: $0.calendar?.title ?? "",
                             due: Days.due($0.dueDateComponents, zone: here))
            }
            arrived.signal()
        }
        guard arrived.wait(timeout: .now() + Self.reminderWaitS) == .success else {
            store.cancelFetchRequest(request)
            throw Code.failed
        }
        guard let reminders = box.value else { throw Code.failed }
        return reminders
    }

    func create(_ wanted: NewEvent) throws -> String {
        let store = opened()
        guard let calendar = store.defaultCalendarForNewEvents else { throw Code.noDefaultList }
        let event = EKEvent(eventStore: store)
        event.calendar = calendar
        event.title = wanted.title
        switch wanted.when {
        case .instants(let start, let end):
            event.timeZone = wanted.zone
            (event.startDate, event.endDate) = (start, end)
        case .days(let start, let end):
            guard let first = Days.date(start, in: zone), let after = Days.date(end, in: zone)
            else { throw Code.badRequest }
            event.isAllDay = true
            (event.startDate, event.endDate) = (first, after.addingTimeInterval(-1))
        }
        try store.save(event, span: .thisEvent, commit: true)
        return event.eventIdentifier ?? event.calendarItemIdentifier
    }

    func create(_ wanted: NewReminder) throws -> String {
        let store = opened()
        guard let list = store.defaultCalendarForNewReminders() else { throw Code.noDefaultList }
        let reminder = EKReminder(eventStore: store)
        reminder.calendar = list
        reminder.title = wanted.title
        if let due = wanted.due {
            var here = Calendar(identifier: .gregorian)
            here.timeZone = wanted.zone
            reminder.dueDateComponents = here.dateComponents([.calendar, .timeZone, .year, .month, .day, .hour, .minute],
                                                             from: due)
            reminder.addAlarm(EKAlarm(absoluteDate: due))        // without one, Reminders says nothing at the time
        }
        try store.save(reminder, commit: true)
        return reminder.calendarItemIdentifier
    }
}

private final class Box<T>: @unchecked Sendable {
    var value: T
    init(_ value: T) { self.value = value }
}
