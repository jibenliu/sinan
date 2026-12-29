import AppKit
import NodeConsoleCore
import SwiftUI

@main
struct NodeConsoleApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @StateObject private var model: ConsoleModel

    init() {
        let arguments = CommandLine.arguments
        if arguments.contains("--version") {
            print("NodeConsole 0.1.0")
            exit(0)
        }
        if arguments.contains("--help") {
            print(
                """
                Sinan Node Console — managed-node console (macOS)

                Usage:
                  NodeConsole            Launch the SwiftUI console window.
                  NodeConsole --version  Print the version and exit.
                  NodeConsole --help     Print this help and exit.

                Headless configuration and coordinator probe diagnostics:
                  swift run NodeConsoleCheck --help
                """
            )
            exit(0)
        }
        _model = StateObject(wrappedValue: ConsoleModel())
    }

    var body: some Scene {
        Window(NodeConsoleDisplay.appName, id: "node-console") {
            ContentView(model: model)
                .onAppear {
                    appDelegate.model = model
                    model.start()
                }
        }
        .defaultSize(width: 1120, height: 780)
        .windowResizability(.contentMinSize)
        .commands {
            CommandMenu("Node") {
                Button("Refresh Status") {
                    model.refreshNow()
                }
                .keyboardShortcut("r", modifiers: [.command])

                Button("Open Web Client") {
                    model.openWebClient()
                }
                .keyboardShortcut("o", modifiers: [.command, .shift])

                Divider()

                Button("Start Runner") {
                    model.startRunner()
                }
                .keyboardShortcut("r", modifiers: [.command, .shift])
                .disabled(model.isHostManaged)

                Button("Stop Runner") {
                    model.stopRunner()
                }
                .keyboardShortcut(".", modifiers: [.command])
            }
        }
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    weak var model: ConsoleModel?

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }

    /// Stop the runner process group gracefully before the app exits.
    /// Returning `.terminateLater` lets the async shutdown complete first.
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard let model, model.runnerIsActive else {
            return .terminateNow
        }
        Task { @MainActor in
            await model.shutdownForTermination()
            NSApp.reply(toApplicationShouldTerminate: true)
        }
        return .terminateLater
    }
}
