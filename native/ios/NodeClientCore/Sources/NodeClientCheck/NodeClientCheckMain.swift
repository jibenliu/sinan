import Foundation
import NodeClientCore

/// Headless diagnostics and live-verification driver for the native client
/// core. It talks to the same web client/edge `/api/v1` origin the iOS app
/// uses, so a local dev stack can be exercised without a simulator.
///
/// The node token is not involved here; trusted mode expects the oauth2-proxy
/// session cookie in the `NODECLIENT_COOKIE` environment variable (never on
/// argv) for diagnostic use only and never prints it.
@main
struct NodeClientCheck {
    static let version = "0.1.0"

    struct Options {
        var configuration = ClientConfiguration.default
        var command = "probe"
        var positionals: [String] = []
        var limit = 50
        var reason: String?
        var nodeID: String = ClientConfiguration.Defaults.defaultNodeID
        var harness: String?
        var mode: String = ClientConfiguration.Defaults.defaultMode
        var capabilityRef: String = ClientConfiguration.Defaults.defaultCapabilityRef
        var sopRef: String = ClientConfiguration.Defaults.defaultSOPRef
        var clientTaskId: String?
        var goalFile: String?
        var deliveryType: String = TaskCreateDraft.defaultDeliveryType
        var workspaceMode: String = TaskCreateDraft.defaultWorkspaceMode
        var developmentSession: String?
        var makerChecker = false
        var requiredApprovals: Int = TaskCreateDraft.defaultRequiredApprovals
        var expectedRev: String?
        var parentGoalVersion: String?
        var runID: String?
        var instruction: String?
        var instructionFile: String?
        var confirm = false
        var targetNode: String?
        var help = false
        var versionFlag = false
    }

    static func main() async {
        do {
            let options = try parse(Array(CommandLine.arguments.dropFirst()))
            if options.versionFlag {
                print("NodeClientCheck \(version)")
                exit(0)
            }
            if options.help || options.command == "help" {
                printUsage(to: FileHandle.standardOutput)
                exit(0)
            }
            let exitCode = await run(options)
            exit(exitCode)
        } catch let error as UsageError {
            FileHandle.standardError.write(Data("error: \(error.message)\n\n".utf8))
            printUsage(to: FileHandle.standardError)
            exit(1)
        } catch {
            FileHandle.standardError.write(Data("error: \(error.localizedDescription)\n".utf8))
            exit(1)
        }
    }

    // MARK: - Flow

    static func run(_ options: Options) async -> Int32 {
        let resolver = ClientConfigurationResolver()
        let resolution = resolver.resolve(options.configuration)
        guard resolution.isValid, let configuration = resolution.configuration else {
            print("Configuration: INVALID")
            for issue in resolution.issues {
                print("  - [\(issue.field.rawValue)] \(issue.message)")
            }
            return 1
        }
        print("NodeClientCheck \(version)")
        print("Base URL:          \(configuration.baseURL.absoluteString)")
        print("Identity mode:     \(configuration.identityMode.rawValue)")
        print("Project:           \(configuration.projectID)")
        print("Login path:        \(configuration.loginPath)")

        let environment = ProcessInfo.processInfo.environment
        do {
            let identity = try await resolveIdentity(configuration: configuration, environment: environment)
            let api = NodeClientAPI(configuration: configuration, identity: identity)
            let service = TaskQueryService(api: api)

            switch options.command {
            case "identity":
                let info = try await api.fetchIdentity()
                print("identity mode=\(info.mode) authenticated=\(info.isAuthenticated) actor=\(info.trimmedActor ?? "-") projects=\(info.trimmedProjects.joined(separator: ","))")
                return 0
            case "health":
                let health = try await api.fetchHealth()
                print("health status=\(health.status) healthy=\(health.isHealthy)")
                return health.isHealthy ? 0 : 2
            case "nodes":
                let nodes = try await api.fetchNodes()
                for node in nodes {
                    let onlineText = node.online.map { $0 ? "true" : "false" } ?? "unknown"
                    print("node nodeId=\(node.nodeId) harness=\(node.reportedHarness ?? "-") capability=\(node.capabilityRef) actions=\(node.availableActions.joined(separator: ",")) lastSeen=\(node.lastSeen) online=\(onlineText)")
                }
                print("result nodes=\(nodes.count)")
                return 0
            case "projects":
                let projects = try await api.fetchProjects()
                for project in projects {
                    let workerText = project.workerOnline.map { $0 ? "true" : "false" } ?? "unknown"
                    print("project projectId=\(project.projectId) displayName=\"\(project.resolvedDisplayName)\" kind=\(project.kind) registered=\(project.registered) hostLabel=\"\(project.hostDisplayLabel)\" sourceLabel=\"\(project.sourceDisplayLabel)\" workerNodeId=\(project.workerNodeId ?? "-") workerOnline=\(workerText) nodeCount=\(project.nodeCount) onlineNodeCount=\(project.onlineNodeCount)")
                }
                print("result projects=\(projects.count)")
                return 0
            case "list":
                let items = try await service.loadTaskList(limit: options.limit)
                for item in items {
                    print("task taskId=\(item.taskId) phase=\(item.phase) rev=\(item.rev) goalVersion=\(item.summary.goalVersion) clientTaskId=\(item.summary.clientTaskId) pending=\(item.pendingApprovalCount.map(String.init) ?? "unavailable") pendingKinds=\(item.pendingApprovalKinds.joined(separator: ",")) actionable=\(item.hasActionableApproval) pendingText=\"\(TaskPresentation.taskListPendingText(for: item))\"")
                }
                print("result tasks=\(items.count)")
                return 0
            case "show":
                guard let taskID = options.positionals.first else {
                    throw UsageError(message: "show requires <taskId>")
                }
                let detail = try await service.loadTaskDetail(taskID: taskID)
                printTaskDetail(detail)
                return 0
            case "approval":
                guard let approvalID = options.positionals.first else {
                    throw UsageError(message: "approval requires <approvalId>")
                }
                let approval = try await api.fetchApproval(approvalID: approvalID)
                printApproval(approval)
                return 0
            case "create":
                let draft = try makeDraft(options: options, projectID: configuration.projectID)
                let created = try await service.createTask(draft)
                print("created taskId=\(created.accepted.taskId) goalVersion=\(created.accepted.goalVersion) taskRev=\(created.accepted.taskRev) phase=\(created.accepted.phase) commandId=\(created.accepted.commandId) clientTaskId=\(created.clientTaskId) developmentSession=\(created.accepted.developmentSession ?? "-")")
                print("result taskId=\(created.accepted.taskId) commandId=\(created.accepted.commandId)")
                return 0
            case "revise-goal":
                guard let taskID = options.positionals.first else {
                    throw UsageError(message: "revise-goal requires <taskId>")
                }
                let detail = try await service.loadTaskDetail(taskID: taskID)
                var draft = GoalRevisionDraft(task: detail)
                if let goalFile = options.goalFile {
                    let url = URL(fileURLWithPath: (goalFile as NSString).expandingTildeInPath).standardizedFileURL
                    do {
                        draft.goalText = try String(contentsOf: url, encoding: .utf8)
                    } catch {
                        throw UsageError(message: "could not read --goal-file \(url.path): \(error.localizedDescription)")
                    }
                }
                if let expectedRev = options.expectedRev { draft.expectedTaskRev = expectedRev }
                if let parent = options.parentGoalVersion { draft.parentGoalVersion = parent }
                draft.reason = options.reason ?? "native client: revise goal"
                let outcome = try await service.reviseGoal(task: detail, draft: draft)
                print("goalRevision goalVersion=\(outcome.accepted.goalVersion) previousGoalVersion=\(outcome.previousGoalVersion ?? "-") phase=\(outcome.accepted.phase) taskRev=\(outcome.accepted.taskRev) commandId=\(outcome.accepted.commandId)")
                print("outcome tone=\(outcome.tone.rawValue) title=\"\(outcome.title)\"")
                print("outcomeMessage \(outcome.message)")
                do {
                    let refreshed = try await service.loadTaskDetail(taskID: taskID)
                    printTaskDetail(refreshed)
                } catch {
                    print("warning: goal revision accepted but task refresh failed: \(describe(error))")
                }
                print("result taskId=\(outcome.accepted.taskId) goalVersion=\(outcome.accepted.goalVersion) phase=\(outcome.accepted.phase) taskRev=\(outcome.accepted.taskRev) commandId=\(outcome.accepted.commandId)")
                return 0
            case "steer":
                guard let taskID = options.positionals.first else {
                    throw UsageError(message: "steer requires <taskId>")
                }
                return try await performSteer(
                    taskID: taskID,
                    options: options,
                    service: service
                )
            case "takeover":
                guard let taskID = options.positionals.first else {
                    throw UsageError(message: "takeover requires <taskId>")
                }
                return try await performTakeover(
                    taskID: taskID,
                    options: options,
                    service: service
                )
            case "handoff":
                guard let taskID = options.positionals.first else {
                    throw UsageError(message: "handoff requires <taskId>")
                }
                let detail = try await service.loadTaskDetail(taskID: taskID)
                let state = RunHandoffParser.state(for: detail)
                printHandoff(state, full: true)
                print("result taskId=\(detail.taskId) handoffState=\(handoffStateLabel(state))")
                return 0
            case "control", "retry-control":
                let retry = options.command == "retry-control"
                guard options.positionals.count >= 2 else {
                    let label = retry ? "retry-control" : "control"
                    throw UsageError(message: "\(label) requires <taskId> <REQUEST_STOP|CANCEL_RUN|REQUEST_REPLAN>")
                }
                let taskID = options.positionals[0]
                let kind = options.positionals[1].uppercased()
                if kind == SteerPlanner.kind {
                    guard !retry else {
                        throw UsageError(message: "retry-control only supports REQUEST_STOP or CANCEL_RUN; STEER_RUN is a soft control with no retry")
                    }
                    return try await performSteer(
                        taskID: taskID,
                        options: options,
                        service: service
                    )
                }
                let detail = try await service.loadTaskDetail(taskID: taskID)
                let outcome = try await service.sendControl(task: detail, kind: kind, retry: retry, reason: options.reason)
                print("control commandId=\(outcome.accepted.commandId) kind=\(outcome.accepted.kind) status=\(outcome.accepted.status) phase=\(outcome.accepted.phase) taskRev=\(outcome.accepted.taskRev) retry=\(outcome.retry) previousCommandId=\(outcome.previousControl?.commandId ?? "-")")
                print("outcome tone=\(outcome.tone.rawValue) title=\"\(outcome.title)\"")
                print("outcomeMessage \(outcome.message)")
                do {
                    let refreshed = try await service.loadTaskDetail(taskID: taskID)
                    printTaskDetail(refreshed)
                } catch {
                    print("warning: control accepted but task refresh failed: \(describe(error))")
                }
                print("result taskId=\(outcome.accepted.taskId) kind=\(outcome.accepted.kind) phase=\(outcome.accepted.phase) taskRev=\(outcome.accepted.taskRev) commandId=\(outcome.accepted.commandId) retry=\(outcome.retry)")
                return 0
            case "manifests":
                guard let taskID = options.positionals.first else {
                    throw UsageError(message: "manifests requires <taskId>")
                }
                let page = try await service.loadContextManifests(taskID: taskID, runID: options.runID, limit: options.limit)
                let summaries = ContextAudit.summaries(for: page)
                for summary in summaries {
                    printManifestSummary(summary)
                }
                print("result manifests=\(summaries.count) hasMore=\(page.hasMore) nextCursor=\(page.nextCursor)")
                return 0
            case "decide":
                guard options.positionals.count >= 2 else {
                    throw UsageError(message: "decide requires <approvalId> <choice>")
                }
                let approval = try await api.fetchApproval(approvalID: options.positionals[0])
                printApproval(approval)
                let outcome = try await service.decide(
                    approval: approval,
                    choice: options.positionals[1],
                    reason: options.reason
                )
                print("decision approvalId=\(outcome.approvalID) choice=\(outcome.choice) decisionId=\(outcome.decisionID) taskRev=\(outcome.taskRev) taskPhase=\(outcome.taskPhase ?? "-") commandId=\(outcome.commandID ?? "-")")
                print("outcome tone=\(outcome.tone.rawValue) title=\"\(outcome.title)\"")
                print("outcomeMessage \(outcome.message)")
                if let taskID = approval.taskId {
                    do {
                        let detail = try await service.loadTaskDetail(taskID: taskID)
                        printTaskDetail(detail)
                    } catch {
                        print("warning: decision recorded but task refresh failed: \(describe(error))")
                    }
                }
                print("result approvalId=\(outcome.approvalID) choice=\(outcome.choice) taskPhase=\(outcome.taskPhase ?? "-") taskRev=\(outcome.taskRev)")
                return 0
            case "probe":
                let health = try await api.fetchHealth()
                let nodes = try await api.fetchNodes()
                let items = try await service.loadTaskList(limit: options.limit)
                print("health status=\(health.status) healthy=\(health.isHealthy)")
                print("nodes count=\(nodes.count)")
                print("tasks count=\(items.count)")
                return 0
            default:
                throw UsageError(message: "unknown command: \(options.command)")
            }
        } catch let error as UsageError {
            FileHandle.standardError.write(Data("error: \(error.message)\n\n".utf8))
            printUsage(to: FileHandle.standardError)
            return 1
        } catch let error as ClientError {
            print("error: \(error.userFacingMessage)")
            if let hint = error.recoverySuggestion {
                print("hint: \(hint)")
            }
            return 2
        } catch let error as GoalParseError {
            print("error: \(error.localizedDescription)")
            return 2
        } catch {
            print("error: \(error.localizedDescription)")
            return 2
        }
    }

    // MARK: - Steer

    private static func performSteer(
        taskID: String,
        options: Options,
        service: TaskQueryService
    ) async throws -> Int32 {
        let rawInstruction = try resolveInstruction(options: options)
        let detail = try await service.loadTaskDetail(taskID: taskID)
        let outcome = try await service.sendSteer(
            task: detail,
            instruction: rawInstruction,
            reason: options.reason
        )
        print("steer commandId=\(outcome.accepted.commandId) kind=\(outcome.accepted.kind) status=\(outcome.accepted.status) phase=\(outcome.accepted.phase) taskRev=\(outcome.accepted.taskRev) instructionLength=\(SafeDisplayText.scalarCount(outcome.instruction)) runId=\(outcome.runId) epoch=\(outcome.epoch)")
        print("outcome tone=\(outcome.tone.rawValue) title=\"\(outcome.title)\"")
        print("outcomeMessage \(outcome.message)")
        do {
            let refreshed = try await service.loadTaskDetail(taskID: taskID)
            printTaskDetail(refreshed)
        } catch {
            print("warning: steer accepted but task refresh failed: \(describe(error))")
        }
        print("result taskId=\(outcome.accepted.taskId) kind=\(outcome.accepted.kind) phase=\(outcome.accepted.phase) taskRev=\(outcome.accepted.taskRev) commandId=\(outcome.accepted.commandId) status=\(outcome.accepted.status)")
        return 0
    }

    private static func resolveInstruction(options: Options) throws -> String {
        if let file = options.instructionFile {
            let url = URL(fileURLWithPath: (file as NSString).expandingTildeInPath).standardizedFileURL
            do {
                return try String(contentsOf: url, encoding: .utf8)
            } catch {
                throw UsageError(message: "could not read --instruction-file \(url.path): \(error.localizedDescription)")
            }
        }
        if let instruction = options.instruction {
            return instruction
        }
        throw UsageError(message: "steer requires --instruction TEXT or --instruction-file PATH")
    }

    // MARK: - Takeover

    private static func performTakeover(
        taskID: String,
        options: Options,
        service: TaskQueryService
    ) async throws -> Int32 {
        guard options.confirm else {
            throw ClientError(
                kind: .invalidRequest,
                message: "takeover requires explicit --confirm; no takeover was queued."
            )
        }
        let detail = try await service.loadTaskDetail(taskID: taskID)
        let rawReason = options.reason ?? ""
        let outcome = try await service.sendTakeover(
            task: detail,
            reason: rawReason,
            confirmed: options.confirm,
            targetNodeID: options.targetNode
        )
        let trimmedReason = TakeoverPlanner.validateReason(rawReason).trimmed
        let key = TakeoverPlanner.idempotencyKey(
            taskID: detail.taskId,
            expectedRev: detail.rev,
            runID: detail.currentRunId ?? "",
            epoch: TaskControlPlanner.runEpoch(for: detail) ?? "",
            reason: trimmedReason,
            targetNodeID: outcome.isCrossNode ? outcome.targetNodeID : nil
        )
        let mode = outcome.isCrossNode ? "cross-node" : "same-node"
        let takeoverID = outcome.takeoverID ?? "-"
        let takeoverState = outcome.state ?? "-"
        print("takeover commandId=\(outcome.accepted.commandId) fromRunId=\(outcome.accepted.fromRunId) targetNodeId=\(outcome.accepted.targetNodeId) phase=\(outcome.accepted.phase) taskRev=\(outcome.accepted.taskRev) goalVersion=\(outcome.accepted.goalVersion) reasonLength=\(SafeDisplayText.scalarCount(outcome.reason)) idempotencyKey=\(key) takeoverId=\(takeoverID) state=\(takeoverState) mode=\(mode)")
        print("outcome tone=\(outcome.tone.rawValue) title=\"\(outcome.title)\" complete=\(outcome.isComplete)")
        print("outcomeMessage \(outcome.message)")
        do {
            let refreshed = try await service.loadTaskDetail(taskID: taskID)
            printTaskDetail(refreshed)
        } catch {
            print("warning: takeover accepted but task refresh failed: \(describe(error))")
        }
        print("result taskId=\(outcome.accepted.taskId) phase=\(outcome.accepted.phase) taskRev=\(outcome.accepted.taskRev) goalVersion=\(outcome.accepted.goalVersion) fromRunId=\(outcome.accepted.fromRunId) targetNodeId=\(outcome.accepted.targetNodeId) commandId=\(outcome.accepted.commandId) idempotencyKey=\(key) takeoverId=\(takeoverID) state=\(takeoverState) mode=\(mode)")
        return 0
    }

    // MARK: - Identity

    private static func resolveIdentity(
        configuration: ResolvedClientConfiguration,
        environment: [String: String]
    ) async throws -> ClientIdentity {
        switch configuration.identityMode {
        case .dev:
            guard let actor = configuration.devActor else {
                throw ClientError(kind: .configuration, message: "Dev actor is not configured.")
            }
            let identity = ClientIdentity.dev(actor: actor)
            let api = NodeClientAPI(configuration: configuration, identity: identity)
            let info = try await api.fetchIdentity()
            guard !info.isTrusted else {
                throw ClientError(
                    kind: .configuration,
                    message: "The endpoint reports trusted-header identity, but the CLI/app is configured for dev mode. Check --mode and the web identity mode."
                )
            }
            print("identity mode=\(info.mode) authenticated=\(info.isAuthenticated) actor=\(actor) projects=-")
            return identity
        case .trusted:
            guard let cookie = environment["NODECLIENT_COOKIE"]?.trimmingCharacters(in: .whitespacesAndNewlines),
                  !cookie.isEmpty else {
                throw ClientError(
                    kind: .unauthenticated,
                    message: "Trusted mode needs an edge session. In the app use the web login; for the CLI set NODECLIENT_COOKIE to the oauth2-proxy session cookie value."
                )
            }
            let placeholder = IdentityInfo(mode: "trusted-header", authenticated: true)
            let bootstrap = NodeClientAPI(
                configuration: configuration,
                identity: .trusted(TrustedWebSession(cookieHeader: cookie, identity: placeholder))
            )
            let info = try await bootstrap.fetchIdentity()
            guard info.isTrusted, info.isAuthenticated, info.trimmedActor != nil else {
                throw ClientError(
                    kind: .unauthenticated,
                    message: "The edge session is not authenticated (GET /identity did not report a trusted subject). Sign in through the web login again."
                )
            }
            let session = TrustedWebSession(cookieHeader: cookie, identity: info)
            print("identity mode=\(info.mode) authenticated=\(info.isAuthenticated) actor=\(session.actor ?? "-") projects=\(session.projects.joined(separator: ","))")
            return .trusted(session)
        }
    }

    // MARK: - Printing

    private static func printTaskDetail(_ detail: TaskDetail) {
        print("task taskId=\(detail.taskId) phase=\(detail.phase) rev=\(detail.rev) goalVersion=\(detail.goalVersion) project=\(detail.projectId) creator=\(detail.creator == "" ? "-" : detail.creator) clientTaskId=\(detail.clientTaskId == "" ? "-" : detail.clientTaskId) runId=\(detail.currentRunId ?? "-") epoch=\(detail.currentRunEpoch ?? "-") currentNode=\(detail.currentRunNodeId ?? "-")")
        print("execution deliveryType=\(detail.deliveryType ?? "-") workspaceMode=\(detail.workspaceMode ?? "-") developmentSession=\(detail.developmentSession ?? "-")")
        let guidance = TaskPresentation.guidance(for: detail)
        print("guidance tone=\(guidance.tone.rawValue) title=\"\(guidance.title)\"")
        print("guidanceMessage \(guidance.message)")
        for approval in detail.approvals {
            printApproval(approval)
        }
        if let control = detail.latestControlCommand {
            let receipt = TaskPresentation.controlReceiptText(control.nativeReceipt)
            print("control commandId=\(control.commandId) kind=\(control.kind) status=\(control.status) runId=\(control.runId ?? "-") epoch=\(control.epoch ?? "-") expectedPhase=\(control.expectedPhase ?? "-") instructionLength=\(control.instruction.map { SafeDisplayText.scalarCount($0) } ?? 0) receipt=\"\(receipt)\"")
            if let summary = TaskPresentation.controlSummary(for: detail) {
                print("controlSummary tone=\(summary.tone.rawValue) headline=\"\(summary.headline)\"")
                if let detailText = summary.detail {
                    print("controlDetail \(detailText)")
                }
            }
            if control.kind == SteerPlanner.kind {
                let steer = SteerPlanner.status(for: control)
                print("steer commandId=\(steer.commandId) status=\(steer.status) tone=\(steer.tone.rawValue) title=\"\(steer.title)\"")
                print("steerMessage \(steer.message)")
                if let display = steer.instructionDisplay {
                    print("steerInstruction text=\"\(display.text)\" truncated=\(display.truncated) originalLength=\(display.originalLength)")
                }
            }
        }
        let availability = TaskControlPlanner.availability(for: detail)
        print("controlAvailability stopAllowed=\(availability.stopAllowed) cancelAllowed=\(availability.cancelAllowed) replanAllowed=\(availability.replanAllowed) retryAllowed=\(availability.retryAllowed) busy=\(availability.busyControl?.commandId ?? "-") defaultRetryKind=\(availability.defaultRetryKind ?? "-") state=\"\(availability.stateText)\"")
        print("controlHint \(availability.hint)")
        let steerAvailability = SteerPlanner.availability(for: detail)
        print("steerAvailability activePhase=\(steerAvailability.activePhase) canSend=\(steerAvailability.canSend) hardBusy=\(steerAvailability.hardBusy?.commandId ?? "-") steerBusy=\(steerAvailability.steerBusy?.commandId ?? "-") state=\"\(steerAvailability.stateText)\"")
        let takeoverAvailability = TakeoverPlanner.availability(for: detail)
        print("takeoverAvailability safePhase=\(takeoverAvailability.safePhase) activeTurnPhase=\(takeoverAvailability.activeTurnPhase) canTakeover=\(takeoverAvailability.canTakeover) runId=\(takeoverAvailability.runId ?? "-") epoch=\(takeoverAvailability.epoch ?? "-") busy=\(takeoverAvailability.anyBusyControl?.commandId ?? "-") sourceNode=\(takeoverAvailability.sourceNodeID.isEmpty ? "-" : takeoverAvailability.sourceNodeID) latestState=\(takeoverAvailability.progressState.isEmpty ? "-" : takeoverAvailability.progressState) inProgress=\(takeoverAvailability.takeoverInProgress) state=\"\(takeoverAvailability.stateText)\"")
        printLatestTakeover(takeoverAvailability.latestTakeoverResult, task: detail)
        printHandoff(RunHandoffParser.state(for: detail), full: false)
        if let goal = detail.goal {
            print("goal instructionRef=\(goal.instructionRef.replacingOccurrences(of: "\n", with: " ")) allow=\(goal.allow.count) deny=\(goal.deny.count) acceptanceRefs=\(goal.acceptanceRefs.joined(separator: ",")) sourceRefs=\(goal.sourceRefs.map(\.ref).joined(separator: ","))")
        }
        print("result taskId=\(detail.taskId) phase=\(detail.phase) rev=\(detail.rev)")
    }

    private static func handoffStateLabel(_ state: RunHandoffState) -> String {
        switch state {
        case .missing: return "missing"
        case .malformed: return "malformed"
        case .available: return "available"
        }
    }

    private static func printLatestTakeover(_ result: LatestTakeoverStateResult, task: TaskDetail) {
        switch result {
        case .missing:
            print("latestTakeover state=missing")
        case .malformed(let reason):
            print("latestTakeover state=malformed reason=\"\(reason)\"")
        case .available(let state):
            let warnings = TakeoverPlanner.progressWarnings(for: state, taskID: task.taskId)
            print("latestTakeover state=available takeoverId=\(state.takeoverID) state=\(state.stateLabel) stateKnown=\(state.stateKnown) taskId=\(state.taskID) fromRunId=\(state.fromRunID) fromEpoch=\(state.fromEpoch) fromGoalVersion=\(state.fromGoalVersion) sourceNodeId=\(state.sourceNodeID) targetNodeId=\(state.targetNodeID) exportCommandId=\(state.exportCommandID) startCommandId=\(state.startCommandID) toRunId=\(state.toRunID) bundleDigest=\(state.bundleDigest) bundleSize=\(state.bundleSizeText) error=\"\(state.errorText)\" reasonLength=\(SafeDisplayText.scalarCount(state.reason)) createdAt=\(state.createdAt) updatedAt=\(state.updatedAt) tone=\(state.tone.rawValue) warnings=\(warnings.count)")
            for warning in warnings {
                print("latestTakeoverWarning \(warning)")
            }
            print("latestTakeoverMessage \(TakeoverPlanner.progressText(for: state, taskPhase: task.phase))")
        }
    }

    private static func printHandoff(_ state: RunHandoffState, full: Bool) {
        switch state {
        case .missing:
            print("handoff state=missing")
            print("handoffNote \(RunHandoffParser.advisoryNote)")
        case .malformed(let reason):
            print("handoff state=malformed reason=\"\(reason)\"")
            print("handoffNote \(RunHandoffParser.advisoryNote)")
        case .available(let h):
            print("handoff state=available handoffId=\(h.handoffID) fromRunId=\(h.fromRunID) fromEpoch=\(h.fromEpoch) fromGoalVersion=\(h.fromGoalVersion) toRunId=\(h.toRunID) toEpoch=\(h.toEpoch) toGoalVersion=\(h.toGoalVersion) priorWorkspaceRev=\(h.priorWorkspaceRev) priorBundleEligible=\(h.priorBundleEligible) priorApprovalCount=\(h.priorApprovalCount) priorManifestCount=\(h.priorManifestCount) unresolvedEffects=\(h.unresolvedEffects.count) truncated=\(h.displayTruncated) nodeTruncated=\(h.nodeTruncated) warnings=\(h.warnings.count) handoffDigest=\(h.handoffDigest) createdAt=\(h.createdAt)")
            print("handoffAssertions \(h.assertions.summaryText)")
            for warning in h.warnings {
                print("handoffWarning \(warning)")
            }
            if full {
                print("handoffBundle priorBundleId=\(h.priorBundleID) priorBundleRef=\(h.priorBundleRef) priorArtifactRef=\(h.priorArtifactRef) priorBundleDigest=\(h.priorBundleDigest) priorWorkspaceRev=\(h.priorWorkspaceRev)")
                for approval in h.priorApprovals {
                    print("handoffApproval approvalId=\(approval.approvalID) kind=\(approval.kind) state=\(approval.state) choice=\(approval.choice) decisionRef=\(approval.decisionRef) approvalRev=\(approval.approvalRev) createdAt=\(approval.createdAt) updatedAt=\(approval.updatedAt)")
                }
                for digest in h.priorManifestDigests {
                    print("handoffManifestDigest \(digest)")
                }
                print("handoffInstructionRefs prior=\"\(h.instructionRefsPrior)\" new=\"\(h.instructionRefsNew)\"")
                for effect in h.unresolvedEffects {
                    print("handoffEffect \(effect)")
                }
                for id in h.assertions.missingAssertionIDs {
                    print("handoffMissingAssertion \(id)")
                }
            }
            print("handoffNote \(RunHandoffParser.advisoryNote)")
        }
    }

    private static func printManifestSummary(_ summary: ContextManifestSummary) {
        print("manifest manifestId=\(summary.manifestId) runId=\(summary.runId) commandId=\(summary.commandId ?? "-") goalVersion=\(summary.goalVersion) p0Digest=\(summary.p0Digest) manifestDigest=\(summary.manifestDigest) tokenEstimate=\"\(summary.tokenEstimate ?? "-")\" createdAt=\(summary.createdAt) planRef=\(summary.planRef) renderer=\"\(summary.renderer ?? "-")\" included=\(summary.includedEvidenceCount) omitted=\(summary.omittedEntriesCount) summarySources=\(summary.summarySourcesCount)")
    }

    private static func printApproval(_ approval: Approval) {
        let remaining = TaskPresentation.remainingSecondsText(approval.remainingSeconds) ?? "-"
        let facts = TaskPresentation.boundFacts(for: approval).map { "\($0.key)=\($0.value)" }.joined(separator: "; ")
        print("approval approvalId=\(approval.approvalId) taskId=\(approval.taskId ?? "-") kind=\(approval.kind) state=\(approval.state) executable=\(approval.isExecutable) approvalRev=\(approval.approvalRev) taskRev=\(approval.taskRev) remaining=\"\(remaining)\" choices=\(approval.choices.joined(separator: ",")) boundDigest=\(approval.boundDigest) boundFacts=\"\(facts)\"")
        printPreview(ApprovalPreviewParser.state(for: approval))
    }

    private static func printPreview(_ state: ApprovalPreviewState) {
        switch state {
        case .missing:
            print("preview state=missing")
        case .malformed(let reason):
            print("preview state=malformed reason=\"\(reason)\"")
        case .available(let preview):
            print("preview state=available workspaceRev=\(preview.workspaceRev) previewDigest=\(preview.previewDigest ?? "-") baselineDigest=\(preview.baselineDigest ?? "-") generatedAt=\(preview.generatedAt) fileCount=\(preview.fileCount) filesShown=\(preview.files.count) additions=\(preview.additions) deletions=\(preview.deletions) truncated=\(preview.displayTruncated) nodeTruncated=\(preview.nodeTruncated) redactions=\(preview.redactions) warnings=\(preview.warnings.count)")
            for warning in preview.warnings {
                print("previewWarning \(warning)")
            }
            for file in preview.files {
                // Binary files and omitted excerpts have no renderable diff;
                // report zero metrics so the CLI never suggests content display.
                let renderable = file.hasDisplayableDiff
                let diffLines = renderable ? file.diffText.split(separator: "\n", omittingEmptySubsequences: false).count : 0
                let diffChars = renderable ? SafeDisplayText.scalarCount(file.diffText) : 0
                print("previewFile path=\(file.path) status=\(file.status) additions=\(file.additions) deletions=\(file.deletions) binary=\(file.binary) protected=\(file.protected) outsideAllow=\(file.outsideAllow) truncated=\(file.displayTruncated) diffDisplayable=\(file.hasDisplayableDiff) diffLines=\(diffLines) diffChars=\(diffChars) diffTruncated=\(file.diffTruncated) diffOmitted=\(file.diffOmittedForBudget)")
            }
        }
    }

    private static func makeDraft(options: Options, projectID: String) throws -> TaskCreateDraft {
        let harness = options.harness?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        guard !harness.isEmpty else {
            throw UsageError(message: "create requires --harness codex|claude; no default harness is applied")
        }
        guard TaskCreateDraft.harnessOptions.contains(harness) else {
            throw UsageError(message: "--harness must be 'codex' or 'claude'")
        }
        var draft = TaskCreateDraft.sample(
            projectID: projectID,
            nodeID: options.nodeID,
            harness: harness,
            capabilityRef: options.capabilityRef
        )
        draft.mode = options.mode
        draft.sopRef = options.sopRef
        draft.deliveryType = options.deliveryType
        draft.workspaceMode = options.workspaceMode
        draft.developmentSession = options.developmentSession ?? ""
        draft.makerChecker = options.makerChecker
        draft.requiredApprovals = options.requiredApprovals
        if let clientTaskId = options.clientTaskId?.trimmingCharacters(in: .whitespacesAndNewlines), !clientTaskId.isEmpty {
            draft.clientTaskId = clientTaskId
        }
        if let goalFile = options.goalFile {
            let url = URL(fileURLWithPath: (goalFile as NSString).expandingTildeInPath).standardizedFileURL
            do {
                draft.goalText = try String(contentsOf: url, encoding: .utf8)
            } catch {
                throw UsageError(message: "could not read --goal-file \(url.path): \(error.localizedDescription)")
            }
        }
        return draft
    }

    private static func describe(_ error: Error) -> String {
        if let error = error as? ClientError {
            return error.userFacingMessage
        }
        return error.localizedDescription
    }

    // MARK: - Parsing

    struct UsageError: Error {
        let message: String
    }

    static func parse(_ arguments: [String]) throws -> Options {
        var options = Options()
        var index = 0
        var sawCommand = false

        func value(for flag: String) throws -> String {
            index += 1
            guard index < arguments.count else {
                throw UsageError(message: "\(flag) requires a value")
            }
            return arguments[index]
        }

        while index < arguments.count {
            let argument = arguments[index]
            switch argument {
            case "--help", "-h":
                options.help = true
            case "--version":
                options.versionFlag = true
            case "--base-url":
                options.configuration.baseURL = try value(for: argument)
            case "--mode":
                let raw = try value(for: argument)
                guard let mode = IdentityMode(rawValue: raw) else {
                    throw UsageError(message: "--mode must be 'dev' or 'trusted'")
                }
                options.configuration.identityMode = mode
            case "--actor":
                options.configuration.devActor = try value(for: argument)
            case "--project":
                options.configuration.projectID = try value(for: argument)
            case "--login-path":
                options.configuration.loginPath = try value(for: argument)
            case "--limit":
                let raw = try value(for: argument)
                guard let limit = Int(raw), (1...100).contains(limit) else {
                    throw UsageError(message: "--limit must be an integer between 1 and 100")
                }
                options.limit = limit
            case "--reason":
                options.reason = try value(for: argument)
            case "--node":
                options.nodeID = try value(for: argument)
            case "--harness":
                options.harness = try value(for: argument)
            case "--task-mode":
                options.mode = try value(for: argument)
            case "--capability":
                options.capabilityRef = try value(for: argument)
            case "--sop":
                options.sopRef = try value(for: argument)
            case "--client-task-id":
                options.clientTaskId = try value(for: argument)
            case "--goal-file":
                options.goalFile = try value(for: argument)
            case "--delivery-type":
                let raw = try value(for: argument)
                guard TaskCreateDraft.deliveryTypeOptions.contains(raw) else {
                    throw UsageError(message: "--delivery-type must be 'code' or 'analysis'")
                }
                options.deliveryType = raw
            case "--workspace-mode":
                let raw = try value(for: argument)
                guard TaskCreateDraft.workspaceModeOptions.contains(raw) else {
                    throw UsageError(message: "--workspace-mode must be 'auto', 'isolated_copy' or 'git_worktree'")
                }
                options.workspaceMode = raw
            case "--development-session":
                let raw = try value(for: argument)
                guard raw.isEmpty || TaskCreatePlanner.isValidDevelopmentSession(raw) else {
                    throw UsageError(message: "--development-session must be 1-64 characters of letters, digits, '.', '_' or '-', starting with a letter or digit")
                }
                options.developmentSession = raw
            case "--maker-checker":
                options.makerChecker = true
            case "--required-approvals":
                let raw = try value(for: argument)
                guard let count = Int(raw), TaskCreateDraft.requiredApprovalsRange.contains(count) else {
                    throw UsageError(message: "--required-approvals must be an integer between 1 and 5")
                }
                options.requiredApprovals = count
            case "--expected-rev":
                options.expectedRev = try value(for: argument)
            case "--parent-goal-version":
                options.parentGoalVersion = try value(for: argument)
            case "--run-id":
                options.runID = try value(for: argument)
            case "--instruction":
                options.instruction = try value(for: argument)
            case "--instruction-file":
                options.instructionFile = try value(for: argument)
            case "--confirm":
                options.confirm = true
            case "--target-node":
                options.targetNode = try value(for: argument)
            default:
                if argument.hasPrefix("-") {
                    throw UsageError(message: "unknown option: \(argument)")
                }
                if !sawCommand {
                    options.command = argument
                    sawCommand = true
                } else {
                    options.positionals.append(argument)
                }
            }
            index += 1
        }
        // Harness selection is explicit for task creation: fail fast with a
        // usage error instead of reaching the network/identity path.
        if options.command == "create" {
            let harness = options.harness?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            guard !harness.isEmpty else {
                throw UsageError(message: "create requires --harness codex|claude; no default harness is applied")
            }
            guard TaskCreateDraft.harnessOptions.contains(harness) else {
                throw UsageError(message: "--harness must be 'codex' or 'claude'")
            }
        }
        return options
    }

    static func printUsage(to handle: FileHandle) {
        let text = """
        NodeClientCheck \(version) — headless diagnostics for the native iOS client core

        Usage:
          NodeClientCheck [global options] <command> [args]

        Commands:
          identity                         GET /identity through the web client/edge
          health                           GET /api/v1/health
          nodes                            GET /api/v1/projects/{project}/nodes
          projects                         GET /api/v1/projects (accessible project registry)
          list [--limit N]                 Task list with pending-approval enrichment
          show <taskId>                    Task detail, approvals, latest control + guidance
          approval <approvalId>            Read one approval
          create [options]                 Create a task (P2)
          decide <approvalId> <choice> [--reason TEXT]
                                           Decide a CORRECTION/FINAL approval (A3)
          revise-goal <taskId> [--reason TEXT] [--expected-rev REV]
                      [--parent-goal-version V] [--goal-file PATH]
                                           Revise the goal (P3; HOLDING/WAITING_DECISION)
          control <taskId> <KIND> [--reason TEXT] [--instruction TEXT]
                                           P4 control: REQUEST_STOP, CANCEL_RUN, REQUEST_REPLAN,
                                           or STEER_RUN (soft active-turn steer; needs instruction)
          retry-control <taskId> <REQUEST_STOP|CANCEL_RUN> [--reason TEXT]
                                           P4 STOPPING retry after a degraded control receipt
          steer <taskId> --instruction TEXT | --instruction-file PATH
                                           P4 STEER_RUN soft active-turn steer (also
                                           control <taskId> STEER_RUN --instruction ...)
          takeover <taskId> --reason TEXT --confirm [--target-node NODE]
                                           P6 explicit takeover (same-node fork by default;
                                           --target-node selects cross-node bundle relay)
          handoff <taskId>                 Q1 run handoff summary (prior-run advisory)
          manifests <taskId> [--run-id ID] [--limit N]
                                           Read Q6 context-manifest audit summaries
          probe                            health + nodes + task list (default)

        Global options:
          --base-url URL      Web client (dev) or Caddy edge (trusted) origin (default: http://127.0.0.1:8081)
          --mode dev|trusted  Identity mode (default: dev)
          --actor ACTOR       Dev-mode X-Actor value (default: actor:U7)
          --project ID        Project id (default: P9)
          --login-path PATH   Login/identity path (default: /identity)
          --node ID           Create: node id (default: N3)
          --harness NAME      Create: codex|claude (required; no default)
          --task-mode NAME    Create: task mode (default: MANAGED_WRITE)
          --capability REF    Create: capability ref (default: K1)
          --sop REF           Create: sopRef (default: timeline-change@1)
          --client-task-id ID Create: explicit clientTaskId (default: generated)
          --goal-file PATH    Create/revise-goal: read goal JSON from a file
          --delivery-type code|analysis
                              Create: execution intent (default: code; omitted on wire)
          --workspace-mode auto|isolated_copy|git_worktree
                              Create: workspace request (default: auto; omitted on wire)
          --development-session ID
                              Create: optional development session id (1-64 letters,
                              digits, '.', '_' or '-'; code delivery only)
          --maker-checker     Create: enable the maker-checker approval policy
          --required-approvals N
                              Create: positive-decision quorum 1-5 (default: 1;
                              values > 1 require --maker-checker)
          --expected-rev REV  revise-goal: override expectedTaskRev (default: loaded rev)
          --parent-goal-version V
                              revise-goal: override parentGoalVersion (default: loaded goal version)
          --run-id ID         manifests: optional run filter
          --instruction TEXT  steer: soft guidance text (trimmed 1..4000, no NUL)
          --instruction-file PATH
                              steer: read instruction text from a file
          --confirm           takeover: required explicit confirmation (no request
                              without it)
          --target-node NODE  takeover: optional cross-node target node id; omit to
                              keep the same-node workspace-fork path
          --limit N           List/manifests: 1-100 (default: 50)
          --reason TEXT       Decide/control/revise-goal: optional reason override
                              (revise-goal defaults to "native client: revise goal");
                              takeover: required 1..1000 char audit reason
          --help, -h          Show this help
          --version           Print version

        Trusted mode: the CLI is for diagnostics only. It reads the oauth2-proxy
        session cookie from the NODECLIENT_COOKIE environment variable (never from
        argv) and never prints it. The iOS app performs the real WKWebView login.

        Exit codes: 0 ok · 1 usage/configuration error · 2 request/client error

        """
        handle.write(Data(text.utf8))
    }
}
