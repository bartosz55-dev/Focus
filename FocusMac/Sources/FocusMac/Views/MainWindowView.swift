import SwiftUI

public struct MainWindowView: View {
    @ObservedObject var appState: AppState

    public init(appState: AppState) {
        self.appState = appState
    }

    public var body: some View {
        HStack(spacing: 0) {
            SidebarView(appState: appState)

            Divider()

            ZStack(alignment: .top) {
                // Detail view based on tab with smooth crossfade
                Group {
                    switch appState.currentTab {
                    case .generator:
                        GeneratorView(appState: appState)
                    case .gallery:
                        CharacterGalleryView(appState: appState)
                    case .settings:
                        SettingsView(appState: appState)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .transition(.opacity.combined(with: .scale(scale: 0.995)))

                // Floating Toast Banner
                if let msg = appState.toastMessage {
                    ToastBanner(message: msg, icon: appState.toastIcon, accentColor: appState.accentColor)
                        .padding(.top, 16)
                        .transition(.asymmetric(
                            insertion: .move(edge: .top).combined(with: .opacity),
                            removal: .opacity
                        ))
                }
            }
        }
        .frame(minWidth: 920, idealWidth: 1060, minHeight: 680, idealHeight: 800)
        .preferredColorScheme(appState.preferredColorScheme)
        .sheet(item: $appState.previewClip) { clip in
            // Every clip knows its own episode; the first selected video is only the fallback for old scan files
            let source = clip.source.isEmpty ? appState.selectedVideoURLs.first : URL(fileURLWithPath: clip.source)
            NativeVideoPlayerView(clip: clip, videoURL: source, audioTrack: appState.settings.audioTrackIndex, labels: appState.localized) { start, end in
                appState.trimClip(clip.id, start: start, end: end)
            } onDismiss: {
                appState.previewClip = nil
            }
        }
        .sheet(isPresented: $appState.showAboutSheet) {
            AboutAppView(appState: appState) {
                appState.showAboutSheet = false
            }
        }
    }
}
