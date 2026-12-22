import SwiftUI
import AVKit

public struct NativeVideoPlayerView: View {
    public let clip: ClipInterval
    public let videoURL: URL?
    public var audioTrack: Int = 0
    public let onDismiss: () -> Void

    @State private var player: AVPlayer?
    @State private var problem: String?
    @State private var renderer = ClipPreviewRenderer()

    public var body: some View {
        VStack(spacing: 12) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Clip Preview: \(String(format: "%.2fs - %.2fs (%.2fs)", clip.start, clip.end, clip.duration))")
                        .font(.system(size: 13, weight: .bold))
                    Text(videoURL?.lastPathComponent ?? "")
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }
                Spacer()
                Button("Done", action: onDismiss)
                    .keyboardShortcut(.cancelAction)
                    .buttonStyle(.borderedProminent)
                    .tint(.purple)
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
        }
        .padding(.bottom, 16)
        .frame(width: 640, height: 440)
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

    private func prepare() async {
        guard let videoURL, FileManager.default.fileExists(atPath: videoURL.path) else {
            problem = "The source video is not available. Is the drive connected?"
            return
        }
        if (try? await AVURLAsset(url: videoURL).load(.isPlayable)) == true {
            play(videoURL, from: clip.start, to: clip.end)
        } else if let rendered = await renderer.render(source: videoURL, start: clip.start, duration: clip.end - clip.start, audioTrack: audioTrack) {
            play(rendered, from: 0, to: nil)
        } else if !Task.isCancelled {
            problem = "This clip cannot be previewed."
        }
    }

    private func play(_ url: URL, from start: Double, to end: Double?) {
        let item = AVPlayerItem(url: url)
        if let end {
            item.forwardPlaybackEndTime = CMTime(seconds: end, preferredTimescale: 600)
        }
        let newPlayer = AVPlayer(playerItem: item)
        newPlayer.seek(to: CMTime(seconds: start, preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: .zero)
        newPlayer.play()
        player = newPlayer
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
