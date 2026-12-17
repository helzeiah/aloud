// What aloud's Live Activity carries. Compiled into BOTH the bridge dylib that
// the Python app loads (macos/LiveActivity/Bridge) and the widget extension
// (macos/LiveActivity/Widget), each with `-module-name aloud`: ActivityKit
// matches the two sides by the attributes' fully qualified type name.
// See the "Dynamic Island" section of CLAUDE.md.
import ActivityKit
import Foundation

@available(macOS 27.3, *)
struct AloudAttributes: ActivityAttributes {
    /// Everything that changes. One activity can outlive a read (it lingers
    /// 10 s and the next read reuses it, since starting one may need aloud in
    /// front), so even the source app lives here rather than in the attributes.
    struct ContentState: Codable, Hashable {
        var source: String       // app the text came from: "Reading from Safari"
        var voice: String        // "Ava · 1.1×"
        var sentence: String     // the sentence being read, cut to ~180 chars
        var index: Int           // 1-based
        var total: Int
        var progress: Double     // 0...1 of the text, when sent
        var elapsed: Double      // seconds of speech so far, when sent
        var remaining: Double    // estimated seconds left, when sent
        var paused: Bool
        var finished: Bool
        var sentAt: Date         // when elapsed/remaining were measured
    }
    var session: String
}

/// The island's buttons: links back into aloud (App Intents need an Apple
/// developer team; this build is signed locally). main.py's URL handler.
enum AloudURL {
    static func url(_ path: String) -> URL { URL(string: "aloud://\(path)")! }
    static var island: URL { url("island") }
    static var toggle: URL { url("toggle") }
    static var previous: URL { url("prev") }
    static var next: URL { url("next") }
    static var stop: URL { url("stop") }
}
