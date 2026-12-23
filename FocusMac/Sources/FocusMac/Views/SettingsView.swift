import SwiftUI
import AppKit

public struct SettingsView: View {
    @ObservedObject var appState: AppState

    @State private var manualSearch: String = ""
    @State private var logFilter: String = "ALL"
    @State private var changelogSearch: String = ""
    @State private var selectedVersionMilestone: String = "ALL"

    private let standardSwatches = [
        ("Violet", "#8B5CF6"),
        ("Blue", "#2563EB"),
        ("Emerald", "#10B981"),
        ("Indigo", "#6366F1"),
        ("Rose", "#EC4899"),
        ("Orange", "#F97316"),
        ("Crimson", "#EF4444"),
        ("Amber", "#F59E0B")
    ]

    public init(appState: AppState) {
        self.appState = appState
    }

    public var body: some View {
        VStack(spacing: 0) {
            // Top Liquid Glass Sub-Navigation Bar
            HStack {
                Text(appState.currentLanguage == "Polski" ? "Ustawienia i Preferencje" : "Settings & Preferences")
                    .font(.system(size: 20, weight: .bold))

                Spacer()

                LiquidGlassCapsule {
                    HStack(spacing: 4) {
                        ForEach(SettingsSubTab.allCases) { tab in
                            LiquidGlassButton(
                                icon: tab.icon,
                                title: tabTitle(tab),
                                tooltip: tab.rawValue,
                                isActive: appState.settingsSubTab == tab,
                                accentColor: appState.accentColor
                            ) {
                                withAnimation(.spring(response: 0.3, dampingFraction: 0.8)) {
                                    appState.settingsSubTab = tab
                                }
                            }
                        }
                    }
                }
                .fixedSize(horizontal: true, vertical: false)
            }
            .padding(.horizontal, 24)
            .padding(.top, 18)
            .padding(.bottom, 14)

            Divider()

            // Active Tab Content
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    switch appState.settingsSubTab {
                    case .general:
                        generalAndThemeSection
                    case .manual:
                        userManualSection
                    case .changelog:
                        changelogSection
                    case .diagnostics:
                        diagnosticsSection
                    case .about:
                        HStack {
                            Spacer()
                            AboutAppView(appState: appState)
                            Spacer()
                        }
                        .padding(.top, 10)
                    }
                }
                .padding(24)
            }
        }
    }

    private func tabTitle(_ tab: SettingsSubTab) -> String {
        switch tab {
        case .general: return appState.currentLanguage == "Polski" ? "Wygląd i System" : "General"
        case .manual: return appState.currentLanguage == "Polski" ? "Instrukcja" : "Manual"
        case .changelog: return "Changelog"
        case .diagnostics: return "Diagnostics"
        case .about: return appState.currentLanguage == "Polski" ? "O Programie" : "About"
        }
    }

    // MARK: - 1. General & Theme Section
    private var generalAndThemeSection: some View {
        VStack(alignment: .leading, spacing: 20) {
            // Appearance Mode Selector (Light, Dark, Auto)
            GlassCard(title: appState.currentLanguage == "Polski" ? "Tryb Wyglądu (Motyw)" : "Appearance Mode", icon: "circle.lefthalf.filled") {
                VStack(alignment: .leading, spacing: 12) {
                    Text(appState.currentLanguage == "Polski" ? "Wybierz preferowany schemat kolorystyczny okna:" : "Select your preferred application color scheme:")
                        .font(.system(size: 11))
                        .foregroundColor(.secondary)

                    HStack(spacing: 12) {
                        ThemeOptionCard(
                            title: appState.currentLanguage == "Polski" ? "Ciemny" : "Dark",
                            icon: "moon.fill",
                            isSelected: appState.appearanceMode == "Dark",
                            accentColor: appState.accentColor
                        ) {
                            appState.appearanceMode = "Dark"
                        }

                        ThemeOptionCard(
                            title: appState.currentLanguage == "Polski" ? "Jasny" : "Light",
                            icon: "sun.max.fill",
                            isSelected: appState.appearanceMode == "Light",
                            accentColor: appState.accentColor
                        ) {
                            appState.appearanceMode = "Light"
                        }

                        ThemeOptionCard(
                            title: appState.currentLanguage == "Polski" ? "Systemowy (Auto)" : "System (Auto)",
                            icon: "gearshape.circle",
                            isSelected: appState.appearanceMode == "System",
                            accentColor: appState.accentColor
                        ) {
                            appState.appearanceMode = "System"
                        }
                    }
                }
                .padding(.vertical, 4)
            }

            // Accent Color
            GlassCard(title: appState.localized("select_accent"), icon: "paintpalette.fill") {
                VStack(alignment: .leading, spacing: 10) {
                    HStack(spacing: 10) {
                        ForEach(standardSwatches, id: \.1) { name, hex in
                            Circle()
                                .fill(Color(hex: hex))
                                .frame(width: 26, height: 26)
                                .overlay(
                                    Circle()
                                        .stroke(Color.white, lineWidth: appState.accentColorHex.uppercased() == hex.uppercased() ? 2.5 : 0)
                                )
                                .shadow(color: Color(hex: hex).opacity(0.4), radius: 4, x: 0, y: 2)
                                .onTapGesture {
                                    withAnimation(.spring(response: 0.25, dampingFraction: 0.75)) {
                                        appState.accentColorHex = hex
                                    }
                                }
                                .help(name)
                        }

                        Divider()
                            .frame(height: 24)

                        // Custom color picker
                        ColorPicker("", selection: Binding(
                            get: { appState.accentColor },
                            set: { col in
                                if let hex = col.toHex() {
                                    appState.accentColorHex = hex
                                }
                            }
                        ))
                        .labelsHidden()
                        .help("Pick custom HEX color")

                        Text(appState.accentColorHex.uppercased())
                            .font(.system(size: 11, weight: .bold, design: .monospaced))
                            .foregroundColor(.secondary)
                    }
                }
                .padding(.vertical, 4)
            }

            // Interface Language
            GlassCard(title: appState.localized("lang_section"), icon: "globe") {
                HStack {
                    Text(appState.localized("interface_lang"))
                        .font(.system(size: 12))
                    Spacer()
                    Picker("", selection: $appState.currentLanguage) {
                        Text("English").tag("English")
                        Text("Polski").tag("Polski")
                        Text("Deutsch").tag("Deutsch")
                        Text("Español").tag("Español")
                        Text("Français").tag("Français")
                        Text("日本語").tag("日本語")
                    }
                    .frame(width: 140)
                }
                .padding(.vertical, 4)
            }

            // Power & Sleep
            GlassCard(title: appState.localized("power_sleep"), icon: "bolt.badge.clock") {
                VStack(alignment: .leading, spacing: 6) {
                    Toggle(appState.localized("sleep_toggle"), isOn: $appState.settings.preventSleep)
                        .toggleStyle(.switch)
                        .tint(appState.accentColor)

                    Text(appState.localized("sleep_desc"))
                        .font(.system(size: 10))
                        .foregroundColor(.secondary)
                }
                .padding(.vertical, 4)
            }
        }
    }

    // MARK: - 2. User Manual Section
    private var userManualSection: some View {
        VStack(alignment: .leading, spacing: 14) {
            // Search Bar
            HStack {
                Image(systemName: "magnifyingglass")
                    .foregroundColor(.secondary)
                TextField(appState.currentLanguage == "Polski" ? "Szukaj w podręczniku..." : "Search user manual...", text: $manualSearch)
                    .textFieldStyle(.plain)
                if !manualSearch.isEmpty {
                    Button(action: { manualSearch = "" }) {
                        Image(systemName: "xmark.circle.fill")
                            .foregroundColor(.secondary)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(10)
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color.primary.opacity(0.04))
                    .overlay(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .stroke(Color.primary.opacity(0.08), lineWidth: 1)
                    )
            )

            // 10 Chapters
            ForEach(filteredManualChapters, id: \.id) { ch in
                DisclosureGroup(
                    content: {
                        Text(ch.content)
                            .font(.system(size: 12))
                            .foregroundColor(.secondary)
                            .lineSpacing(4)
                            .padding(.top, 8)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    },
                    label: {
                        HStack(spacing: 10) {
                            Image(systemName: ch.icon)
                                .foregroundColor(appState.accentColor)
                                .frame(width: 22)
                            Text(ch.title)
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundColor(.primary)
                        }
                    }
                )
                .padding(14)
                .background(
                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                        .fill(Color.primary.opacity(0.03))
                        .overlay(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .stroke(Color.primary.opacity(0.08), lineWidth: 1)
                        )
                )
            }
        }
    }

    private var filteredManualChapters: [ManualChapter] {
        let all = manualChapters(lang: appState.currentLanguage)
        if manualSearch.isEmpty { return all }
        let q = manualSearch.lowercased()
        return all.filter { $0.title.lowercased().contains(q) || $0.content.lowercased().contains(q) }
    }

    // MARK: - 3. Changelog Section
    private var changelogSection: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text(appState.currentLanguage == "Polski" ? "Kronika Rozwoju Projektu" : "Project Version History")
                    .font(.system(size: 16, weight: .bold))

                Spacer()

                Text(appState.currentLanguage == "Polski" ? "\(filteredChangelogEntries.count) wersji" : "\(filteredChangelogEntries.count) versions")
                    .font(.system(size: 11, weight: .semibold, design: .monospaced))
                    .padding(.horizontal, 8)
                    .padding(.vertical, 3)
                    .background(Capsule().fill(appState.accentColor.opacity(0.15)))
                    .foregroundColor(appState.accentColor)
            }

            // Search Bar
            HStack {
                Image(systemName: "magnifyingglass")
                    .foregroundColor(.secondary)
                TextField(appState.currentLanguage == "Polski" ? "Szukaj w historii wersji (np. audio, ffmpeg, anime)..." : "Search changelog (e.g. audio, ffmpeg, anime)...", text: $changelogSearch)
                    .textFieldStyle(.plain)
                if !changelogSearch.isEmpty {
                    Button(action: { changelogSearch = "" }) {
                        Image(systemName: "xmark.circle.fill")
                            .foregroundColor(.secondary)
                    }
                    .buttonStyle(.plain)
                }
            }
            .padding(10)
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color.primary.opacity(0.04))
                    .overlay(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .stroke(Color.primary.opacity(0.08), lineWidth: 1)
                    )
            )

            // Milestone Filter Chips
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(milestoneFilters, id: \.tag) { mf in
                        Button(action: {
                            withAnimation(.spring(response: 0.25, dampingFraction: 0.8)) {
                                selectedVersionMilestone = mf.tag
                            }
                        }) {
                            Text(mf.title)
                                .font(.system(size: 11, weight: selectedVersionMilestone == mf.tag ? .bold : .medium))
                                .padding(.horizontal, 10)
                                .padding(.vertical, 5)
                                .background(
                                    Capsule().fill(selectedVersionMilestone == mf.tag ? appState.accentColor : Color.primary.opacity(0.06))
                                )
                                .foregroundColor(selectedVersionMilestone == mf.tag ? .white : .secondary)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(.vertical, 2)
            }

            // Version Cards
            LazyVStack(alignment: .leading, spacing: 10) {
                if filteredChangelogEntries.isEmpty {
                    VStack(spacing: 8) {
                        Image(systemName: "clock.arrow.circlepath")
                            .font(.system(size: 28))
                            .foregroundColor(.secondary)
                        Text(appState.currentLanguage == "Polski" ? "Brak wersji pasujących do wyszukiwania" : "No version entries matching search")
                            .font(.system(size: 12))
                            .foregroundColor(.secondary)
                    }
                    .frame(maxWidth: .infinity)
                    .padding(30)
                } else {
                    ForEach(filteredChangelogEntries) { item in
                        VStack(alignment: .leading, spacing: 8) {
                            HStack(alignment: .center, spacing: 8) {
                                Text(item.version)
                                    .font(.system(size: 12, weight: .bold, design: .monospaced))
                                    .padding(.horizontal, 8)
                                    .padding(.vertical, 3)
                                    .background(
                                        Capsule().fill(appState.accentColor.opacity(0.2))
                                    )
                                    .foregroundColor(appState.accentColor)

                                if !item.date.isEmpty {
                                    Text(item.date)
                                        .font(.system(size: 11))
                                        .foregroundColor(.secondary)
                                }

                                Spacer()
                            }

                            Text(item.title)
                                .font(.system(size: 13, weight: .semibold))
                                .foregroundColor(.primary)

                            if !item.points.isEmpty {
                                VStack(alignment: .leading, spacing: 4) {
                                    ForEach(item.points, id: \.self) { pt in
                                        HStack(alignment: .top, spacing: 6) {
                                            Text("•")
                                                .foregroundColor(appState.accentColor)
                                            Text(pt)
                                                .font(.system(size: 11))
                                                .foregroundColor(.secondary)
                                                .fixedSize(horizontal: false, vertical: true)
                                        }
                                    }
                                }
                            }
                        }
                        .padding(14)
                        .background(
                            RoundedRectangle(cornerRadius: 10, style: .continuous)
                                .fill(Color.primary.opacity(0.03))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 10, style: .continuous)
                                        .stroke(Color.primary.opacity(0.08), lineWidth: 1)
                                )
                        )
                    }
                }
            }
        }
    }

    private var milestoneFilters: [(tag: String, title: String)] {
        if appState.currentLanguage == "Polski" {
            return [
                ("ALL", "Wszystkie"),
                ("v2.4", "v2.4 Kodeki i NLE"),
                ("v2.", "v2.0-v2.3 Native"),
                ("v1.4", "v1.4x Szlif UI"),
                ("v1.3", "v1.3x Jakość"),
                ("v1.", "v1.0x-v1.2x"),
                ("v0.", "v0.x Początki")
            ]
        } else {
            return [
                ("ALL", "All Versions"),
                ("v2.4", "v2.4 Codecs & NLE"),
                ("v2.", "v2.0-v2.3 Native"),
                ("v1.4", "v1.4x Polish"),
                ("v1.3", "v1.3x Quality"),
                ("v1.", "v1.0x-v1.2x"),
                ("v0.", "v0.x Foundations")
            ]
        }
    }

    private var filteredChangelogEntries: [ChangelogItem] {
        let all = loadAllChangelog(lang: appState.currentLanguage)
        var list = all

        if selectedVersionMilestone != "ALL" {
            list = list.filter { item in
                if selectedVersionMilestone == "v2." {
                    return item.version.hasPrefix("v2.") && !item.version.hasPrefix("v2.4")
                }
                if selectedVersionMilestone == "v1." {
                    return item.version.hasPrefix("v1.0") || item.version.hasPrefix("v1.1") || item.version.hasPrefix("v1.2")
                }
                return item.version.hasPrefix(selectedVersionMilestone)
            }
        }

        if !changelogSearch.isEmpty {
            let q = changelogSearch.lowercased()
            list = list.filter { item in
                item.version.lowercased().contains(q) ||
                item.title.lowercased().contains(q) ||
                item.points.contains(where: { $0.lowercased().contains(q) })
            }
        }

        return list
    }

    // MARK: - 4. Diagnostics & Logs Section
    private var diagnosticsSection: some View {
        VStack(alignment: .leading, spacing: 16) {
            // System Hardware & Environment Cards
            LazyVGrid(columns: [GridItem(.flexible()), GridItem(.flexible()), GridItem(.flexible()), GridItem(.flexible())], spacing: 10) {
                MetricCard(
                    title: appState.currentLanguage == "Polski" ? "Procesor (CPU)" : "Processor (CPU)",
                    val: appState.systemHardware.cpuModel,
                    status: "\(appState.systemHardware.coreCount) Cores",
                    icon: "cpu",
                    color: .cyan
                )
                MetricCard(
                    title: appState.currentLanguage == "Polski" ? "Pamięć RAM" : "System Memory",
                    val: appState.systemHardware.ramSummary,
                    status: "Unified / Host",
                    icon: "memorychip",
                    color: .indigo
                )
                MetricCard(
                    title: appState.currentLanguage == "Polski" ? "Akceleracja Wideo" : "Hardware Accel",
                    val: "VideoToolbox",
                    status: "H264 / HEVC / ProRes",
                    icon: "bolt.fill",
                    color: .green
                )
                MetricCard(
                    title: appState.currentLanguage == "Polski" ? "Pamięć Masowa" : "Primary Storage",
                    val: String(format: "%.0f GB Free", appState.systemHardware.diskFreeGB),
                    status: String(format: "of %.0f GB", appState.systemHardware.diskTotalGB),
                    icon: "internaldrive",
                    color: .orange
                )
            }

            // Engine Paths Info Box
            HStack(spacing: 12) {
                Image(systemName: "shippingbox.fill")
                    .foregroundColor(appState.accentColor)
                    .font(.system(size: 14))

                VStack(alignment: .leading, spacing: 2) {
                    Text(appState.currentLanguage == "Polski" ? "Środowisko Uruchomieniowe (Plug-and-Play):" : "Runtime Environment (Plug-and-Play):")
                        .font(.system(size: 11, weight: .semibold))
                        .foregroundColor(.primary)
                    Text("\(appState.engineDiagnostics.engineType): \(appState.engineDiagnostics.pythonPath)  •  FFmpeg: \(appState.engineDiagnostics.ffmpegPath ?? "Auto-Download")")
                        .font(.system(size: 10, design: .monospaced))
                        .foregroundColor(.secondary)
                        .lineLimit(1)
                        .truncationMode(.middle)
                }

                Spacer()

                Button(action: {
                    appState.refreshSystemHardware()
                    appState.refreshEngineDiagnostics(announce: true)
                }) {
                    Text(appState.currentLanguage == "Polski" ? "Weryfikuj" : "Verify")
                        .font(.system(size: 10, weight: .semibold))
                }
                .controlSize(.small)
            }
            .padding(10)
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color.primary.opacity(0.04))
                    .overlay(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .stroke(Color.primary.opacity(0.08), lineWidth: 1)
                    )
            )

            // Toolbar: Filter + Actions
            HStack(spacing: 8) {
                Text(appState.currentLanguage == "Polski" ? "Strumień Logów Systemowych" : "System Log Stream")
                    .font(.system(size: 13, weight: .bold))

                Spacer()

                Picker("", selection: $logFilter) {
                    Text(appState.currentLanguage == "Polski" ? "Wszystkie" : "All Logs").tag("ALL")
                    Text("System").tag("SYSTEM")
                    Text("Config").tag("CONFIG")
                    Text("Perf").tag("PERF")
                    Text("Info").tag("INFO")
                    Text("Warnings").tag("WARNING")
                    Text("Errors").tag("ERROR")
                }
                .frame(width: 110)

                Button(action: {
                    let report = appState.generateFullDiagnosticReport()
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(report, forType: .string)
                    appState.showToast(appState.currentLanguage == "Polski" ? "Skopiowano pełny raport diagnostyczny!" : "Full diagnostic report copied!", icon: "doc.on.clipboard.fill")
                }) {
                    HStack(spacing: 4) {
                        Image(systemName: "doc.on.clipboard.fill")
                        Text(appState.currentLanguage == "Polski" ? "Raport Diagnostyczny" : "Diagnostic Report")
                    }
                }
                .help(appState.currentLanguage == "Polski" ? "Kopiuj pełną specyfikację maszyny, ustawienia sesji i logi" : "Copy full system specs, session configuration, and logs")
                .controlSize(.small)

                Button(action: {
                    appState.loadPersistentLogs()
                    appState.showToast(appState.currentLanguage == "Polski" ? "Odświeżono logi z dysku" : "Reloaded focus_debug.log", icon: "arrow.clockwise")
                }) {
                    Image(systemName: "arrow.clockwise")
                }
                .help(appState.currentLanguage == "Polski" ? "Wczytaj najnowsze logi z focus_debug.log" : "Reload from focus_debug.log")
                .controlSize(.small)

                Button(action: {
                    let logURL = URL(fileURLWithPath: ("~/Library/Logs/Focus" as NSString).expandingTildeInPath)
                    NSWorkspace.shared.open(logURL)
                }) {
                    Image(systemName: "folder")
                }
                .help(appState.currentLanguage == "Polski" ? "Otwórz katalog z logami w Finderze" : "Open logs folder in Finder")
                .controlSize(.small)

                Button(appState.currentLanguage == "Polski" ? "Kopiuj Logi" : "Copy Logs") {
                    let text = appState.logLines.joined(separator: "\n")
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(text, forType: .string)
                    appState.showToast(appState.currentLanguage == "Polski" ? "Skopiowano logi do schowka!" : "Logs copied to clipboard!", icon: "doc.on.doc")
                }
                .controlSize(.small)

                Button(appState.currentLanguage == "Polski" ? "Wyczyść" : "Clear") {
                    appState.logLines.removeAll()
                }
                .controlSize(.small)
            }

            // Monospace Log Console
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 3) {
                        if filteredLogs.isEmpty {
                            VStack(spacing: 6) {
                                Image(systemName: "terminal")
                                    .font(.system(size: 24))
                                    .foregroundColor(.secondary)
                                Text(appState.currentLanguage == "Polski" ? "Brak logów pasujących do wybranego filtra" : "No log messages matching filter")
                                    .font(.system(size: 11, design: .monospaced))
                                    .foregroundColor(.secondary)
                            }
                            .frame(maxWidth: .infinity)
                            .padding(24)
                        } else {
                            ForEach(filteredLogs.indices, id: \.self) { idx in
                                let line = filteredLogs[idx]
                                HStack(alignment: .top, spacing: 8) {
                                    Text(String(format: "%03d", idx + 1))
                                        .font(.system(size: 10, weight: .regular, design: .monospaced))
                                        .foregroundColor(.secondary.opacity(0.6))
                                        .frame(width: 28, alignment: .trailing)

                                    Text(line)
                                        .font(.system(size: 11, design: .monospaced))
                                        .foregroundColor(logColor(line))
                                        .frame(maxWidth: .infinity, alignment: .leading)
                                        .textSelection(.enabled)
                                }
                                .id(idx)
                            }
                        }
                    }
                    .padding(12)
                }
                .frame(minHeight: 280, maxHeight: 380)
                .background(Color.black.opacity(0.88))
                .cornerRadius(10)
                .overlay(
                    RoundedRectangle(cornerRadius: 10)
                        .stroke(Color.white.opacity(0.12), lineWidth: 1)
                )
                .onAppear {
                    if appState.logLines.isEmpty {
                        appState.loadPersistentLogs()
                    }
                }
            }
        }
    }

    private var filteredLogs: [String] {
        if logFilter == "ALL" { return appState.logLines }
        return appState.logLines.filter { $0.localizedCaseInsensitiveContains(logFilter) }
    }

    private func logColor(_ line: String) -> Color {
        let upper = line.uppercased()
        if upper.contains("[ERROR]") || upper.contains("FAILED") || upper.contains("EXCEPTION") {
            return Color(hex: "#EF4444") // Red
        }
        if upper.contains("[WARNING]") {
            return Color(hex: "#F97316") // Orange
        }
        if upper.contains("[SYSTEM]") {
            return Color(hex: "#06B6D4") // Cyan
        }
        if upper.contains("[CONFIG]") {
            return Color(hex: "#C084FC") // Purple
        }
        if upper.contains("[PERF]") {
            return Color(hex: "#10B981") // Mint / Emerald
        }
        if upper.contains("[SUMMARY]") || upper.contains("[SUCCESS]") || upper.contains("COMPLETE") {
            return Color(hex: "#F59E0B") // Amber / Gold
        }
        if upper.contains("[INFO]") {
            return Color(hex: "#38BDF8") // Sky Blue
        }
        if line.contains("====") || line.contains("----") {
            return Color(hex: "#64748B") // Slate
        }
        return .white.opacity(0.9)
    }
}

// MARK: - Supporting Sub-Views & Data Models

private struct ThemeOptionCard: View {
    let title: String
    let icon: String
    let isSelected: Bool
    let accentColor: Color
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(spacing: 8) {
                Image(systemName: icon)
                    .font(.system(size: 20, weight: .semibold))
                    .foregroundColor(isSelected ? accentColor : .secondary)

                Text(title)
                    .font(.system(size: 11, weight: isSelected ? .bold : .medium))
                    .foregroundColor(isSelected ? .primary : .secondary)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 14)
            .background(
                RoundedRectangle(cornerRadius: 8, style: .continuous)
                    .fill(Color.primary.opacity(0.04))
                    .overlay(
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .stroke(isSelected ? accentColor : Color.primary.opacity(0.08), lineWidth: isSelected ? 2 : 1)
                    )
            )
        }
        .buttonStyle(.plain)
    }
}

private struct MetricCard: View {
    let title: String
    let val: String
    let status: String
    let icon: String
    let color: Color

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Image(systemName: icon)
                    .foregroundColor(color)
                    .font(.system(size: 13))
                Spacer()
                Text(status)
                    .font(.system(size: 9, weight: .bold))
                    .foregroundColor(color)
            }

            Text(val)
                .font(.system(size: 13, weight: .bold))
                .foregroundColor(.primary)
                .lineLimit(1)

            Text(title)
                .font(.system(size: 10))
                .foregroundColor(.secondary)
        }
        .padding(10)
        .background(
            RoundedRectangle(cornerRadius: 8, style: .continuous)
                .fill(Color.primary.opacity(0.04))
                .overlay(
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .stroke(Color.primary.opacity(0.08), lineWidth: 1)
                )
        )
    }
}

private struct ManualChapter: Identifiable {
    let id: Int
    let icon: String
    let title: String
    let content: String
}

private func manualChapters(lang: String) -> [ManualChapter] {
    if lang == "Polski" {
        return [
            ManualChapter(id: 1, icon: "person.crop.rectangle.stack", title: "1. Wprowadzenie i Tryby Detekcji (Ludzie vs Anime)", content: "Focus wyposażony jest w dwa dedykowane silniki śledzenia:\n• Live Action / Prawdziwe twarze: Wykorzystuje głębokie modele neuronowe (dlib 68 punktów kluczowych) precyzyjnie śledzące aktorów nawet przy dynamicznych obrotach głowy i zmiennym oświetleniu.\n• Animacja 2D / Postacie Anime: Dedykowany klasyfikator kaskadowy Haar/LBP zoptymalizowany pod rysunkowe kontury, oczy i styl mangowy."),
            ManualChapter(id: 2, icon: "wand.and.stars", title: "2. Wybór Celu i Wskazywanie Materiału", content: "Wybierz pojedynczy plik wideo lub cały folder z odcinkami za pomocą jednego kliknięcia (Przeglądaj...). Następnie wskaż kadr referencyjny twarzy lub skorzystaj z Galerii Znanych Postaci. Po ustawieniu kliknij 'Rozpocznij Skanowanie i Analizę'."),
            ManualChapter(id: 3, icon: "folder.badge.gearshape", title: "3. Przetwarzanie Wielu Odcinków (Batch & Seasons)", content: "Aplikacja automatycznie rozpoznaje konwencje nazewnictwa S01E01, S01E02, sortując pliki w idealnej kolejności fabularnej. Możesz połączyć wszystkie sceny w jeden zbiorczy Master Scenepack."),
            ManualChapter(id: 4, icon: "speaker.wave.3", title: "4. Ścieżki Dźwiękowe i Zachowanie Wielu Audio", content: "Wybierz konkretny strumień audio (np. oryginalny japoński dubbing) LUB wybierz opcję 'Keep All Audio Tracks (Multi-Audio)'. Opcja multi-audio zachowuje wszystkie ścieżki w wyeksportowanym pliku, pozwalając na przełączanie lektora bezpośrednio w programie montażowym (Premiere Pro / After Effects)."),
            ManualChapter(id: 5, icon: "slider.horizontal.3", title: "5. Parametry Strojenia (Margins, Frame Skip, Gap Bridge)", content: "• Pad Before / Pad After: Margines bezpieczeństwa przed i po ujęciu postaci.\n• Gap Bridge: Łączy ujęcia, gdy postać mrugnie lub odwróci wzrok na 1-2 sekundy.\n• Min Scene: Odrzuca przypadkowe mikroujęcia krótsze niż zadany próg.\n• Frame Skip: Przyspiesza analizę klatek wideo."),
            ManualChapter(id: 6, icon: "waveform.badge.mic", title: "6. Ochrona Dialogów (VAD) i Weryfikacja Głosu (MFCC)", content: "Inteligentne VAD (Voice Activity Detection) przyciąga punkty cięcia do naturalnych przerw w mowie, eliminując ucinanie wypowiedzi w pół słowa. Weryfikacja głosu dopasowuje tembr postaci, odrzucając sceny, w których mówi wyłącznie narrator z tła."),
            ManualChapter(id: 7, icon: "forward.frame", title: "7. Pomijanie Czołówek (Intro i Outro)", content: "Bada metadane rozdziałów MKV/MP4 (Opening, Ending, OP, ED) i automatycznie pomija je podczas skanowania, przyspieszając pracę o 15% i eliminując czołówki z gotowego scenepacka."),
            ManualChapter(id: 8, icon: "aspectratio", title: "8. Format Płótna i Kadrowanie (16:9 / 9:16)", content: "• 16:9 Original: Oryginalny format kinowy.\n• 9:16 Vertical (Character Tracking): Śledzi twarz postaci w pionowym kadrze do rolek i TikToków.\n• 9:16 Vertical (Blurred Background): Wideo z estetycznym rozmytym tłem."),
            ManualChapter(id: 9, icon: "bolt.fill", title: "9. Jakość Eksportu i Akceleracja Apple Silicon", content: "Domyślnie silnik wykorzystuje sprzętowe kodowanie Apple VideoToolbox (h264_videotoolbox). Tryb Auto dobiera optymalny bitrate z zapasem +15%, a tryb Maximum zapewnia krystaliczną jakość studyjną."),
            ManualChapter(id: 10, icon: "power", title: "10. Blokada Uśpienia i Automatyzacja", content: "Funkcja Inhibit Sleep blokuje usypianie systemu macOS (poprzez asercję IOKit), zapewniając nieprzerwane działanie podczas długich nocnych eksportów. Funkcja Auto-Render pozwala na natychmiastowe generowanie scenepacka bez oczekiwania na akceptację klipów.")
        ]
    } else {
        return [
            ManualChapter(id: 1, icon: "person.crop.rectangle.stack", title: "1. Introduction & Detection Modes (Real Faces vs Anime)", content: "Focus features two dedicated face tracking engines:\n• Live Action / Real Faces: Deep neural models (dlib 68-point landmarks) tracking actors across dynamic lighting and angles.\n• 2D Animation / Anime: Specialized Haar/LBP cascade classifier tuned for 2D animated eyes and contours."),
            ManualChapter(id: 2, icon: "wand.and.stars", title: "2. Target Selection & Video Scanning", content: "Select a single video or an entire season folder with one click (Browse...). Choose a reference face image or select an existing profile from the Gallery. Click 'Scan and Analyze Video' to start."),
            ManualChapter(id: 3, icon: "folder.badge.gearshape", title: "3. Multi-Episode Batch & Season Processing", content: "Automatically identifies S01E01 episode patterns and orders scenes chronologically. Consolidates all character appearances into a single Master Scenepack."),
            ManualChapter(id: 4, icon: "speaker.wave.3", title: "4. Audio Tracks & Multi-Audio Preservation", content: "Select a single audio stream or choose 'Keep All Audio Tracks (Multi-Audio)'. Multi-audio maintains all original audio streams in the exported file for flexible editing in Premiere Pro / After Effects."),
            ManualChapter(id: 5, icon: "slider.horizontal.3", title: "5. Detection Tuning (Margins, Frame Skip, Gap Bridge)", content: "• Pad Before / Pad After: Safety margin padding before and after character appearance.\n• Gap Bridge: Bridges gaps when the character blinks or looks away.\n• Min Scene: Filters out micro-shots shorter than the threshold.\n• Frame Skip: Speeds up analysis."),
            ManualChapter(id: 6, icon: "waveform.badge.mic", title: "6. Dialogue Protection (VAD) & Speaker Verification", content: "Voice Activity Detection snaps cut points to natural silence gaps so dialogue is never cut in half. MFCC voice verification matches vocal timbre to reject narrator-only audio."),
            ManualChapter(id: 7, icon: "forward.frame", title: "7. Intro & Outro Skipping (Opening & Ending)", content: "Reads MKV/MP4 chapter markers (Opening, Ending, OP, ED) to skip intros during scanning, saving 15% scan time."),
            ManualChapter(id: 8, icon: "aspectratio", title: "8. Canvas Framing (16:9 / 9:16 Vertical)", content: "• 16:9 Original: Cinema widescreen format.\n• 9:16 Vertical (Character Tracking): Smoothly centers character face in portrait mode for TikTok/Shorts/Reels.\n• 9:16 Vertical (Blurred Background): Padded portrait layout with blurred background."),
            ManualChapter(id: 9, icon: "bolt.fill", title: "9. Export Quality & Hardware Acceleration", content: "Powered by Apple VideoToolbox hardware encoding. Auto mode matches source bitrate with +15% quality headroom; Maximum mode delivers master-grade CRF 14 exports."),
            ManualChapter(id: 10, icon: "power", title: "10. System Sleep Inhibition & Auto-Render", content: "Native IOKit power assertion prevents macOS from sleeping during long processing sessions. Auto-Render immediately exports clips after analysis.")
        ]
    }
}

private struct ChangelogItem: Identifiable {
    let version: String
    let date: String
    let title: String
    let points: [String]

    var id: String { version }
}

private var cachedChangelogPL: [ChangelogItem]?
private var cachedChangelogEN: [ChangelogItem]?

private func loadAllChangelog(lang: String) -> [ChangelogItem] {
    let isPolish = (lang == "Polski")
    if isPolish, let cached = cachedChangelogPL, !cached.isEmpty { return cached }
    if !isPolish, let cached = cachedChangelogEN, !cached.isEmpty { return cached }

    // Not Bundle.module: it stops the whole app when SwiftPM's resource bundle is not where it was built
    var urlsToTry: [URL] = []
    if let mainURL = Bundle.main.url(forResource: "changelog", withExtension: "json") {
        urlsToTry.append(mainURL)
    }
    if let resURL = Bundle.main.resourceURL {
        urlsToTry.append(resURL.appendingPathComponent("changelog.json"))
        urlsToTry.append(resURL.appendingPathComponent("Resources/changelog.json"))
    }
    let bundleURL = Bundle.main.bundleURL
    let projectDir = bundleURL.deletingLastPathComponent().deletingLastPathComponent()
    urlsToTry.append(projectDir.appendingPathComponent("FocusMac/Sources/FocusMac/Resources/changelog.json"))

    for url in urlsToTry {
        if let data = try? Data(contentsOf: url),
           let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let rawList = (isPolish ? json["pl"] : json["en"]) as? [[String: Any]] {
            let items = rawList.compactMap { dict -> ChangelogItem? in
                guard let v = dict["version"] as? String,
                      let t = dict["title"] as? String else { return nil }
                let d = (dict["date"] as? String) ?? ""
                let pts = (dict["points"] as? [String]) ?? []
                return ChangelogItem(version: v, date: d, title: t, points: pts)
            }
            if !items.isEmpty {
                if isPolish { cachedChangelogPL = items } else { cachedChangelogEN = items }
                return items
            }
        }
    }

    return fallbackChangelogEntries
}

private let fallbackChangelogEntries: [ChangelogItem] = [
    ChangelogItem(
        version: "v2.4.7",
        date: "2026-12-23",
        title: "Version number and signature of the Qt app on Mac",
        points: [
            "Mac, Qt version: Finder shows the real version number of the app. Before, it always said 0.0.0.",
            "Mac, Qt version: the app has a complete signature. Before, macOS could report the downloaded app as damaged."
        ]
    ),
    ChangelogItem(
        version: "v2.4.6",
        date: "2026-12-22",
        title: "Clip ratings, resumable renders and a character library",
        points: [
            "Clip ratings: every clip gets a score from 0 to 100 after the scan. Keep the best clips or the best minutes and change your mind without a new scan.",
            "Solo or together: keep only clips where nobody else's face is visible, or only those with a second chosen character.",
            "No repeats: of clips that show the same shots in recaps, flashbacks and openings only the best one stays.",
            "No burned-in text: clips with subtitles in the picture can be left out. Clips with a channel logo are marked.",
            "Interrupted renders can be continued after a crash, a full or unplugged disk, or closing the app. Missing disk space is reported before the render starts.",
            "Size limit and CapCut preset: the bitrate is lowered to fit, one sound track is kept, and the file is split into parts when the picture would suffer.",
            "Character library: save a character once and use it for other episodes in both apps.",
            "Trimming: the start and end of a clip can be corrected in the preview, in the Qt version also in the table.",
            "Qt window: the options wrap instead of being cut off at the right edge.",
            "An output folder that cannot be written to and a disk that disappears are reported clearly, and special characters in a character's name no longer break the file name.",
            "Windows: the Intel encoder and x264 are used before Microsoft's software encoder, and AV1 works with more FFmpeg packages. The log says when FFmpeg cannot encode the chosen format.",
            "The Mac package contains FFmpeg 9.1 under the GPL, and all packages contain the license texts of third-party software."
        ]
    ),
    ChangelogItem(
        version: "v2.4.5",
        date: "2026-12-22",
        title: "Faster rendering and MKV timing fix",
        points: [
            "Rendering is faster: sound is compressed while the clips render, so joining only copies it. Picture and sound are unchanged.",
            "Black bar detection stops as soon as bars are ruled out, and several episodes are examined at the same time.",
            "MKV export with FFmpeg 6, the version in the DMG, writes correct frame times. In v2.4.4 the video came out many times too long."
        ]
    ),
    ChangelogItem(
        version: "v2.4.4",
        date: "2026-12-22",
        title: "Reliability release: crashes, cancelling, sync and export accuracy",
        points: [
            "Native macOS app: opening the changelog or a clip preview no longer closes the app, and MKV clips can be previewed.",
            "Cancel now stops FFmpeg at once and removes temporary files. The Qt window has its own Cancel button, and a job cancelled while it is still starting no longer runs in the background.",
            "Exporting onto the source video is refused. Before, it overwrote the source.",
            "Joined clips keep picture and sound in sync over the whole scenepack, with no gaps at the joins. Sources with different sizes, frame rates or no sound can be mixed.",
            "Snap to cuts works again: camera cuts were not detected at all. Recordings with a variable frame rate are cut at the right times.",
            "Opening and ending detection reads chapter names properly and no longer removes the first 90 seconds when no opening is found in a short video.",
            "EDL, Premiere XML, marker and chapter files use exact frames, one reel per source and linked stereo sound.",
            "Character gallery: portraits work as a reference in live action mode, and the native app can scan the gallery.",
            "HDR sources are tone mapped to SDR, and black bars are removed only when they are on both sides.",
            "Qt window: separate scenepacks per episode, TikTok and YouTube presets, decimal commas and thumbnails of loaded scans work. Russian and Ukrainian were removed from the language list because they had no translations.",
            "Native macOS app: added loudness normalization, deinterlacing and black bar switches. Settings are remembered, and closing the window quits the app after asking if a job is running.",
            "The remote agent requires an access token in the X-Focus-Token header. It is printed when the agent starts."
        ]
    ),
    ChangelogItem(
        version: "v2.4.3",
        date: "2026-10-30",
        title: "Universal NLE timeline suite, EBU R128 loudness normalization and camera cut snapping",
        points: [
            "Exported full timeline suite: Apple FCPXML (.xml for Premiere and DaVinci Resolve), CMX 3600 EDL (.edl for Avid and Vegas), CSV timeline markers (_markers.csv for marker import), and YouTube chapter timestamps.",
            "Added ITU-R BS.1770-4 and EBU R128 broadcast loudness normalization (-16 LUFS integrated, -1.5 dB True Peak) for consistent dialogue levels across disparate source scenes.",
            "Introduced smart camera cut snapping to align clip boundaries to shot transitions even when voice activity detection is turned off.",
            "Integrated motion-adaptive bwdif deinterlacer for 1080i TV broadcasts and DVD rips.",
            "Preserved exact fractional framerates (23.976, 29.97, 59.94 fps) to eliminate duplicate frame micro-stutters, with optional custom framerate conform."
        ]
    ),
    ChangelogItem(
        version: "v2.4.2",
        date: "2026-10-14",
        title: "Multi-core Frame Preprocessing, Fast-Seek Navigation & Font Stack Cleanup",
        points: [
            "Distributed frame resizing and color conversion across worker threads in parallel, relieving main thread decoding bottlenecks.",
            "Direct keyframe seeking when jumping over skipped intros, outros, or large scene gaps to speed up scan startup.",
            "Optimized native system font stack in Qt stylesheet on macOS and Windows, eliminating font alias lookup delays.",
            "Filtered QuickTime FourCC tags from MKV container chunks for clean remuxing."
        ]
    ),
    ChangelogItem(
        version: "v2.4.1",
        date: "2026-10-11",
        title: "Dynamic Hardware Auto-Scaling, In-Memory Pipeline & Windows Sleep Prevention",
        points: [
            "[THREAD OPTIMIZER] Dynamic CPU logical core and RAM profiling: auto-scales from 2-core laptops to 16/32/64-thread workstations (14 scan threads & 6 AMF GPU render threads on i9-11900KF).",
            "[LOW-RAM SAFETY] Low-RAM safety throttle auto-clamps concurrency under 1.5GB RAM to prevent out-of-memory terminations and disk thrashing.",
            "[IN-MEMORY PIPELINE] Multi-threaded in-memory character discovery: zero intermediate candidate PNG writes to disk during gallery scans.",
            "[GPU & ZERO-RPM] AMD AMF hardware encoding tuned on dedicated VCN ASIC silicon with Zero-RPM passive cooling diagnostics and explanations.",
            "[HW DECODE & CACHE] Hardware decoding added to scene cut detection, with memoized caching for instant 0.00s re-scans.",
            "[SYSTEM INTEGRITY] Cross-platform sleep inhibitor integrated to prevent unattended OS suspension during long sessions."
        ]
    ),
    ChangelogItem(
        version: "v2.4.0",
        date: "2026-10-04",
        title: "Multi-Codec Architecture, Container Selector & 10-bit ProRes Master",
        points: [
            "[VIDEO CODECS] Added multi-codec selector: Auto (Fastest Hardware H.264), Apple HEVC / H.265, AV1 Next-Gen, and Apple ProRes Master.",
            "[PRORES 10-BIT] Full support for Apple ProRes 422 with native 10-bit color depth (yuv422p10le) for broadcast and Hollywood editing workflows.",
            "[CONTAINERS] Added MP4, MKV, and QuickTime MOV container selector with automatic smart switching when ProRes is chosen.",
            "[CHECKPOINTS] Instant scan checkpoint loader: load last_scan_checkpoint.json in 1 click to restore or re-render previous sessions without re-scanning.",
            "[UI PARITY] Full feature and codec parity between native macOS SwiftUI and desktop PySide6 interfaces.",
            "[UI REDESIGN] Re-engineered Studio Dashboard with balanced typography, eliminated wasted empty space, and intuitive video editing terminology."
        ]
    ),
    ChangelogItem(
        version: "v2.3.3",
        date: "2026-09-22",
        title: "Studio Master CRF 14, Target-Volume Scratch & Resilient Checkpointing",
        points: [
            "[QUALITY] Added 'Maximum (Master / CRF 14 / 35 Mbps)' export preset for studio-grade, visually lossless master exports.",
            "[STABILITY] Scratch files are now allocated directly on the target drive volume to prevent internal boot drive space exhaustion.",
            "[RESILIENCE] Added per-episode auto-checkpointing (last_scan_checkpoint.json) to Mac internal storage to protect progress against external drive disconnects."
        ]
    ),
    ChangelogItem(
        version: "v2.3.0",
        date: "2026-09-21",
        title: "Multi-Reference Face Recognition & Editor Features",
        points: [
            "Support multiple character reference faces (semicolon-separated) for robust multi-angle matching.",
            "Smart multi-reference face selector with live badges and addition (+) button.",
            "Full changelog integration with searchable history up to v2.3.0.",
            "Updated macOS native engine and build metadata."
        ]
    ),
    ChangelogItem(
        version: "v2.0.0",
        date: "2026-09-07",
        title: "Native macOS SwiftUI 6 Engine & Dual Ecosystem",
        points: [
            "Native macOS app written in pure SwiftUI 6 with instant sub-100ms startup and ~50MB RAM footprint.",
            "Apple VideoToolbox hardware acceleration and AVKit native video player.",
            "Consolidated Settings Hub with Light/Dark/System theme selector, full 10-chapter guide and changelog.",
            "Apple HIG Liquid Glass pill toolbars and 120Hz ProMotion spring animations.",
            "Native folder selection and single-click destination save panels."
        ]
    ),
    ChangelogItem(
        version: "v1.43",
        date: "2026-09-06",
        title: "Unified Icons, Power Inhibit & Multi-Audio",
        points: [
            "macOS obsidian glass squircle app icon matching native system dock aesthetics.",
            "Cross-platform SleepInhibitor (caffeinate on macOS, SetThreadExecutionState on Windows).",
            "Multi-audio stream preservation (Keep All Audio Tracks).",
            "Auto-render after scan and bulk review selection.",
            "Refined 2x2 detection tuning grid with exact unit badges."
        ]
    ),
    ChangelogItem(
        version: "v1.42",
        date: "2026-09-03",
        title: "Comprehensive Code Audit & Memory Hardening",
        points: [
            "Fixed random segmentation faults in mini-previews via QImage buffer copying.",
            "Decoupled VAD speaker verification from silence gaps.",
            "Removed unused dependencies (scipy, python_speech_features) in favor of pure NumPy MFCC."
        ]
    )
]
