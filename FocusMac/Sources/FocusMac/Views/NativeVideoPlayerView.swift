import SwiftUI
import AVKit

/// Plays one clip and lets its start and end be corrected.
public struct NativeVideoPlayerView: View {
    public let clip: ClipInterval
    public let videoURL: URL?
    public var audioTrack: Int
    let labels: (String) -> String
    let onTrim: (Double, Double) -> Void
    let onDismiss: () -> Void

    @State private var player: AVPlayer?
    @State private var problem: String?
    @State private var renderer = ClipPreviewRenderer()
    @State private var start: Double
    @State private var end: Double
    /// Second of the source video at which the player's file begins.
    @State private var offset: Double = 0

    /// Extra material around a converted clip, so it can be made longer as well.
    private static let margin = 5.0

    public init(clip: ClipInterval, videoURL: URL?, audioTrack: Int = 0, labels: @escaping (String) -> String = { $0 },
                onTrim: @escaping (Double, Double) -> Void = { _, _ in }, onDismiss: @escaping () -> Void) {
        self.clip = clip
        self.videoURL = videoURL
        self.audioTrack = audioTrack
        self.labels = labels
        self.onTrim = onTrim
        self.onDismiss = onDismiss
        _start = State(initialValue: clip.start)
        _end = State(initialValue: clip.end)
    }

    private var isChanged: Bool { start != clip.start || end != clip.end }

    public var body: some View {
        VStack(spacing: 12) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Clip Preview: \(String(format: "%.2fs - %.2fs (%.2fs)", start, end, end - start))")
                        .font(.system(size: 13, weight: .bold))
                    Text(videoURL?.lastPathComponent ?? "")
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                Spacer()
                if isChanged {
                    Button(labels("trim_reset")) {
                        (start, end) = (clip.start, clip.end)
                        replay()
                    }
                    .controlSize(.small)
                }
                Button(isChanged ? labels("trim_save") : "Done") {
                    if isChanged { onTrim(start, end) }
                    onDismiss()
                }
                .keyboardShortcut(.defaultAction)
                .buttonStyle(.borderedProminent)
                .tint(.purple)
                .controlSize(.small)
                Button("Cancel", action: onDismiss)
                    .keyboardShortcut(.cancelAction)
                    .controlSize(.small)
            }
            .padding(.horizontal, 16)
            .padding(.top, 14)

            Group {
                if let player {
                    PlayerSurface(player: player)
                        .cornerRadius(8)
                } else if let problem {
                    Label(problem, systemImage: "exclamationmark.triangle")
                        .font(.system(size: 12))
                        .foregroundColor(.secondary)
                } else {
                    ProgressView("Preparing preview...")
                }
            }
            .frame(maxWidth: .infinity, minHeight: 270, maxHeight: .infinity)
            .padding(.horizontal, 16)

            HStack(spacing: 8) {
                edge(labels("trim_start"), value: start) { start = min(max(0, $0), end - 0.1) }
                Spacer()
                Button {
                    replay()
                } label: {
                    Label(labels("trim_play"), systemImage: "play.fill")
                }
                Spacer()
                edge(labels("trim_end"), value: end) { end = max($0, start + 0.1) }
            }
            .controlSize(.small)
            .disabled(player == nil)
            .padding(.horizontal, 16)
        }
        .padding(.bottom, 16)
        .frame(width: 680, height: 490)
        .background(.ultraThinMaterial)
        .task {
            await prepare()
        }
        .onDisappear {
            player?.pause()
            player = nil
            renderer.discard()
        }
    }

    /// Small steps either way, or the moment the player stands at.
    private func edge(_ title: String, value: Double, set: @escaping (Double) -> Void) -> some View {
        HStack(spacing: 4) {
            Button("-0.1") { set(value - 0.1); replay() }
            Button(title) {
                if let time = player?.currentTime().seconds, time.isFinite { set(((time + offset) * 100).rounded() / 100) }
            }
            .help(labels("trim_help"))
            Button("+0.1") { set(value + 0.1); replay() }
        }
    }

    private func prepare() async {
        guard let videoURL, FileManager.default.fileExists(atPath: videoURL.path) else {
            problem = "The source video is not available. Is the drive connected?"
            return
        }
        if (try? await AVURLAsset(url: videoURL).load(.isPlayable)) == true {
            open(videoURL, startingAt: 0)
            return
        }
        let from = max(0, clip.start - Self.margin)
        if let rendered = await renderer.render(source: videoURL, start: from, duration: clip.end + Self.margin - from, audioTrack: audioTrack) {
            open(rendered, startingAt: from)
        } else if !Task.isCancelled {
            problem = "This clip cannot be previewed."
        }
    }

    private func open(_ url: URL, startingAt position: Double) {
        offset = position
        player = AVPlayer(url: url)
        replay()
    }

    /// Plays from the start to the end of the clip as it is set now.
    private func replay() {
        guard let player else { return }
        player.currentItem?.forwardPlaybackEndTime = CMTime(seconds: end - offset, preferredTimescale: 600)
        player.seek(to: CMTime(seconds: start - offset, preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: .zero)
        player.play()
    }
}

/// AppKit's player view. SwiftUI's VideoPlayer aborts the app in a SwiftPM build: nothing in the binary
/// refers to AVPlayerView, so AVKit is not loaded when VideoPlayer looks for its superclass.
private struct PlayerSurface: NSViewRepresentable {
    let player: AVPlayer

    func makeNSView(context: Context) -> AVPlayerView {
        let view = AVPlayerView()
        view.controlsStyle = .inline
        view.player = player
        return view
    }

    func updateNSView(_ view: AVPlayerView, context: Context) {
        view.player = player
    }
}
