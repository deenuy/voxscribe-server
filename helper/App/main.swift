// VoxScribe Calendar Helper: holds this Mac's calendar and reminders permission for the engine.
//
//   opened by a person     its window shows what is allowed, and a button that asks
//   started by launchd     with --background: no window until a person opens the app
//
// It has no Dock icon. It asks for permission only when a person presses the button.

import AppKit
import os

let bundle = Bundle.main.bundleIdentifier ?? "com.voxscribe.calendar-helper"
let appVersion = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "0"
let logger = Logger(subsystem: bundle, category: "requests")

final class App: NSObject, NSApplicationDelegate {
    private let store = EventKitStore()
    private let background = CommandLine.arguments.contains("--background")
    private var server: Server?
    private var window: NSWindow?
    private let states = NSTextField(wrappingLabelWithString: "")
    private let button = NSButton(title: "", target: nil, action: nil)

    private var folder: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/VoxScribe Calendar Helper", isDirectory: true)
    }

    func applicationDidFinishLaunching(_ note: Notification) {
        let server = Server(folder: folder)
        do {
            try server.start(log: { done in
                logger.notice("op=\(done.operation, privacy: .public) code=\(done.code, privacy: .public) count=\(done.count)")
            }, handler: { [store] token, made in
                Handler(store: store, token: token, made: made, version: appVersion)
            })
            self.server = server
            logger.notice("serving version=\(appVersion, privacy: .public)")
        } catch ServerError.alreadyRunning {
            // The other copy answers the engine. This one can still show the window.
            if background { exit(0) }
        } catch {
            logger.error("not serving: \(String(describing: error), privacy: .public)")
            if background { exit(1) }             // launchd starts it again
        }
        if !background { show() }
    }

    func applicationShouldHandleReopen(_ app: NSApplication, hasVisibleWindows: Bool) -> Bool {
        show()
        return false
    }

    func applicationDidBecomeActive(_ note: Notification) { refresh() }

    func applicationShouldTerminateAfterLastWindowClosed(_ app: NSApplication) -> Bool { server == nil }

    private func show() {
        if window == nil {
            let title = NSTextField(labelWithString: "VoxScribe Calendar Helper")
            title.font = .boldSystemFont(ofSize: 15)
            let about = NSTextField(wrappingLabelWithString: """
                Lets the assistant on this Mac read your calendars and reminders. It adds an entry only \
                after you say yes. It cannot change or delete anything.
                """)
            button.target = self
            button.action = #selector(pressed)
            button.keyEquivalent = "\r"
            let stack = NSStackView(views: [title, about, states, button])
            stack.orientation = .vertical
            stack.alignment = .leading
            stack.spacing = 12
            stack.edgeInsets = NSEdgeInsets(top: 20, left: 20, bottom: 20, right: 20)
            for text in [about, states] { text.widthAnchor.constraint(equalToConstant: 360).isActive = true }
            let made = NSWindow(contentRect: .zero, styleMask: [.titled, .closable], backing: .buffered, defer: false)
            made.title = "VoxScribe Calendar Helper"
            made.contentView = stack
            made.isReleasedWhenClosed = false
            made.setContentSize(stack.fittingSize)
            made.center()
            window = made
        }
        refresh()
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    private func refresh() {
        guard let window else { return }
        let words: [Access: String] = [
            .granted: "allowed", .denied: "not allowed", .restricted: "blocked by a setting on this Mac",
            .notAsked: "not asked yet", .writeOnly: "add only, which is not enough"]
        states.stringValue = "Calendars: \(words[store.access(.calendar)]!)\nReminders: \(words[store.access(.reminders)]!)"
            + (server == nil ? "\nAnother copy of this app is answering the assistant." : "")
        let access = Kind.allCases.map(store.access)
        button.isHidden = access.allSatisfy { $0 == .granted }
        button.title = access.contains(.notAsked) ? "Ask for access" : "Open Privacy settings"
        window.setContentSize(window.contentView!.fittingSize)
    }

    /// The only place that asks. The system shows its question once for each; after a No, only System
    /// Settings can change the answer.
    @objc private func pressed() {
        let left = Kind.allCases.filter { store.access($0) == .notAsked }
        guard let first = left.first else {
            let pane = store.access(.calendar) == .granted ? "Privacy_Reminders" : "Privacy_Calendars"
            NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.preference.security?\(pane)")!)
            return
        }
        store.ask(first) { [self] in
            refresh()
            if left.count > 1 { store.ask(left[1]) { [self] in refresh() } }
        }
    }
}

let delegate = App()
NSApplication.shared.setActivationPolicy(.accessory)
NSApplication.shared.delegate = delegate
NSApplication.shared.run()
