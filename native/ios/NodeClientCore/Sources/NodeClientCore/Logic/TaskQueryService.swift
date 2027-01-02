import Foundation

public struct TaskCreated: Equatable, Sendable {
    public let accepted: TaskAccepted
    public let clientTaskId: String
    public let idempotencyKey: String

    public init(accepted: TaskAccepted, clientTaskId: String, idempotencyKey: String) {
        self.accepted = accepted
        self.clientTaskId = clientTaskId
        self.idempotencyKey = idempotencyKey
    }
}

/// High-level task/approval operations shared by the iOS app, the macOS target
/// and `NodeClientCheck`.
///
/// Responsibilities kept here (and unit-tested):
/// - task list enrichment with pending approvals from detail (only for
///   WAITING_DECISION / AWAITING_ACCEPTANCE, mirroring the web client);
/// - P2 draft validation + deterministic idempotency key;
/// - A3 decision precondition checks, request building, idempotency key and
///   server-response interpretation;
/// - P3 goal revision planning/outcome, P4 hard-control planning/outcome
///   (including STOPPING retry), P4 soft STEER_RUN planning/outcome, and Q6
///   context-manifest audit reads.
///
/// It never mutates cached state optimistically: every write is followed by a
/// caller-triggered refresh of task detail and list.
public struct TaskQueryService: Sendable {
    public let api: NodeClientAPI

    public init(api: NodeClientAPI) {
        self.api = api
    }

    /// Load the task list and enrich approval-phase rows with pending approvals
    /// from task detail. Detail failures for a single row mark that row's
    /// approvals unavailable instead of failing the whole list, except for
    /// authentication failures which propagate so the app can prompt sign-in.
    public func loadTaskList(projectID: String? = nil, limit: Int = 50) async throws -> [TaskListItem] {
        let page = try await api.fetchTaskList(projectID: projectID, limit: limit)
        var items: [TaskListItem] = []
        items.reserveCapacity(page.items.count)

        for summary in page.items {
            let requiresEnrichment = TaskPhase(rawValue: summary.phase)?.requiresApproval ?? false
            guard requiresEnrichment else {
                items.append(TaskListItem(summary: summary, pendingApprovals: []))
                continue
            }
            do {
                let detail = try await api.fetchTask(taskID: summary.taskId)
                let pending = TaskPresentation.pendingApprovals(in: detail.approvals)
                items.append(
                    TaskListItem(
                        summary: summary,
                        phase: detail.phase,
                        rev: detail.rev,
                        pendingApprovals: pending
                    )
                )
            } catch let error as ClientError where error.isUnauthenticated {
                throw error
            } catch let error as ClientError {
                items.append(
                    TaskListItem(
                        summary: summary,
                        pendingApprovals: nil,
                        approvalsUnavailableReason: error.userFacingMessage
                    )
                )
            } catch {
                items.append(
                    TaskListItem(
                        summary: summary,
                        pendingApprovals: nil,
                        approvalsUnavailableReason: error.localizedDescription
                    )
                )
            }
        }
        return items
    }

    public func loadTaskDetail(taskID: String) async throws -> TaskDetail {
        try await api.fetchTask(taskID: taskID)
    }

    public func createTask(_ draft: TaskCreateDraft) async throws -> TaskCreated {
        let preparation = try TaskCreatePlanner.prepare(draft)
        let accepted = try await api.createTask(
            preparation.request,
            idempotencyKey: preparation.idempotencyKey,
            tool: draft.executionTool
        )
        return TaskCreated(
            accepted: accepted,
            clientTaskId: preparation.request.clientTaskId,
            idempotencyKey: preparation.idempotencyKey
        )
    }

    /// Submit an A3 decision for the loaded approval snapshot. Server-confirmed
    /// outcome only; the caller must reload task detail and list afterwards.
    public func decide(approval: Approval, choice: String, reason: String? = nil) async throws -> DecisionOutcome {
        let request = try ApprovalPlanner.buildRequest(approval: approval, choice: choice, reason: reason)
        let key = ApprovalPlanner.idempotencyKey(approval: approval, choice: choice)
        let response = try await api.decideApproval(
            approvalID: approval.approvalId,
            request: request,
            idempotencyKey: key
        )
        return ApprovalPlanner.outcome(for: response, approval: approval)
    }

    /// Submit a P3 goal revision for the loaded task snapshot. Server-confirmed
    /// outcome only; the caller must reload task detail, list and Q6 audit
    /// records afterwards.
    public func reviseGoal(task: TaskDetail, draft: GoalRevisionDraft) async throws -> GoalRevisionOutcome {
        let preparation = try GoalRevisionPlanner.prepare(task: task, draft: draft)
        let accepted = try await api.reviseGoal(
            taskID: preparation.taskID,
            request: preparation.request,
            idempotencyKey: preparation.idempotencyKey
        )
        return GoalRevisionPlanner.outcome(for: accepted, taskID: preparation.taskID)
    }

    /// Submit a P4 control command (normal or STOPPING retry) for the loaded
    /// task snapshot. HTTP 202 is not cancellation: the caller must reload task
    /// detail/list before showing the authoritative phase and control state.
    public func sendControl(
        task: TaskDetail,
        kind: String,
        retry: Bool,
        reason: String? = nil
    ) async throws -> TaskControlOutcome {
        let preparation = try TaskControlPlanner.prepare(task: task, kind: kind, retry: retry, reason: reason)
        let accepted = try await api.requestCommand(
            taskID: task.taskId,
            request: preparation.request,
            idempotencyKey: preparation.idempotencyKey
        )
        return TaskControlPlanner.outcome(
            for: accepted,
            originalTask: task,
            kind: preparation.kind,
            retry: preparation.retry,
            previousControl: preparation.previousControl
        )
    }

    /// Queue one explicit retry of the project apply for an accepted DONE run.
    /// The command is lease-less and record-only; HTTP 202 only queues it.
    /// Reload task detail and read the separate outputApply projection.
    public func retryOutputApply(task: TaskDetail) async throws -> TaskCommandAccepted {
        let plan = try OutputApplyRetryPlanner.prepare(task: task)
        return try await api.requestCommand(
            taskID: task.taskId,
            request: plan.request,
            idempotencyKey: plan.idempotencyKey
        )
    }

    /// Submit a soft active-turn `STEER_RUN` for the loaded task snapshot.
    /// Server-confirmed 202 only (queued, not delivered); the caller must
    /// reload task detail/list before showing the node receipt or steering
    /// availability.
    public func sendSteer(
        task: TaskDetail,
        instruction: String,
        reason: String? = nil
    ) async throws -> SteerOutcome {
        let preparation = try SteerPlanner.prepare(task: task, instruction: instruction, reason: reason)
        let accepted = try await api.requestCommand(
            taskID: task.taskId,
            request: preparation.request,
            idempotencyKey: preparation.idempotencyKey
        )
        return SteerPlanner.outcome(for: accepted, instruction: preparation.instruction, originalTask: task)
    }

    /// Submit an explicit P6 run takeover (same-node fork, or cross-node when
    /// `targetNodeID` is a different online project node). Server-confirmed
    /// 202 only (queued, not complete): the caller must reload task detail/list,
    /// show queued/progress wording, and rely on the run handoff card once the
    /// new run is claimed. An explicit confirmation flag is required by the
    /// planner; `targetNode` provides directory status for the adaptive
    /// confirmation text when known.
    public func sendTakeover(
        task: TaskDetail,
        reason: String,
        confirmed: Bool,
        targetNodeID: String? = nil,
        targetNode: TakeoverTargetNode? = nil
    ) async throws -> TakeoverOutcome {
        let preparation = try TakeoverPlanner.prepare(
            task: task,
            reason: reason,
            confirmed: confirmed,
            targetNodeID: targetNodeID,
            targetNode: targetNode
        )
        let accepted = try await api.requestTakeover(
            taskID: preparation.taskID,
            request: preparation.request,
            idempotencyKey: preparation.idempotencyKey
        )
        return TakeoverPlanner.outcome(
            for: accepted,
            reason: preparation.reason,
            sourceNodeID: preparation.sourceNodeID
        )
    }

    /// Read Q6 context-manifest audit records (summaries are derived by
    /// `ContextAudit`; raw manifest contents are never displayed by the app).
    ///
    /// Q6 returns insertion order (oldest first) and supports forward cursors.
    /// The client follows pages so the newest-first summary list is complete;
    /// pagination is bounded by `maxPages` (default 50 × 100 = 5000 records).
    /// When the cap is hit, `hasMore` is true and the UI shows a truncation
    /// warning instead of pretending it has the newest records.
    public func loadContextManifests(
        taskID: String,
        runID: String? = nil,
        limit: Int = ContextAudit.defaultLimit,
        maxPages: Int = 50
    ) async throws -> ContextManifestPage {
        guard maxPages >= 1 else {
            throw ClientError(kind: .invalidRequest, message: "Context manifest page cap must be at least 1.")
        }
        var records: [ContextManifestRecord] = []
        var cursor: String?
        var pages = 0
        var nextCursor = ""
        var truncated = false
        while true {
            let page = try await api.fetchContextManifests(
                taskID: taskID,
                runID: runID,
                limit: limit,
                afterCursor: cursor
            )
            records.append(contentsOf: page.items)
            pages += 1
            nextCursor = page.nextCursor
            guard page.hasMore else { break }
            guard pages < maxPages else {
                truncated = true
                break
            }
            guard !page.nextCursor.isEmpty, page.nextCursor != cursor else {
                truncated = true
                break
            }
            cursor = page.nextCursor
        }
        return ContextManifestPage(items: records, nextCursor: nextCursor, hasMore: truncated)
    }
}
