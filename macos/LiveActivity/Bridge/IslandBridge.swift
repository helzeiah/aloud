// The app side of aloud's Live Activity, as a dylib the Python process loads
// with ctypes (app/island.py). C entry points only; every ActivityKit call
// hops to the main thread, which in aloud is AppKit's run loop.
//
// macOS starts a Live Activity only for a visible app in front. aloud is a
// menu bar (accessory) app with no window, so show() first tries in the
// background and, if that's refused and the caller allows it, brings aloud
// forward with an all-but-invisible window for the request and hands the
// focus straight back (~150 ms). Updates to a running activity need neither.
import ActivityKit
import AppKit
import Foundation

private func log(_ s: String) {
    FileHandle.standardError.write(("island: " + s + "\n").data(using: .utf8)!)
}

@available(macOS 27.3, *)
@MainActor
final class IslandBridge {
    static let shared = IslandBridge()
    private var activity: Activity<AloudAttributes>?
    private var starting = false
    /// A start macOS refused ("visibility": aloud wasn't in front). Updates
    /// only refresh `pending` until aloud next comes forward (its settings
    /// window, an island tap), which starts it with the latest state.
    private var waiting = false
    private var pending: ActivityContent<AloudAttributes.ContentState>?
    /// 0 none, 1 live, 2 refused (not in front), 3 activities disabled, 4 failed
    var status: Int32 = 0

    private init() {
        for name in [NSApplication.didBecomeActiveNotification, NSWindow.didBecomeKeyNotification] {
            NotificationCenter.default.addObserver(forName: name, object: nil, queue: .main) { _ in
                MainActor.assumeIsolated {
                    let b = IslandBridge.shared
                    guard b.waiting, !b.starting, b.activity == nil, let c = b.pending else { return }
                    if b.request(c) { log("started when aloud came forward") }
                }
            }
        }
    }

    private var isLive: Bool {
        activity.map { $0.activityState == .active || $0.activityState == .stale } ?? false
    }

    @discardableResult
    private func request(_ content: ActivityContent<AloudAttributes.ContentState>,
                         quiet: Bool = false) -> Bool {
        for old in Activity<AloudAttributes>.activities {
            Task { await old.end(nil, dismissalPolicy: .immediate) }
        }
        do {
            adopt(try Activity.request(attributes: AloudAttributes(session: UUID().uuidString),
                                       content: content))
            return true
        } catch {
            if !quiet { log("request refused: \(error)") }
            return false
        }
    }

    func show(_ state: AloudAttributes.ContentState, allowActivate: Bool) {
        let content = ActivityContent(state: state, staleDate: nil,
                                      relevanceScore: state.paused || state.finished ? 50 : 100)
        if let a = activity, isLive {
            Task { await a.update(content) }
            return
        }
        pending = content
        guard !starting else { return }
        guard ActivityAuthorizationInfo().areActivitiesEnabled else {
            status = 3
            log("Live Activities are turned off for aloud")
            return
        }
        if waiting && !allowActivate { return }   // refused already; see `waiting`
        if request(content) {
            log("started in the background")
            return
        }
        waiting = true
        guard allowActivate else { status = 2; return }

        // macOS starts an activity only for a *visible* foreground app
        // ("visibility"); being active isn't enough, and aloud has no window.
        // So: a 4-point, 2%-opaque window for the moment of the request, then
        // the focus goes straight back to the app the user was in.
        starting = true
        let previous = NSWorkspace.shared.frontmostApplication
        let t0 = Date()
        let probe = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 4, height: 4),
                             styleMask: .borderless, backing: .buffered, defer: false)
        probe.isReleasedWhenClosed = false
        probe.alphaValue = 0.02
        probe.ignoresMouseEvents = true
        probe.level = .floating
        probe.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        NSApp.activate(ignoringOtherApps: true)
        probe.makeKeyAndOrderFront(nil)
        Task { @MainActor in
            defer { self.starting = false }
            var ok = false
            for _ in 0..<40 {   // ~150 ms in practice; give up after 800
                try? await Task.sleep(nanoseconds: 20_000_000)
                if self.activity != nil { ok = true; break }
                guard let c = self.pending else { break }   // ended meanwhile
                if self.request(c, quiet: true) { ok = true; break }
            }
            let ms = Int(Date().timeIntervalSince(t0) * 1000)
            probe.close()
            if let p = previous, p != NSRunningApplication.current, !p.isTerminated {
                p.activate()
            }
            if ok {
                log("started with aloud briefly in front (\(ms) ms, focus back to \(previous?.localizedName ?? "nothing"))")
            } else if let c = self.pending {
                self.status = 4
                self.request(c)   // logs the reason
                log("could not start even in front (\(ms) ms)")
            }
        }
    }

    private func adopt(_ a: Activity<AloudAttributes>) {
        activity = a
        waiting = false
        status = 1
        Task { [weak self] in
            for await st in a.activityStateUpdates {
                guard let self, self.activity?.id == a.id else { return }
                if st == .ended || st == .dismissed {
                    self.activity = nil
                    self.status = 0
                }
            }
        }
    }

    func end() {
        let all = Activity<AloudAttributes>.activities
        activity = nil
        waiting = false
        pending = nil
        status = 0
        for a in all { Task { await a.end(nil, dismissalPolicy: .immediate) } }
    }

    /// For quitting: end everything and wait (at most `timeout`), since ending
    /// is asynchronous and the process would otherwise exit first.
    nonisolated static func endAllBlocking(timeout: Double) {
        let sem = DispatchSemaphore(value: 0)
        Task.detached {
            for a in Activity<AloudAttributes>.activities {
                await a.end(nil, dismissalPolicy: .immediate)
            }
            sem.signal()
        }
        _ = sem.wait(timeout: .now() + timeout)
    }
}

// ── C entry points (ctypes) ─────────────────────────────────────────────────

/// 1 when this Mac can show aloud's Live Activity at all.
@_cdecl("aloud_island_supported")
public func aloud_island_supported() -> Int32 {
    guard #available(macOS 27.3, *) else { return 0 }
    return ActivityAuthorizationInfo().areActivitiesEnabled ? 1 : 0
}

/// Start or update the activity. `json` is an AloudAttributes.ContentState;
/// `allowActivate` lets a refused background start retry with aloud in front.
@_cdecl("aloud_island_show")
public func aloud_island_show(_ json: UnsafePointer<CChar>, _ allowActivate: Int32) {
    guard #available(macOS 27.3, *) else { return }
    let data = Data(String(cString: json).utf8)
    let dec = JSONDecoder()
    dec.dateDecodingStrategy = .secondsSince1970
    guard let state = try? dec.decode(AloudAttributes.ContentState.self, from: data) else {
        log("bad state json")
        return
    }
    DispatchQueue.main.async {
        MainActor.assumeIsolated { IslandBridge.shared.show(state, allowActivate: allowActivate != 0) }
    }
}

@_cdecl("aloud_island_end")
public func aloud_island_end() {
    guard #available(macOS 27.3, *) else { return }
    DispatchQueue.main.async { MainActor.assumeIsolated { IslandBridge.shared.end() } }
}

/// Blocks up to `timeout` seconds: call when quitting.
@_cdecl("aloud_island_end_blocking")
public func aloud_island_end_blocking(_ timeout: Double) {
    guard #available(macOS 27.3, *) else { return }
    IslandBridge.endAllBlocking(timeout: timeout)
}

/// 0 none, 1 live, 2 refused (aloud not in front), 3 disabled, 4 failed.
@_cdecl("aloud_island_status")
public func aloud_island_status() -> Int32 {
    guard #available(macOS 27.3, *) else { return 3 }
    if Thread.isMainThread { return MainActor.assumeIsolated { IslandBridge.shared.status } }
    return DispatchQueue.main.sync { MainActor.assumeIsolated { IslandBridge.shared.status } }
}
