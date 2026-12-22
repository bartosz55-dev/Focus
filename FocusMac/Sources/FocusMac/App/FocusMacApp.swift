import SwiftUI
import AppKit

@main
struct FocusMacApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate

    // Owned by the app, not by the window, so a reopened window still shows the running job
    @StateObject private var appState = AppState()

    var body: some Scene {
        WindowGroup(id: MainWindow.id) {
            MainWindow(appState: appState)
        }
        .windowStyle(.hiddenTitleBar)
        .windowToolbarStyle(.unified)
        .defaultSize(width: 1320, height: 860)
        .commands {
            // The engine runs one job at a time; a second window would silently stop the first one's work
            CommandGroup(replacing: .newItem) {}
            CommandGroup(replacing: .appInfo) {
                Button("About Focus") {
                    let credits = NSMutableAttributedString(string: "High-Performance AI Scenepack Generator & Video Studio\nNative Apple Silicon & Intel Engine\nEngineered by Bartosz5500\n\n\(AppState.repositoryURL)")
                    NSApplication.shared.orderFrontStandardAboutPanel(options: [
                        .applicationName: "Focus",
                        .version: AppState.appBuild,
                        .applicationVersion: AppState.appVersionShort,
                        NSApplication.AboutPanelOptionKey(rawValue: "Copyright"): "© 2026 Bartosz5500. All rights reserved.",
                        .credits: credits
                    ])
                }
            }
        }
    }
}

private struct MainWindow: View {
    static let id = "main"

    @Environment(\.openWindow) private var openWindow
    let appState: AppState

    var body: some View {
        MainWindowView(appState: appState)
            .onAppear { AppDelegate.openMainWindow = { openWindow(id: Self.id) } }
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    @MainActor static var openMainWindow: () -> Void = {}

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard ProcessBridge.isRunning else { return .terminateNow }
        let alert = NSAlert()
        let polish = UserDefaults.standard.string(forKey: "currentLanguage") == "Polski"
        alert.messageText = polish ? "Focus nadal pracuje" : "Focus is still working"
        alert.informativeText = polish ? "Zamknięcie aplikacji przerwie pracę. Gotowe klipy renderu zostaną zachowane i później można go dokończyć." : "Quitting stops the current work. Finished clips of a render are kept, so you can complete it later."
        alert.addButton(withTitle: polish ? "Pracuj dalej" : "Keep Working")
        alert.addButton(withTitle: polish ? "Przerwij i zamknij" : "Stop and Quit")
        guard alert.runModal() == .alertFirstButtonReturn else { return .terminateNow }
        // Closing the window is one way to get here, and macOS does not bring it back:
        // the job would go on with nothing to follow or cancel it with
        if !sender.windows.contains(where: { $0.isVisible && $0.styleMask.contains(.closable) }) {
            Self.openMainWindow()
        }
        return .terminateCancel
    }

    func applicationWillTerminate(_ notification: Notification) {
        ProcessBridge.terminateCurrentProcess(keepingClips: true)
        SleepManager.shared.allowSleep()
    }
}
