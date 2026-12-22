import SwiftUI
import UniformTypeIdentifiers

/// Rules for picking clips. They are set before a scan or changed afterwards, when the list below follows at once.
public struct ClipSelectionView: View {
    @ObservedObject var appState: AppState

    private var rules: Binding<ClipSelectionRules> { $appState.settings.selection }

    public var body: some View {
        GlassCard(title: appState.localized("selection_title"), icon: "wand.and.stars", iconColor: appState.accentColor) {
            VStack(alignment: .leading, spacing: 10) {
                HStack(spacing: 14) {
                    Toggle(appState.localized("rate_clips"), isOn: $appState.settings.rateClips)
                        .toggleStyle(.checkbox)
                        .help(appState.localized("rate_clips_help"))

                    Group {
                        Picker(appState.localized("keep"), selection: rules.limit) {
                            Text(appState.localized("keep_all")).tag(ClipSelectionRules.Limit.all)
                            Text(appState.localized("keep_best_clips")).tag(ClipSelectionRules.Limit.clips)
                            Text(appState.localized("keep_best_minutes")).tag(ClipSelectionRules.Limit.minutes)
                        }
                        .fixedSize()
                        if rules.wrappedValue.limit == .clips {
                            TextField("", value: rules.bestClips, format: .number)
                                .textFieldStyle(.roundedBorder)
                                .frame(width: 56)
                        } else if rules.wrappedValue.limit == .minutes {
                            TextField("", value: rules.bestMinutes, format: .number.precision(.fractionLength(0...1)))
                                .textFieldStyle(.roundedBorder)
                                .frame(width: 56)
                        }

                        Picker(appState.localized("company"), selection: rules.company) {
                            Text(appState.localized("company_any")).tag(ClipSelectionRules.Company.any)
                            Text(appState.localized("company_solo")).tag(ClipSelectionRules.Company.solo)
                            Text(appState.localized("company_together")).tag(ClipSelectionRules.Company.together)
                        }
                        .fixedSize()
                        .help(appState.localized("company_help"))
                    }
                    .disabled(!appState.settings.rateClips)
                    Spacer(minLength: 0)
                }

                HStack(spacing: 14) {
                    Group {
                        Toggle(appState.localized("skip_repeats"), isOn: rules.skipRepeats)
                            .help(appState.localized("skip_repeats_help"))
                        Toggle(appState.localized("skip_text"), isOn: rules.skipText)
                            .help(appState.localized("skip_text_help"))
                        companionMenu
                    }
                    .toggleStyle(.checkbox)
                    .disabled(!appState.settings.rateClips)

                    Spacer(minLength: 0)

                    Text(appState.localized("size_limit"))
                    TextField("", value: $appState.settings.maxSizeGB, format: .number.precision(.fractionLength(0...1)))
                        .textFieldStyle(.roundedBorder)
                        .frame(width: 48)
                    Text("GB")
                        .foregroundColor(.secondary)
                }
                .help(appState.localized("size_limit_help"))
            }
            .font(.system(size: 11, weight: .medium))
            .controlSize(.small)
        }
        .onChange(of: appState.settings.selection) { _ in
            appState.applySelectionRules()
        }
    }

    private var companionMenu: some View {
        Menu {
            ForEach(appState.savedCharacters) { character in
                Button(character.name) { appState.companionImageURL = character.image }
            }
            if !appState.savedCharacters.isEmpty { Divider() }
            Button(appState.localized("choose_image")) { chooseCompanion() }
            if appState.companionImageURL != nil {
                Button(appState.localized("remove")) { appState.companionImageURL = nil }
            }
        } label: {
            Text("\(appState.localized("second_character")): \(appState.companionImageURL.map(appState.referenceName) ?? "-")")
        }
        .fixedSize()
        .help(appState.localized("second_character_help"))
    }

    private func chooseCompanion() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.image]
        if panel.runModal() == .OK, let url = panel.url.flatMap(ReferenceImageImporter.usableURL) {
            appState.companionImageURL = url
        }
    }
}

/// Offers to finish a render that was interrupted earlier.
public struct UnfinishedRenderBanner: View {
    @ObservedObject var appState: AppState
    let render: UnfinishedRender

    public var body: some View {
        HStack(spacing: 10) {
            Image(systemName: "arrow.clockwise.circle.fill")
                .foregroundColor(appState.accentColor)
            VStack(alignment: .leading, spacing: 1) {
                Text(appState.localized("unfinished_title"))
                    .font(.system(size: 12, weight: .bold))
                Text("\(render.output.lastPathComponent) · \(render.done)/\(render.total)")
                    .font(.system(size: 11))
                    .foregroundColor(.secondary)
                    .lineLimit(1)
                    .truncationMode(.middle)
            }
            Spacer()
            Button(appState.localized("discard")) { appState.discardUnfinishedRender() }
                .buttonStyle(.bordered)
            Button(appState.localized("continue_render")) { appState.resumeRender() }
                .buttonStyle(.borderedProminent)
                .tint(appState.accentColor)
        }
        .controlSize(.small)
        .padding(10)
        .background(RoundedRectangle(cornerRadius: 10, style: .continuous).fill(appState.accentColor.opacity(0.12)))
    }
}
