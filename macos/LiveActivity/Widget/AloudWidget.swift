// The widget extension that draws aloud's Live Activity in the Dynamic Island
// (and in the menu bar's Live Activities on Macs without one). macOS 27.3+.
//
// Closed: aloud's five coral bars beside the camera, and a ring of how much
// of the text has been read. Open: where it's reading from, the sentence, a
// progress bar with elapsed and remaining time, and previous / pause / next /
// stop. Buttons are Links to aloud:// URLs (see AloudActivity.swift).
import ActivityKit
import SwiftUI
import WidgetKit

private let coral = Color(red: 1.0, green: 0.353, blue: 0.212)   // #FF5A36

@available(macOS 27.3, *)
@main
struct AloudWidgets: WidgetBundle {
    var body: some Widget { AloudLiveActivity() }
}

@available(macOS 27.3, *)
struct AloudLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: AloudAttributes.self) { ctx in
            Banner(state: ctx.state)
        } dynamicIsland: { ctx in
            let s = ctx.state
            return DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    Bars(paused: s.paused || s.finished, height: 18).padding(.leading, 12).frame(maxHeight: .infinity)
                }
                DynamicIslandExpandedRegion(.trailing) {
                    Ring(progress: s.finished ? 1 : s.progress, size: 18, width: 2.5)
                        .padding(.trailing, 12).frame(maxHeight: .infinity)
                }
                DynamicIslandExpandedRegion(.bottom) {
                    Expanded(state: s).padding(.horizontal, 10).padding(.top, 4).padding(.bottom, 8)
                }
            } compactLeading: {
                Bars(paused: s.paused || s.finished, height: 12)
            } compactTrailing: {
                Ring(progress: s.finished ? 1 : s.progress, size: 13, width: 2.2)
            } minimal: {
                Bars(paused: s.paused || s.finished, height: 12)
            }
            .keylineTint(coral)
            .widgetURL(AloudURL.island)
        }
    }
}

/// aloud's mark: five rounded bars, tallest in the middle. Flat and dim while
/// paused or done.
@available(macOS 27.3, *)
struct Bars: View {
    let paused: Bool
    let height: CGFloat
    private let shape: [CGFloat] = [0.36, 0.72, 1.0, 0.72, 0.36]
    var body: some View {
        let w = max(2, height * 0.19)
        HStack(alignment: .center, spacing: w * 0.72) {
            ForEach(0..<shape.count, id: \.self) { i in
                Capsule()
                    .fill(coral.opacity(paused ? 0.55 : 1))
                    .frame(width: w, height: paused ? w : max(w, height * shape[i]))
            }
        }
        .frame(height: height)
    }
}

@available(macOS 27.3, *)
struct Ring: View {
    let progress: Double
    let size: CGFloat
    let width: CGFloat
    var body: some View {
        ZStack {
            Circle().stroke(Color.white.opacity(0.22), lineWidth: width)
            Circle().trim(from: 0, to: max(0.02, min(1, progress)))
                .stroke(coral, style: StrokeStyle(lineWidth: width, lineCap: .round))
                .rotationEffect(.degrees(-90))
        }
        .frame(width: size, height: size)
    }
}

private func clock(_ t: Double) -> String {
    let s = max(0, Int(t.rounded()))
    return String(format: "%d:%02d", s / 60, s % 60)
}

@available(macOS 27.3, *)
struct Expanded: View {
    let state: AloudAttributes.ContentState
    var body: some View {
        let s = state
        // While reading, the system clock runs the times and the bar between
        // updates (one per sentence), so they move smoothly on their own.
        let start = s.sentAt.addingTimeInterval(-s.elapsed)
        let end = s.sentAt.addingTimeInterval(max(1, s.remaining))
        let live = !s.paused && !s.finished
        VStack(alignment: .leading, spacing: 9) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                VStack(alignment: .leading, spacing: 1) {
                    Text(s.finished ? "Finished reading" : "Reading from \(s.source)")
                        .font(.system(size: 13.5, weight: .semibold)).foregroundStyle(.white).lineLimit(1)
                    Text(s.paused ? "Paused · sentence \(s.index) of \(s.total)" : "Sentence \(s.index) of \(s.total)")
                        .font(.system(size: 11.5)).foregroundStyle(.white.opacity(0.55)).lineLimit(1)
                }
                Spacer(minLength: 6)
                Text(s.voice)
                    .font(.system(size: 11.5, weight: .medium)).foregroundStyle(.white.opacity(0.85))
                    .padding(.horizontal, 8).padding(.vertical, 3)
                    .background(Capsule().fill(Color.white.opacity(0.14)))
                    .lineLimit(1)
            }
            Text(s.sentence)
                .font(.system(size: 14)).foregroundStyle(.white.opacity(0.92))
                .lineLimit(3).fixedSize(horizontal: false, vertical: true)
            VStack(spacing: 3) {
                if live {
                    ProgressView(timerInterval: start...end, countsDown: false) { EmptyView() } currentValueLabel: { EmptyView() }
                        .progressViewStyle(.linear).tint(coral)
                } else {
                    ProgressView(value: s.finished ? 1 : min(1, max(0, s.progress)))
                        .progressViewStyle(.linear).tint(coral)
                }
                HStack {
                    if live {
                        Text(timerInterval: start...end, countsDown: false)
                    } else {
                        Text(clock(s.elapsed))
                    }
                    Spacer()
                    if live {
                        HStack(spacing: 0) { Text("−"); Text(timerInterval: start...end, countsDown: true) }
                    } else {
                        Text(s.finished ? "0:00" : "−" + clock(s.remaining))
                    }
                }
                .font(.system(size: 11, weight: .medium)).monospacedDigit().foregroundStyle(.white.opacity(0.55))
            }
            HStack(spacing: 10) {
                Spacer(minLength: 0)
                Link(destination: AloudURL.previous) { Control(symbol: "backward.fill") }
                Link(destination: AloudURL.toggle) {
                    Control(symbol: s.paused || s.finished ? "play.fill" : "pause.fill", primary: true)
                }
                Link(destination: AloudURL.next) { Control(symbol: "forward.fill") }
                Link(destination: AloudURL.stop) { Control(symbol: "stop.fill") }
                Spacer(minLength: 0)
            }
        }
    }
}

@available(macOS 27.3, *)
struct Control: View {
    let symbol: String
    var primary = false
    var body: some View {
        Image(systemName: symbol)
            .font(.system(size: 13, weight: .semibold))
            .foregroundStyle(primary ? Color.black : Color.white)
            .frame(width: primary ? 56 : 42, height: 30)
            .background(Capsule().fill(primary ? Color.white : Color.white.opacity(0.14)))
    }
}

/// Macs without a Dynamic Island show Live Activities from the menu bar.
@available(macOS 27.3, *)
struct Banner: View {
    let state: AloudAttributes.ContentState
    var body: some View {
        HStack(spacing: 12) {
            Bars(paused: state.paused || state.finished, height: 22)
            Expanded(state: state)
        }
        .padding(14)
        .activityBackgroundTint(.black)
        .activitySystemActionForegroundColor(.white)
    }
}
