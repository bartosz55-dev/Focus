import SwiftUI
import UniformTypeIdentifiers
import AppKit

public struct MediaDropZone: View {
    @ObservedObject var appState: AppState
    @State private var isVideoTargeted = false
    @State private var isImageTargeted = false

    public var body: some View {
        HStack(spacing: 10) {
            // Tile 1: Input Video Footage
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    HStack(spacing: 5) {
                        Image(systemName: "film.stack")
                            .foregroundColor(appState.accentColor)
                            .font(.system(size: 11, weight: .bold))
                        Text(appState.localized("input_footage"))
                            .font(.system(size: 11, weight: .bold))
                            .foregroundColor(.primary)
                    }
                    Spacer()
                    if !appState.selectedVideoURLs.isEmpty {
                        Text(appState.selectedVideoURLs.count == 1 ? "1 Video" : "\(appState.selectedVideoURLs.count) Videos")
                            .font(.system(size: 9, weight: .bold))
                            .padding(.horizontal, 6)
                            .padding(.vertical, 2)
                            .background(Capsule().fill(appState.accentColor.opacity(0.15)))
                            .foregroundColor(appState.accentColor)

                        Button(action: { appState.selectedVideoURLs.removeAll() }) {
                            Image(systemName: "xmark.circle.fill")
                                .foregroundColor(.secondary)
                                .font(.system(size: 12))
                        }
                        .buttonStyle(.plain)
                    } else {
                        Button(action: { chooseVideoSource() }) {
                            Text("Browse...")
                                .font(.system(size: 10, weight: .semibold))
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.mini)
                    }
                }

                HStack(spacing: 8) {
                    Image(systemName: "video.fill")
                        .font(.system(size: 16))
                        .foregroundColor(appState.selectedVideoURLs.isEmpty ? .secondary.opacity(0.6) : appState.accentColor)
                        .frame(width: 24, height: 24)

                    VStack(alignment: .leading, spacing: 2) {
                        if let first = appState.selectedVideoURLs.first {
                            Text(first.lastPathComponent)
                                .font(.system(size: 11, weight: .semibold))
                                .lineLimit(1)
                                .truncationMode(.middle)
                            Text(first.deletingLastPathComponent().path)
                                .font(.system(size: 9))
                                .foregroundColor(.secondary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        } else {
                            Text(appState.localized("drop_video"))
                                .font(.system(size: 11))
                                .foregroundColor(.secondary)
                                .lineLimit(2)
                        }
                    }
                }
            }
            .padding(10)
            .frame(maxWidth: .infinity, minHeight: 76, alignment: .topLeading)
            .background(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(isVideoTargeted ? appState.accentColor.opacity(0.15) : Color.primary.opacity(0.03))
                    .overlay(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .stroke(isVideoTargeted ? appState.accentColor : Color.primary.opacity(0.08), lineWidth: 1)
                    )
            )
            .contentShape(Rectangle())
            .onTapGesture {
                chooseVideoSource()
            }
            .onDrop(of: [.fileURL], isTargeted: $isVideoTargeted) { providers in
                handleDrop(providers: providers, isVideo: true)
            }

            // Tile 2: Target Character Reference
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    HStack(spacing: 5) {
                        Image(systemName: "person.crop.circle")
                            .foregroundColor(appState.accentColor)
                            .font(.system(size: 11, weight: .bold))
                        Text(appState.localized("target_reference"))
                            .font(.system(size: 11, weight: .bold))
                            .foregroundColor(.primary)
                    }
                    Spacer()
                    if !appState.referenceImageURLs.isEmpty || appState.referenceImageURL != nil || appState.selectedCharacterProfile != nil {
                        HStack(spacing: 4) {
                            if appState.referenceImageURLs.count > 1 {
                                Text("\(appState.referenceImageURLs.count) Faces")
                                    .font(.system(size: 9, weight: .bold))
                                    .padding(.horizontal, 6)
                                    .padding(.vertical, 2)
                                    .background(Capsule().fill(appState.accentColor.opacity(0.15)))
                                    .foregroundColor(appState.accentColor)
                            }

                            if let image = appState.referenceImageURLs.first ?? appState.selectedCharacterProfile.map({ URL(fileURLWithPath: $0.cropPath) }),
                               !appState.savedCharacters.contains(where: { $0.image == image }) {
                                SaveCharacterButton(appState: appState, image: image)
                                    .controlSize(.mini)
                            }

                            Button(action: {
                                chooseReferenceImage(append: true)
                            }) {
                                Image(systemName: "plus")
                                    .font(.system(size: 10, weight: .bold))
                            }
                            .buttonStyle(.bordered)
                            .controlSize(.mini)
                            .help("Add another reference face image")

                            Button(action: {
                                appState.referenceImageURLs.removeAll()
                                appState.referenceImageURL = nil
                                appState.selectedCharacterProfile = nil
                            }) {
                                Image(systemName: "xmark.circle.fill")
                                    .foregroundColor(.secondary)
                                    .font(.system(size: 12))
                            }
                            .buttonStyle(.plain)
                        }
                    } else {
                        if !appState.savedCharacters.isEmpty {
                            Menu(appState.localized("saved_characters")) {
                                ForEach(appState.savedCharacters) { character in
                                    Button(character.name) { appState.useCharacter(character) }
                                }
                            }
                            .font(.system(size: 10, weight: .semibold))
                            .controlSize(.mini)
                            .fixedSize()
                        }
                        Button(action: { chooseReferenceImage(append: false) }) {
                            Text("Select...")
                                .font(.system(size: 10, weight: .semibold))
                        }
                        .buttonStyle(.bordered)
                        .controlSize(.mini)
                    }
                }

                HStack(spacing: 8) {
                    if !appState.referenceImageURLs.isEmpty,
                       let first = appState.referenceImageURLs.first,
                       let nsImg = NSImage(contentsOf: first) {
                        Image(nsImage: nsImg)
                            .resizable()
                            .aspectRatio(contentMode: .fill)
                            .frame(width: 24, height: 24)
                            .clipShape(RoundedRectangle(cornerRadius: 5))
                    } else if let imgURL = appState.referenceImageURL,
                       let nsImg = NSImage(contentsOf: imgURL) {
                        Image(nsImage: nsImg)
                            .resizable()
                            .aspectRatio(contentMode: .fill)
                            .frame(width: 24, height: 24)
                            .clipShape(RoundedRectangle(cornerRadius: 5))
                    } else if let char = appState.selectedCharacterProfile,
                              let nsImg = NSImage(contentsOfFile: char.cropPath) {
                        Image(nsImage: nsImg)
                            .resizable()
                            .aspectRatio(contentMode: .fill)
                            .frame(width: 24, height: 24)
                            .clipShape(RoundedRectangle(cornerRadius: 5))
                    } else {
                        Image(systemName: "person.crop.circle.badge.plus")
                            .font(.system(size: 16))
                            .foregroundColor(.secondary.opacity(0.6))
                            .frame(width: 24, height: 24)
                    }

                    VStack(alignment: .leading, spacing: 2) {
                        if appState.referenceImageURLs.count > 1 {
                            Text("\(appState.referenceImageURLs.count) Reference Faces")
                                .font(.system(size: 11, weight: .semibold))
                                .lineLimit(1)
                            Text(appState.referenceImageURLs.map(appState.referenceName).joined(separator: ", "))
                                .font(.system(size: 9))
                                .foregroundColor(.secondary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        } else if let imgURL = appState.referenceImageURL {
                            Text(appState.referenceName(imgURL))
                                .font(.system(size: 11, weight: .semibold))
                                .lineLimit(1)
                                .truncationMode(.middle)
                            Text(imgURL.deletingLastPathComponent().path)
                                .font(.system(size: 9))
                                .foregroundColor(.secondary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        } else if let char = appState.selectedCharacterProfile {
                            Text("Character #\(char.id) (\(char.count) detections)")
                                .font(.system(size: 11, weight: .semibold))
                                .lineLimit(1)
                            Text("From Gallery Scan")
                                .font(.system(size: 9))
                                .foregroundColor(.secondary)
                        } else {
                            Text(appState.localized("drop_image"))
                                .font(.system(size: 11))
                                .foregroundColor(.secondary)
                                .lineLimit(2)
                        }
                    }
                }
            }
            .padding(10)
            .frame(maxWidth: .infinity, minHeight: 76, alignment: .topLeading)
            .background(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(isImageTargeted ? appState.accentColor.opacity(0.15) : Color.primary.opacity(0.03))
                    .overlay(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .stroke(isImageTargeted ? appState.accentColor : Color.primary.opacity(0.08), lineWidth: 1)
                    )
            )
            .contentShape(Rectangle())
            .onTapGesture {
                chooseReferenceImage(append: false)
            }
            .onDrop(of: [.fileURL], isTargeted: $isImageTargeted) { providers in
                handleDrop(providers: providers, isVideo: false)
            }

            // Tile 3: Save Destination
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    HStack(spacing: 5) {
                        Image(systemName: "folder")
                            .foregroundColor(appState.accentColor)
                            .font(.system(size: 11, weight: .bold))
                        Text(appState.localized("save_location"))
                            .font(.system(size: 11, weight: .bold))
                            .foregroundColor(.primary)
                    }
                    Spacer()
                    if appState.selectedVideoURLs.count > 1 {
                        Text("Master")
                            .font(.system(size: 9, weight: .bold))
                            .padding(.horizontal, 5)
                            .padding(.vertical, 1)
                            .background(Capsule().fill(appState.accentColor.opacity(0.15)))
                            .foregroundColor(appState.accentColor)
                    }
                    Button(action: { chooseSaveLocation() }) {
                        Text(appState.outputURL != nil ? "Change..." : "Set...")
                            .font(.system(size: 10, weight: .semibold))
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
                }

                HStack(spacing: 8) {
                    Image(systemName: "folder.fill")
                        .font(.system(size: 16))
                        .foregroundColor(appState.outputURL == nil ? .secondary.opacity(0.6) : appState.accentColor)
                        .frame(width: 24, height: 24)

                    VStack(alignment: .leading, spacing: 2) {
                        if let out = appState.outputURL {
                            Text(out.lastPathComponent)
                                .font(.system(size: 11, weight: .semibold))
                                .lineLimit(1)
                                .truncationMode(.middle)
                            Text(out.deletingLastPathComponent().path)
                                .font(.system(size: 9))
                                .foregroundColor(.secondary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        } else {
                            Text(appState.localized("auto_desktop"))
                                .font(.system(size: 11))
                                .foregroundColor(.secondary)
                                .lineLimit(2)
                        }
                    }
                }
            }
            .padding(10)
            .frame(maxWidth: .infinity, minHeight: 76, alignment: .topLeading)
            .background(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(Color.primary.opacity(0.03))
                    .overlay(
                        RoundedRectangle(cornerRadius: 10, style: .continuous)
                            .stroke(Color.primary.opacity(0.08), lineWidth: 1)
                    )
            )
            .contentShape(Rectangle())
            .onTapGesture {
                chooseSaveLocation()
            }
        }
    }

    private func chooseVideoSource() {
        let panel = NSOpenPanel()
        panel.title = "Select Video Files or Season Folder"
        panel.canChooseFiles = true
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = true
        if panel.runModal() == .OK {
            appState.addVideoURLs(panel.urls)
        }
    }

    private func chooseReferenceImage(append: Bool = false) {
        let panel = NSOpenPanel()
        panel.title = "Select Character Reference Images"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = true
        panel.allowedContentTypes = [.image]
        if panel.runModal() == .OK {
            appState.addReferenceImages(panel.urls, replacing: !append)
        }
    }

    private func chooseSaveLocation() {
        let panel = NSSavePanel()
        panel.title = "Select Export Scenepack Location"
        var types: [UTType] = [.mpeg4Movie, .quickTimeMovie]
        if let mkvType = UTType(filenameExtension: "mkv") {
            types.append(mkvType)
        }
        panel.allowedContentTypes = types
        panel.canCreateDirectories = true

        let suggestion = appState.outputURL ?? appState.suggestedOutputURL()
        panel.directoryURL = suggestion.deletingLastPathComponent()
        panel.nameFieldStringValue = suggestion.lastPathComponent
        if panel.runModal() == .OK, let targetURL = panel.url {
            appState.chooseOutput(targetURL)
            appState.showToast("Save location set: \(targetURL.lastPathComponent)", icon: "folder.badge.gearshape")
        }
    }

    private func handleDrop(providers: [NSItemProvider], isVideo: Bool) -> Bool {
        Task { @MainActor in
            // Collect the whole drop first: handled one by one, every file replaced the one before it
            var urls: [URL] = []
            for provider in providers {
                if let url = await droppedURL(from: provider) { urls.append(url) }
            }
            guard !urls.isEmpty else { return }
            if isVideo {
                appState.addVideoURLs(urls)
            } else {
                appState.addReferenceImages(urls, replacing: false)
            }
        }
        return true
    }

    private func droppedURL(from provider: NSItemProvider) async -> URL? {
        await withCheckedContinuation { continuation in
            provider.loadItem(forTypeIdentifier: UTType.fileURL.identifier, options: nil) { item, _ in
                if let data = item as? Data {
                    continuation.resume(returning: URL(dataRepresentation: data, relativeTo: nil))
                } else {
                    continuation.resume(returning: item as? URL)
                }
            }
        }
    }
}
