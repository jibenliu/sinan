import NodeConsoleCore
import SwiftUI

struct RunnerView: View {
    @ObservedObject var model: ConsoleModel

    var body: some View {
        SectionCard {
            HStack(spacing: 8) {
                CardHeader(title: "Node Runner", systemImage: "play.circle")
                Badge(text: stateBadgeText, color: stateBadgeColor)
                Spacer()
                Button {
                    model.startRunner()
                } label: {
                    Label("Start Runner", systemImage: "play.fill")
                }
                .buttonStyle(.borderedProminent)
                .disabled(!model.canStartRunner)
                .help(startHelp)
                .accessibilityLabel("Start Node Runner")

                Button {
                    model.stopRunner()
                } label: {
                    if model.isStopping {
                        Label("Stopping…", systemImage: "hourglass")
                    } else {
                        Label("Stop Runner", systemImage: "stop.fill")
                    }
                }
                .disabled(!model.canStopRunner)
                .help("Stop the runner process group gracefully: SIGTERM, then SIGKILL after 5 seconds (⌘.).")
                .accessibilityLabel("Stop Node Runner")
            }

            if let project = model.hostManagedProject {
                HostManagedBanner(project: project)
            }

            HStack(spacing: 6) {
                Image(systemName: "cpu")
                    .font(.caption)
                    .foregroundStyle(.secondary)
                Text(model.runnerState.summary)
                    .font(.callout)
                    .foregroundStyle(runnerSummaryColor)
                    .textSelection(.enabled)
                Spacer()
                Text(tokenBadgeText)
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            if let preview = model.plannedCommandPreview {
                DisclosureGroup {
                    Text(preview)
                        .font(.system(.caption, design: .monospaced))
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(8)
                        .background(
                            RoundedRectangle(cornerRadius: 6, style: .continuous)
                                .fill(Color(nsColor: .textBackgroundColor).opacity(0.6))
                        )
                } label: {
                    Label("Command preview (token redacted)", systemImage: "terminal")
                        .font(.caption.weight(.medium))
                }
            } else {
                InlineCaption(
                    text: "Fix the configuration issues to preview the exact `uv run python -m node.runner` command.",
                    systemImage: "terminal"
                )
            }

            if case .failed(let message) = model.runnerState {
                NoticeBanner(text: message, isError: true)
            }
            if case .exited(let exit) = model.runnerState, exit.exitCode != 0 {
                NoticeBanner(
                    text: "The runner exited with \(exit.summary). See the log output below before restarting.",
                    isError: true
                )
            }
            InlineCaption(
                text: "Runs `uv run python -m node.runner …` as a child process in its own process group, captures stdout/stderr, and stops it gracefully when you quit the console.",
                systemImage: "info.circle"
            )
        }
    }

    private var stateBadgeText: String {
        switch model.runnerState {
        case .idle: return "Stopped"
        case .running: return "Running"
        case .stopping: return "Stopping"
        case .exited(let exit): return "Exited \(exit.exitCode.map { "\($0)" } ?? "signal")"
        case .failed: return "Failed"
        }
    }

    private var stateBadgeColor: Color {
        switch model.runnerState {
        case .idle: return .secondary
        case .running: return .green
        case .stopping: return .orange
        case .exited(let exit): return exit.exitCode == 0 ? .secondary : .orange
        case .failed: return .red
        }
    }

    private var runnerSummaryColor: Color {
        switch model.runnerState {
        case .failed: return .red
        case .running: return .primary
        case .stopping: return .orange
        default: return .secondary
        }
    }

    private var tokenBadgeText: String {
        guard model.tokenResolution.issues.isEmpty else {
            return "Token: unresolved"
        }
        switch model.tokenResolution.origin {
        case .none: return "Token: none (dev mode)"
        case .environment: return "Token: env"
        case .keychain: return "Token: Keychain"
        case .session: return "Token: session field"
        }
    }

    private var startHelp: String {
        if model.runnerState.isActive {
            return "The runner is already running."
        }
        if model.isStartingRunner {
            return "Checking the project node directory before starting the runner…"
        }
        if let message = model.hostManagedMessage {
            return message
        }
        if let issue = model.allIssues.first {
            return "Fix \(issue.field.displayName): \(issue.message)"
        }
        return "Start `uv run python -m node.runner …` with the resolved configuration (⌘⇧R)."
    }
}
