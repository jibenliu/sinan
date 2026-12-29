import NodeConsoleCore
import SwiftUI

struct StatusHeaderView: View {
    @ObservedObject var model: ConsoleModel

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .center, spacing: 12) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(NodeConsoleDisplay.appName)
                        .font(.title2.weight(.semibold))
                    Text(subtitle)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                Spacer(minLength: 8)
                Button {
                    model.refreshNow()
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                }
                .disabled(model.isRefreshing)
                .help("Probe coordinator health and the project node directory now (⌘R)")

                Button {
                    model.openWebClient()
                } label: {
                    Label("Open Web Client", systemImage: "safari")
                }
                .buttonStyle(.borderedProminent)
                .help("Open the browser client for task and approval work at \(model.webClientBaseURL?.absoluteString ?? model.configuration.webClientURL) (⇧⌘O)")
                .accessibilityLabel("Open Web Client")
            }

            HStack(spacing: 10) {
                StatusChip(
                    title: "Coordinator",
                    value: healthValue,
                    level: healthLevel,
                    detail: healthDetail
                )
                StatusChip(
                    title: "Node \(model.expectedNodeLabel)",
                    value: registrationValue,
                    level: registrationLevel,
                    detail: registrationDetail
                )
                StatusChip(
                    title: "Task-ready",
                    value: readinessValue,
                    level: readinessLevel,
                    detail: readinessDetail
                )
                StatusChip(
                    title: "Runner",
                    value: runnerValue,
                    level: runnerLevel,
                    detail: runnerDetail
                )
                Spacer(minLength: 0)
                if let checkedAt = model.status.checkedAt {
                    Text("Checked \(checkedAt.formatted(.dateTime.hour().minute().second()))")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                } else {
                    Text("Not probed yet")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }

            if let project = model.status.hostManagedProject {
                HostManagedBanner(project: project)
            }

            if !model.status.taskReadiness.reasons.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(Array(model.status.taskReadiness.reasons.enumerated()), id: \.offset) { _, reason in
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Image(systemName: "exclamationmark.circle")
                                .font(.caption2)
                            Text(reason)
                                .font(.caption)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                        .foregroundStyle(.secondary)
                    }
                }
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - Derived display values

    private var subtitle: String {
        let project = model.status.expectation?.projectID ?? model.configuration.projectID
        let harness = model.configuration.harness?.displayName ?? "Harness not selected"
        let coordinator = model.coordinatorBaseURL?.absoluteString ?? model.configuration.coordinatorURL
        let scope = model.coordinatorBaseURL?.isLoopback == true ? "direct loopback" : "direct connection"
        return "Managed-node console · project \(project) · \(harness) · \(scope) to \(coordinator)"
    }

    private var healthValue: String {
        switch model.status.health {
        case .unknown: return "Unknown"
        case .healthy: return "Healthy"
        case .unhealthy: return "Degraded"
        case .unreachable: return "Unreachable"
        }
    }

    private var healthLevel: StatusChip.Level {
        switch model.status.health {
        case .unknown: return .unknown
        case .healthy: return .good
        case .unhealthy: return .warning
        case .unreachable: return .bad
        }
    }

    private var healthDetail: String {
        switch model.status.health {
        case .unknown:
            return "Waiting for the coordinator health probe."
        case .healthy(let status, let latency):
            return "GET /v1/health returned status='\(status)' in \(Int(latency.rounded())) ms."
        case .unhealthy(let status, let latency):
            return "GET /v1/health returned status='\(status)' in \(Int(latency.rounded())) ms; expected 'ok'."
        case .unreachable(let failure):
            return "Health probe failed: \(failure.message)"
        }
    }

    private var registrationValue: String {
        model.status.registration.summary
    }

    private var registrationLevel: StatusChip.Level {
        switch model.status.registration.state {
        case .unknown: return .unknown
        case .registered: return model.status.registration.issues.isEmpty ? .good : .warning
        case .notRegistered: return .warning
        case .unavailable: return .bad
        }
    }

    private var registrationDetail: String {
        switch model.status.registration.state {
        case .unknown:
            return "Waiting for the project node directory probe."
        case .registered:
            let issues = model.status.registration.issues
            if issues.isEmpty {
                return "Node \(model.expectedNodeLabel) is listed in the project node directory with matching harness, capability and a fresh heartbeat."
            }
            return "Node \(model.expectedNodeLabel) is registered, with issues: " + issues.joined(separator: " ")
        case .notRegistered:
            return "Node \(model.expectedNodeLabel) is not listed in the project directory yet. The runner self-registers on its next heartbeat (default every 15s)."
        case .unavailable:
            return "The project node directory request failed."
        }
    }

    private var readinessValue: String {
        switch model.status.taskReadiness {
        case .unknown: return "Unknown"
        case .ready: return "Ready"
        case .notReady: return "Not ready"
        }
    }

    private var readinessLevel: StatusChip.Level {
        switch model.status.taskReadiness {
        case .unknown: return .unknown
        case .ready: return .good
        case .notReady:
            if case .unreachable = model.status.health { return .bad }
            return .warning
        }
    }

    private var readinessDetail: String {
        switch model.status.taskReadiness {
        case .unknown:
            return "Waiting for the first probe."
        case .ready:
            return "Coordinator is healthy, node registration is compatible and the runner is running."
        case .notReady(let reasons):
            return reasons.joined(separator: " ")
        }
    }

    private var runnerValue: String {
        switch model.runnerState {
        case .idle: return "Stopped"
        case .running(let pid): return "Running (\(pid))"
        case .stopping(let pid): return "Stopping (\(pid))"
        case .exited(let exit):
            if exit.exitCode == 0 { return "Exited (0)" }
            return "Exited (\(exit.exitCode.map(String.init) ?? "signal"))"
        case .failed: return "Failed"
        }
    }

    private var runnerLevel: StatusChip.Level {
        switch model.runnerState {
        case .idle: return .neutral
        case .running: return .good
        case .stopping: return .warning
        case .exited(let exit): return exit.exitCode == 0 ? .neutral : .warning
        case .failed: return .bad
        }
    }

    private var runnerDetail: String {
        model.runnerState.summary
    }
}
