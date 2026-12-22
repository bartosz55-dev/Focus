import SwiftUI

public struct ReviewTableView: View {
    @ObservedObject var appState: AppState

    public var totalSelectedDuration: Double {
        appState.detectedClips
            .filter { $0.isSelected }
            .reduce(0.0) { $0 + $1.duration }
    }

    public var body: some View {
        GlassCard(title: "Review Detected Clips (\(appState.detectedClips.count) found)", icon: "checklist", iconColor: appState.accentColor) {
            VStack(spacing: 10) {
                // Header action bar with Liquid Glass Capsule
                HStack {
                    LiquidGlassCapsule {
                        HStack(spacing: 4) {
                            LiquidGlassButton(icon: "checkmark.circle", title: "Select All", tooltip: "Select all detected clips", isActive: false, accentColor: appState.accentColor) {
                                appState.selectAllClips(true)
                            }
                            LiquidGlassButton(icon: "xmark.circle", title: "Deselect All", tooltip: "Deselect all clips", isActive: false, accentColor: appState.accentColor) {
                                appState.selectAllClips(false)
                            }
                        }
                    }

                    Spacer()

                    Text("Selected: \(appState.detectedClips.filter { $0.isSelected }.count) clips (\(String(format: "%.1fs", totalSelectedDuration)))")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundColor(.secondary)

                    Button(action: {
                        appState.startRender()
                    }) {
                        HStack(spacing: 6) {
                            Image(systemName: "film.fill")
                            Text("Render Selected Clips")
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 6)
                        .foregroundColor(.white)
                        .background(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .fill(appState.accentColor)
                        )
                    }
                    .buttonStyle(AppleSpringButtonStyle())
                    .disabled(appState.isProcessing || appState.detectedClips.filter { $0.isSelected }.isEmpty)
                }

                // Table of detected clips
                ScrollView {
                    LazyVStack(spacing: 6) {
                        ForEach($appState.detectedClips) { $clip in
                            ClipRowView(clip: $clip, appState: appState, accentColor: appState.accentColor) {
                                appState.previewClip = clip
                            }
                        }
                    }
                    .padding(.vertical, 4)
                }
                .frame(maxHeight: 280)
            }
        }
    }
}

struct ClipRowView: View {
    @Binding var clip: ClipInterval
    @ObservedObject var appState: AppState
    let accentColor: Color

    private var tags: [String] {
        var tags: [String] = []
        if clip.company == "solo" { tags.append(appState.localized("tag_solo")) }
        if clip.together { tags.append(appState.localized("tag_together")) }
        if clip.repeatOf != nil { tags.append(appState.localized("tag_repeat")) }
        if clip.hasText { tags.append(appState.localized("tag_text")) }
        if clip.hasLogo { tags.append(appState.localized("tag_logo")) }
        return tags
    }
    let onPreview: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            Toggle("", isOn: $clip.isSelected)
                .labelsHidden()
                .toggleStyle(.checkbox)

            // Thumbnail
            Group {
                if !clip.thumbPath.isEmpty,
                   let nsImg = NSImage(contentsOfFile: clip.thumbPath) {
                    Image(nsImage: nsImg)
                        .resizable()
                        .aspectRatio(contentMode: .fill)
                        .frame(width: 80, height: 48)
                        .clipShape(RoundedRectangle(cornerRadius: 6))
                } else {
                    RoundedRectangle(cornerRadius: 6)
                        .fill(Color.white.opacity(0.08))
                        .frame(width: 80, height: 48)
                        .overlay(Image(systemName: "film").foregroundColor(.secondary))
                }
            }

            VStack(alignment: .leading, spacing: 2) {
                Text(clip.source.isEmpty ? "Scene Clip #\(clip.id + 1)" : URL(fileURLWithPath: clip.source).lastPathComponent)
                    .font(.system(size: 11, weight: .semibold))
                    .lineLimit(1)

                HStack(spacing: 10) {
                    Text("Start: \(String(format: "%.2fs", clip.start))")
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                    Text("End: \(String(format: "%.2fs", clip.end))")
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                    ForEach(tags, id: \.self) { tag in
                        Text(tag)
                            .font(.system(size: 9, weight: .semibold))
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1)
                            .background(Capsule().fill(Color.primary.opacity(0.08)))
                    }
                }
            }

            Spacer()

            if let score = clip.score {
                Text("\(score)")
                    .font(.system(size: 11, weight: .bold, design: .monospaced))
                    .foregroundColor(score >= 75 ? .green : (score >= 50 ? .orange : .secondary))
                    .frame(width: 30, alignment: .trailing)
                    .help(appState.localized("score_help"))
            }

            Text("\(String(format: "%.2fs", clip.duration))")
                .font(.system(size: 11, weight: .bold))
                .foregroundColor(accentColor)
                .frame(width: 55, alignment: .trailing)

            Button("▶️ Preview / Trim") {
                onPreview()
            }
            .buttonStyle(.bordered)
            .controlSize(.small)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .background(
            RoundedRectangle(cornerRadius: 8)
                .fill(clip.isSelected ? accentColor.opacity(0.08) : Color.white.opacity(0.02))
        )
    }
}
