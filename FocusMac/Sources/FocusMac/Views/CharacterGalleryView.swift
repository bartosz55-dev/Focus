import SwiftUI

public struct CharacterGalleryView: View {
    @ObservedObject var appState: AppState

    private let columns = [
        GridItem(.adaptive(minimum: 150, maximum: 190), spacing: 14)
    ]

    public var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Character Detection Gallery (Beta)")
                        .font(.system(size: 16, weight: .bold))
                    Text("Automatically detect and cluster unique characters from your input video.")
                        .font(.system(size: 11))
                        .foregroundColor(.secondary)
                }

                Spacer()

                LiquidGlassCapsule {
                    HStack(spacing: 4) {
                        LiquidGlassButton(
                            icon: "person.2.crop.square.stack",
                            title: "Pre-Scan Characters",
                            tooltip: "Discover and cluster all character faces",
                            isActive: false,
                            accentColor: appState.accentColor
                        ) {
                            appState.startGalleryScan()
                        }
                        .disabled(appState.isProcessing)

                        if appState.isProcessing {
                            LiquidGlassButton(
                                icon: "stop.circle",
                                title: appState.localized("cancel_button"),
                                tooltip: appState.localized("cancel_button"),
                                isActive: false,
                                accentColor: appState.accentColor
                            ) {
                                appState.cancel()
                            }
                        }

                        if !appState.galleryProfiles.isEmpty {
                            LiquidGlassButton(
                                icon: "trash",
                                title: nil,
                                tooltip: "Clear gallery",
                                isActive: false,
                                accentColor: appState.accentColor
                            ) {
                                withAnimation(.spring(response: 0.28, dampingFraction: 0.8)) {
                                    appState.galleryProfiles.removeAll()
                                }
                            }
                        }
                    }
                }
            }
            .padding(.horizontal, 4)

            if appState.isProcessing {
                VStack(alignment: .leading, spacing: 5) {
                    ProgressView(value: min(1, max(0, appState.progressValue)))
                        .tint(appState.accentColor)
                    Text(appState.processingStatus)
                        .font(.system(size: 11))
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                }
                .padding(.horizontal, 4)
            }

            if !appState.savedCharacters.isEmpty {
                VStack(alignment: .leading, spacing: 8) {
                    Text(appState.localized("saved_characters"))
                        .font(.system(size: 13, weight: .bold))
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 10) {
                            ForEach(appState.savedCharacters) { character in
                                SavedCharacterCard(appState: appState, character: character)
                            }
                        }
                    }
                }
                .padding(.horizontal, 4)
            }

            if appState.galleryProfiles.isEmpty {
                VStack(spacing: 12) {
                    Spacer()
                    Image(systemName: "person.crop.artframe")
                        .font(.system(size: 40))
                        .foregroundColor(.secondary.opacity(0.5))
                    Text("No characters scanned yet.")
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundColor(.secondary)
                    Text("Select a video in the Generator and click 'Pre-Scan Characters' to discover all faces.")
                        .font(.system(size: 11))
                        .foregroundColor(.secondary.opacity(0.8))
                    Spacer()
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVGrid(columns: columns, spacing: 14) {
                        ForEach(appState.galleryProfiles) { profile in
                            CharacterCard(appState: appState, profile: profile, accentColor: appState.accentColor) {
                                appState.selectedCharacterProfile = profile
                                appState.referenceImageURL = nil
                                appState.currentTab = .generator
                                appState.showToast("Selected Character #\(profile.id) as Reference!", icon: "person.crop.circle.badge.checkmark")
                            }
                        }
                    }
                    .padding(4)
                }
            }
        }
        .padding(16)
    }
}

/// Asks for a name and stores the picture as a character for later episodes.
struct SaveCharacterButton: View {
    @ObservedObject var appState: AppState
    let image: URL
    @State private var isNaming = false
    @State private var name = ""

    var body: some View {
        Button(appState.localized("save_character")) {
            name = ""
            isNaming = true
        }
        .buttonStyle(.bordered)
        .help(appState.localized("save_character_help"))
        .alert(appState.localized("save_character"), isPresented: $isNaming) {
            TextField(appState.localized("character_name"), text: $name)
            Button("OK") { appState.saveCharacter(name: name, image: image) }
            Button("Cancel", role: .cancel) {}
        }
    }
}

struct SavedCharacterCard: View {
    @ObservedObject var appState: AppState
    let character: SavedCharacter

    var body: some View {
        VStack(spacing: 6) {
            Button {
                appState.useCharacter(character)
            } label: {
                Group {
                    if let picture = NSImage(contentsOf: character.image) {
                        Image(nsImage: picture).resizable().aspectRatio(contentMode: .fill)
                    } else {
                        Image(systemName: "person.fill").foregroundColor(.secondary)
                    }
                }
                .frame(width: 72, height: 72)
                .clipShape(RoundedRectangle(cornerRadius: 8))
            }
            .buttonStyle(.plain)
            Text(character.name)
                .font(.system(size: 11, weight: .semibold))
                .lineLimit(1)
                .frame(maxWidth: 84)
        }
        .contextMenu {
            Button(appState.localized("remove"), role: .destructive) { appState.deleteCharacter(character) }
        }
    }
}

struct CharacterCard: View {
    @ObservedObject var appState: AppState
    let profile: CharacterProfile
    let accentColor: Color
    let onSelect: () -> Void

    var body: some View {
        GlassCard {
            VStack(spacing: 8) {
                if let nsImg = NSImage(contentsOfFile: profile.cropPath) {
                    Image(nsImage: nsImg)
                        .resizable()
                        .aspectRatio(contentMode: .fill)
                        .frame(width: 90, height: 90)
                        .clipShape(RoundedRectangle(cornerRadius: 8))
                } else {
                    RoundedRectangle(cornerRadius: 8)
                        .fill(Color.white.opacity(0.08))
                        .frame(width: 90, height: 90)
                        .overlay(Image(systemName: "person.fill").foregroundColor(.secondary))
                }

                Text("Character #\(profile.id)")
                    .font(.system(size: 11, weight: .bold))

                Text("\(profile.count) detection(s)")
                    .font(.system(size: 10))
                    .foregroundColor(.secondary)

                Button("Select as Reference") {
                    onSelect()
                }
                .buttonStyle(.borderedProminent)
                .tint(accentColor)
                .controlSize(.small)

                SaveCharacterButton(appState: appState, image: URL(fileURLWithPath: profile.cropPath))
                    .controlSize(.small)
            }
            .frame(maxWidth: .infinity)
        }
    }
}
