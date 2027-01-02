package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.api.NodeClientApi
import com.agentconsistency.nodeclient.core.models.Approval
import com.agentconsistency.nodeclient.core.models.ContextManifestSummary
import com.agentconsistency.nodeclient.core.models.NodeInfo
import com.agentconsistency.nodeclient.core.models.TakeoverOutcome
import com.agentconsistency.nodeclient.core.models.TaskCommandAccepted
import com.agentconsistency.nodeclient.core.models.TaskDetail
import com.agentconsistency.nodeclient.core.models.TaskListItem

/**
 * High-level task/approval/control operations shared by the Android app and
 * the JVM tests.
 *
 * Responsibilities kept here (and unit-tested):
 * - task list enrichment with pending approvals from detail (only for
 *   WAITING_DECISION / AWAITING_ACCEPTANCE, mirroring the web client);
 * - P2 draft validation + deterministic idempotency key;
 * - A3 decision precondition checks, request building, idempotency key and
 *   server-response interpretation;
 * - P4 control planning, retry gating, idempotency keys and response mapping;
 * - P4 STEER_RUN (soft active-turn steer) validation, planning, idempotency and
 *   queued-response mapping;
 * - P6 same-node run takeover request planning, idempotency and queued outcome;
 * - P3 goal revision planning, deterministic idempotency and response mapping;
 * - Q6 context-manifest audit reads with bounded forward pagination.
 *
 * It never mutates cached state optimistically: every write is followed by a
 * caller-triggered refresh of task detail and list.
 */
class TaskQueryService(
    val api: NodeClientApi,
) {
    /**
     * Load the task list and enrich approval-phase rows with pending approvals
     * from task detail. Detail failures for a single row mark that row's
     * approvals unavailable instead of failing the whole list, except for
     * authentication failures which propagate so the app can prompt sign-in.
     */
    suspend fun loadTaskList(projectID: String? = null, limit: Int = 50): List<TaskListItem> {
        val page = api.fetchTaskList(projectID = projectID, limit = limit)
        val items = mutableListOf<TaskListItem>()
        for (summary in page.items) {
            val requiresEnrichment = summary.phaseValue?.requiresApproval == true
            if (!requiresEnrichment) {
                items += TaskListItem(summary = summary, pendingApprovals = emptyList())
                continue
            }
            try {
                val detail = api.fetchTask(summary.taskId)
                items += TaskListItem(
                    summary = summary,
                    phase = detail.phase,
                    rev = detail.rev,
                    pendingApprovals = TaskPresentation.pendingApprovals(detail.approvals),
                )
            } catch (error: ClientError) {
                if (error.isUnauthenticated) throw error
                items += TaskListItem(
                    summary = summary,
                    pendingApprovals = null,
                    approvalsUnavailableReason = error.detailedMessage,
                )
            } catch (error: Exception) {
                items += TaskListItem(
                    summary = summary,
                    pendingApprovals = null,
                    approvalsUnavailableReason = error.message ?: "Could not load approvals.",
                )
            }
        }
        return items
    }

    suspend fun loadTaskDetail(taskID: String): TaskDetail = api.fetchTask(taskID)

    suspend fun loadNodes(projectID: String? = null): List<NodeInfo> = api.fetchNodes(projectID)

    suspend fun createTask(draft: TaskCreateDraft, tools: ProjectTaskTools = ProjectTaskTools()): TaskCreated {
        val preparation = TaskCreatePlanner.prepare(draft, tools)
        val accepted = api.createTask(preparation.request, preparation.idempotencyKey, tools)
        return TaskCreated(
            accepted = accepted,
            clientTaskId = preparation.request.clientTaskId,
            idempotencyKey = preparation.idempotencyKey,
        )
    }

    /**
     * Submit an A3 decision for the loaded approval snapshot. Server-confirmed
     * outcome only; the caller must reload task detail and list afterwards.
     */
    suspend fun decide(approval: Approval, choice: String, reason: String? = null): DecisionOutcome {
        val request = ApprovalPlanner.buildRequest(approval = approval, choice = choice, reason = reason)
        val key = ApprovalPlanner.idempotencyKey(approval = approval, choice = choice)
        val response = api.decideApproval(
            approvalID = approval.approvalId,
            request = request,
            idempotencyKey = key,
        )
        return ApprovalPlanner.outcome(response = response, approval = approval)
    }

    /**
     * Submit a P3 goal revision for the loaded task snapshot. The server
     * accepts the full replacement goal and queues a new `START_RUN`; the
     * outcome never claims the next run/epoch exists until the node claims the
     * command and the task is refreshed.
     */
    suspend fun reviseGoal(task: TaskDetail, draft: GoalRevisionDraft): GoalRevisionOutcome {
        val preparation = GoalRevisionPlanner.prepare(task = task, draft = draft)
        val accepted = api.reviseGoal(
            taskID = preparation.taskId,
            request = preparation.request,
            idempotencyKey = preparation.idempotencyKey,
        )
        return GoalRevisionPlanner.outcome(accepted = accepted)
    }

    /**
     * Queue a P4 control command (or a STOPPING retry) for the loaded task
     * snapshot. Returns the queued-command outcome; never an applied/cancelled
     * result, which only a refreshed task with a node receipt can show.
     */
    suspend fun requestControl(
        task: TaskDetail,
        kind: ControlKind,
        reason: String? = null,
        retry: Boolean = false,
    ): ControlOutcome {
        val plan = ControlPlanner.plan(task = task, kind = kind, reason = reason, retry = retry)
        val response = api.requestCommand(
            taskID = task.taskId,
            request = plan.request,
            idempotencyKey = plan.idempotencyKey,
        )
        return ControlPlanner.outcome(response = response, kind = kind, task = task)
    }

    /**
     * Queue one explicit retry of the project apply for an accepted DONE run.
     * The command is lease-less and record-only; HTTP 202 only queues it. The
     * caller refreshes the task and reads the separate outputApply projection
     * for the final result.
     */
    suspend fun retryOutputApply(task: TaskDetail): TaskCommandAccepted {
        val plan = OutputApplyRetryPlanner.prepare(task)
        return api.requestCommand(
            taskID = task.taskId,
            request = plan.request,
            idempotencyKey = plan.idempotencyKey,
        )
    }

    /**
     * Queue a P4 `STEER_RUN` (soft active-turn steer) for the loaded task
     * snapshot. The instruction is trimmed and validated locally (1..4000
     * chars, no NUL); a deterministic idempotency key covers the snapshot,
     * latest command and exact payload. Returns the queued outcome only —
     * delivery is shown solely from a refreshed `latestControlCommand` after
     * a node `APPLIED` receipt. The caller keeps the instruction for retry on
     * failure and clears it only after a server-accepted 202.
     */
    suspend fun requestSteer(
        task: TaskDetail,
        instruction: String?,
        reason: String? = null,
    ): SteerOutcome {
        val plan = SteerPlanner.prepare(task = task, rawInstruction = instruction, reason = reason)
        val response = api.requestCommand(
            taskID = plan.taskId,
            request = plan.request,
            idempotencyKey = plan.idempotencyKey,
        )
        return SteerPlanner.outcome(accepted = response, task = task)
    }

    /**
     * Queue a P6 run takeover in a safe/idle phase (F25).
     *
     * `targetNodeId` empty/null (or equal to the current run node) is
     * same-node; a different target is cross-node bundle relay. The reason is
     * trimmed/validated locally (1..1000, no NUL); the request body and
     * deterministic idempotency key cover the snapshot, reason, latest command
     * and (for cross-node) the target node. Returns the queued 202 outcome
     * only — never completion; Q1 `latestTakeover` progress and the refreshed
     * task/handoff are authoritative.
     */
    suspend fun requestTakeover(
        task: TaskDetail,
        reason: String?,
        targetNodeId: String? = null,
        targetNode: NodeInfo? = null,
    ): TakeoverOutcome {
        val plan = TakeoverPlanner.prepare(
            task = task,
            rawReason = reason,
            targetNodeId = targetNodeId,
            targetNode = targetNode,
        )
        val response = api.requestTakeover(
            taskID = plan.taskId,
            request = plan.request,
            idempotencyKey = plan.idempotencyKey,
        )
        return TakeoverPlanner.outcome(
            accepted = response,
            task = task,
            sourceNodeIdHint = plan.sourceNodeId,
        )
    }

    /**
     * Read a bounded batch of Q6 context-manifest audit summaries.
     *
     * Q6 returns insertion order (oldest first) with forward opaque cursors.
     * This method fetches up to [maxPages] pages (each up to [limit] records)
     * starting at [afterCursor], so one refresh/load-more never walks the whole
     * audit trail. A non-advancing or repeated cursor while `hasMore` is true
     * stops the batch and marks it `cursorStuck` instead of looping or
     * duplicating records.
     */
    suspend fun loadContextManifests(
        taskID: String,
        runID: String? = null,
        limit: Int = ContextAudit.DEFAULT_LIMIT,
        maxPages: Int = ContextAudit.MAX_PAGES_PER_BATCH,
        afterCursor: String? = null,
    ): ContextManifestBatch {
        if (limit !in 1..NodeClientApi.MAX_CONTEXT_MANIFEST_LIMIT) {
            throw ClientError.invalidRequest(
                "Context manifest limit must be between 1 and ${NodeClientApi.MAX_CONTEXT_MANIFEST_LIMIT}.",
            )
        }
        if (maxPages < 1) {
            throw ClientError.invalidRequest("Context manifest page cap must be at least 1.")
        }
        val items = mutableListOf<ContextManifestSummary>()
        val seenCursors = mutableSetOf<String>()
        var cursor = afterCursor?.trim().orEmpty()
        if (cursor.isNotEmpty()) seenCursors += cursor
        var pages = 0
        var nextCursor = cursor
        var hasMore = false
        var cursorStuck = false

        while (pages < maxPages) {
            val requestCursor = cursor
            val page = api.fetchContextManifests(
                taskID = taskID,
                runID = runID,
                limit = limit,
                afterCursor = requestCursor.takeIf { it.isNotEmpty() },
            )
            val pageItems = page.items
            val pageNextCursor = page.nextCursor.trim()
            val pageHasMore = page.hasMore
            val nonAdvancing = pageHasMore && (pageNextCursor.isEmpty() || pageNextCursor in seenCursors)
            if (nonAdvancing) {
                cursorStuck = true
                hasMore = true
                nextCursor = pageNextCursor
                // The first page's items are real; a repeated-cursor page would duplicate them.
                if (requestCursor.isEmpty()) {
                    items += pageItems
                    pages += 1
                }
                break
            }
            items += pageItems
            pages += 1
            nextCursor = pageNextCursor
            hasMore = pageHasMore
            if (!hasMore) break
            seenCursors += nextCursor
            cursor = nextCursor
        }

        return ContextManifestBatch(
            items = items,
            pages = pages,
            nextCursor = nextCursor,
            hasMore = hasMore,
            cursorStuck = cursorStuck,
        )
    }
}
