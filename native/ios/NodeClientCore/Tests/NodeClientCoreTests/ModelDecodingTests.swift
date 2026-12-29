import Foundation
import XCTest
@testable import NodeClientCore

final class TaskModelDecodingTests: XCTestCase {
    private let decoder = JSONDecoder()

    func testDecodesTaskListPageAndFlexibleRevisions() throws {
        let json = """
        {
          "items": [
            {"taskId":"task-2","projectId":"P9","creator":"actor:U7","clientTaskId":"ios-task-2","goalVersion":2,"phase":"WAITING_DECISION","rev":5,"currentRunId":"run-2","createdAt":"2026-12-23T04:00:00Z","updatedAt":"2026-12-23T04:01:00Z","extra":"ignored"},
            {"taskId":"task-1","projectId":"P9","creator":"actor:U7","clientTaskId":"ios-task-1","goalVersion":"1","phase":"QUEUED","rev":"1"}
          ],
          "nextCursor": 12,
          "hasMore": true,
          "extra": true
        }
        """
        let page = try decoder.decode(TaskListPage.self, from: Data(json.utf8))
        XCTAssertEqual(page.items.map(\.taskId), ["task-2", "task-1"])
        XCTAssertEqual(page.items[0].goalVersion, "2")
        XCTAssertEqual(page.items[0].rev, "5")
        XCTAssertEqual(page.items[0].clientTaskId, "ios-task-2")
        XCTAssertEqual(page.items[1].rev, "1")
        XCTAssertEqual(page.nextCursor, "12")
        XCTAssertTrue(page.hasMore)
        XCTAssertEqual(page.items[0].phaseValue, .waitingDecision)
        XCTAssertNil(page.items[1].currentRunId)
    }

    func testRejectsTaskListMissingItems() {
        XCTAssertThrowsError(try decoder.decode(TaskListPage.self, from: Data(#"{"nextCursor":"0","hasMore":false}"#.utf8)))
        XCTAssertThrowsError(try decoder.decode(TaskListPage.self, from: Data("not-json".utf8)))
    }

    func testDecodesApprovalProjectionTolerantly() throws {
        let json = """
        {
          "approvalId": "approval-7",
          "taskId": "task-1",
          "runId": "run-1",
          "kind": "CORRECTION",
          "state": "PENDING",
          "approvalRev": "2",
          "taskRev": "5",
          "boundDigest": "sha256:digest",
          "expiresAt": "2026-12-23T10:15:00Z",
          "choices": ["CORRECT", "REPLAN", "REQUEST_REVISION", "CANCEL"],
          "boundFacts": {"taskId":"task-1","runId":"run-1","nodeId":"N3","epoch":"1","goalVersion":"1","workspaceRev":"W0","allowedChoiceSet":["CORRECT","CANCEL"],"expiresAt":"2026-12-23T10:15:00Z"},
          "decisionRef": "D1",
          "actor": null,
          "choice": null,
          "remainingSeconds": 300,
          "executable": true,
          "unknownField": {"nested": true}
        }
        """
        let approval = try decoder.decode(Approval.self, from: Data(json.utf8))
        XCTAssertEqual(approval.approvalId, "approval-7")
        XCTAssertEqual(approval.kindValue, .correction)
        XCTAssertTrue(approval.isPending)
        XCTAssertTrue(approval.isExecutable)
        XCTAssertEqual(approval.remainingSeconds, 300)
        XCTAssertEqual(approval.choices.count, 4)
        XCTAssertEqual(approval.boundFacts?["nodeId"], .string("N3"))
        XCTAssertEqual(approval.boundFacts?["allowedChoiceSet"]?.arrayValue?.count, 2)
        XCTAssertNotNil(approval.expiresAtDate)
        XCTAssertNil(approval.actor)
        XCTAssertNil(approval.choice)
    }

    func testApprovalDefaultsAndPendingStates() throws {
        let minimal = """
        {"approvalId":"a1","kind":"FINAL","state":"PENDING","approvalRev":"1","taskRev":"9","boundDigest":"d","expiresAt":"2026-12-23T10:00:00Z","choices":["ACCEPT","RETURN"]}
        """
        let approval = try decoder.decode(Approval.self, from: Data(minimal.utf8))
        XCTAssertEqual(approval.kindValue, .final)
        XCTAssertNil(approval.executable)
        XCTAssertFalse(approval.isExecutable, "without an explicit executable=true the approval is not actionable")
        XCTAssertTrue(approval.isPending)
        XCTAssertEqual(approval.boundFacts, nil)

        let expired = Approval(
            approvalId: "a2", kind: "CORRECTION", state: "EXPIRED", approvalRev: "1", taskRev: "2",
            boundDigest: "d", expiresAt: "2026-12-23T10:00:00Z", choices: [], executable: false
        )
        XCTAssertFalse(expired.isPending)
        XCTAssertFalse(expired.isExecutable)

        XCTAssertThrowsError(try decoder.decode(Approval.self, from: Data(#"{"approvalId":"a"}"#.utf8)))
    }

    func testDecodesTaskDetailWithGoalApprovalsAndLatestControl() throws {
        let json = """
        {
          "taskId": "task-9",
          "projectId": "P9",
          "creator": "actor:U7",
          "clientTaskId": "ios-task-9",
          "goalVersion": "2",
          "phase": "STOPPING",
          "rev": 8,
          "currentRunId": "run-9",
          "currentRunEpoch": 2,
          "latestControlCommand": {
            "commandId": "cmd-9",
            "kind": "CANCEL_RUN",
            "status": "UNSUPPORTED",
            "runId": "run-9",
            "epoch": "2",
            "expectedPhase": "STOPPING",
            "targetNodeId": "N3",
            "claimedBy": "N3",
            "nativeReceipt": {
              "receiptSeq": "1",
              "status": "UNSUPPORTED",
              "nativeRef": null,
              "observedAt": "2026-12-23T04:00:00Z",
              "reason": "native turn cancellation is not supported"
            },
            "createdAt": "2026-12-23T04:00:00Z",
            "updatedAt": "2026-12-23T04:00:01Z"
          },
          "goal": {
            "instructionRef": "Do the thing",
            "allow": [{"clauseId":"C1","sourceRef":"s","subject":"DEVELOPMENT","polarity":"ALLOW","objectRef":"path:a","action":"write"}],
            "deny": [],
            "acceptanceRefs": ["AC01"],
            "sourceRefs": [{"ref":"user-message:1","locator":"p1"}],
            "digest": "sha256:goal"
          },
          "approvals": [
            {"approvalId":"approval-1","taskId":"task-9","runId":"run-9","kind":"CORRECTION","state":"DECIDED","approvalRev":"2","taskRev":"7","boundDigest":"d","expiresAt":"2026-12-23T05:00:00Z","choices":["CORRECT","CANCEL"],"executable":false,"choice":"CANCEL","remainingSeconds":0},
            {"approvalId":"approval-2","taskId":"task-9","runId":"run-9","kind":"FINAL","state":"PENDING","approvalRev":"1","taskRev":"8","boundDigest":"d2","expiresAt":"2026-12-23T05:00:00Z","choices":["ACCEPT","RETURN"],"executable":false,"remainingSeconds":10}
          ],
          "steps": [],
          "risks": [],
          "evidenceSummary": {}
        }
        """
        let detail = try decoder.decode(TaskDetail.self, from: Data(json.utf8))
        XCTAssertEqual(detail.taskId, "task-9")
        XCTAssertEqual(detail.rev, "8")
        XCTAssertEqual(detail.currentRunEpoch, "2")
        XCTAssertEqual(detail.phaseValue, .stopping)
        XCTAssertEqual(detail.approvals.count, 2)
        XCTAssertEqual(detail.approvals[0].choice, "CANCEL")
        let control = try XCTUnwrap(detail.latestControlCommand)
        XCTAssertEqual(control.commandId, "cmd-9")
        XCTAssertEqual(control.status, "UNSUPPORTED")
        XCTAssertEqual(control.nativeReceipt?.reason, "native turn cancellation is not supported")
        XCTAssertNil(control.nativeReceipt?.nativeRef)
        XCTAssertEqual(detail.goal?.instructionRef, "Do the thing")
        XCTAssertEqual(detail.goal?.sourceRefs.first?.locator, "p1")
        XCTAssertEqual(detail.goal?.digest, "sha256:goal")
    }

    func testTaskDetailDefaultsForMissingOptionalCollections() throws {
        let json = #"{"taskId":"t1","projectId":"P9","goalVersion":"1","phase":"QUEUED","rev":"1"}"#
        let detail = try decoder.decode(TaskDetail.self, from: Data(json.utf8))
        XCTAssertEqual(detail.approvals, [])
        XCTAssertNil(detail.goal)
        XCTAssertNil(detail.latestControlCommand)
        XCTAssertNil(detail.currentRunId)
        XCTAssertEqual(detail.creator, "")
        XCTAssertEqual(detail.clientTaskId, "")
    }

    func testTaskDetailControlWithNullFields() throws {
        let json = """
        {"taskId":"t1","projectId":"P9","goalVersion":"1","phase":"WAITING_DECISION","rev":"4","latestControlCommand":{"commandId":"c1","kind":"REQUEST_REPLAN","status":"PENDING","runId":null,"epoch":null,"expectedPhase":"WAITING_DECISION","targetNodeId":null,"claimedBy":null,"nativeReceipt":null,"createdAt":"2026-12-23T04:00:00Z","updatedAt":"2026-12-23T04:00:00Z"}}
        """
        let detail = try decoder.decode(TaskDetail.self, from: Data(json.utf8))
        let control = try XCTUnwrap(detail.latestControlCommand)
        XCTAssertEqual(control.kind, "REQUEST_REPLAN")
        XCTAssertNil(control.runId)
        XCTAssertNil(control.epoch)
        XCTAssertNil(control.nativeReceipt)
    }

    func testTaskDetailDecodesExecutionMetadataTolerantly() throws {
        let json = """
        {
          "taskId": "task-exec",
          "projectId": "P9",
          "goalVersion": "1",
          "phase": "RUNNING",
          "rev": "2",
          "deliveryType": "analysis",
          "workspaceMode": "isolated_copy",
          "developmentSession": "sess-abc123",
          "unknownExecutionField": {"ignored": true}
        }
        """
        let detail = try decoder.decode(TaskDetail.self, from: Data(json.utf8))
        XCTAssertEqual(detail.deliveryType, "analysis")
        XCTAssertEqual(detail.workspaceMode, "isolated_copy")
        XCTAssertEqual(detail.developmentSession, "sess-abc123")

        let nulls = """
        {"taskId":"t-null","projectId":"P9","goalVersion":"1","phase":"QUEUED","rev":"1","deliveryType":null,"workspaceMode":null,"developmentSession":null}
        """
        let nullDetail = try decoder.decode(TaskDetail.self, from: Data(nulls.utf8))
        XCTAssertNil(nullDetail.deliveryType)
        XCTAssertNil(nullDetail.workspaceMode)
        XCTAssertNil(nullDetail.developmentSession)

        let legacy = try decoder.decode(
            TaskDetail.self,
            from: Data(#"{"taskId":"t-legacy","projectId":"P9","goalVersion":"1","phase":"QUEUED","rev":"1"}"#.utf8)
        )
        XCTAssertNil(legacy.deliveryType)
        XCTAssertNil(legacy.workspaceMode)
        XCTAssertNil(legacy.developmentSession)
    }

    func testTaskAcceptedDecodesDevelopmentSessionTolerantly() throws {
        let withSession = try decoder.decode(
            TaskAccepted.self,
            from: Data(#"{"taskId":"task-1","goalVersion":"1","taskRev":2,"phase":"QUEUED","commandId":"cmd-1","developmentSession":"sess-abc123"}"#.utf8)
        )
        XCTAssertEqual(withSession.developmentSession, "sess-abc123")
        XCTAssertEqual(withSession.taskRev, "2")
        XCTAssertEqual(withSession.commandId, "cmd-1")

        let legacy = try decoder.decode(
            TaskAccepted.self,
            from: Data(#"{"taskId":"task-2","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-2"}"#.utf8)
        )
        XCTAssertNil(legacy.developmentSession)

        let explicitNull = try decoder.decode(
            TaskAccepted.self,
            from: Data(#"{"taskId":"task-3","goalVersion":"1","taskRev":"1","phase":"QUEUED","commandId":"cmd-3","developmentSession":null,"extra":true}"#.utf8)
        )
        XCTAssertNil(explicitNull.developmentSession)
    }

    func testDecodesCreateAcceptedDecisionAndNodePayloads() throws {
        let accepted = try decoder.decode(
            TaskAccepted.self,
            from: Data(#"{"taskId":"task-1","goalVersion":"1","taskRev":2,"phase":"QUEUED","commandId":"cmd-1"}"#.utf8)
        )
        XCTAssertEqual(accepted.taskRev, "2")
        XCTAssertEqual(accepted.commandId, "cmd-1")

        let decision = try decoder.decode(
            ApprovalDecisionResponse.self,
            from: Data(#"{"decisionId":"a1:decision:1","approvalId":"a1","taskId":"task-1","choice":"CORRECT","taskRev":4,"taskPhase":"CORRECTING","approvalRev":2,"approvalState":"DECIDED","commandId":"cmd-2"}"#.utf8)
        )
        XCTAssertEqual(decision.decisionId, "a1:decision:1")
        XCTAssertEqual(decision.taskPhase, "CORRECTING")
        XCTAssertEqual(decision.taskRev, "4")
        XCTAssertEqual(decision.approvalRev, "2")
        XCTAssertEqual(decision.commandId, "cmd-2")

        let nodes = try decoder.decode(
            NodeDirectoryPage.self,
            from: Data(#"{"nodes":[{"nodeId":"N3","capabilityRef":"K1","lastSeen":"2026-12-23T04:00:00Z","availableActions":["write","read"],"environment":{"harness":"codex","deviceVersion":"node-2.0"}}]}"#.utf8)
        )
        XCTAssertEqual(nodes.nodes.first?.nodeId, "N3")
        XCTAssertEqual(nodes.nodes.first?.reportedHarness, "codex")
        XCTAssertEqual(nodes.nodes.first?.availableActions, ["write", "read"])

        let health = try decoder.decode(HealthResponse.self, from: Data(#"{"status":"ok","extra":1}"#.utf8))
        XCTAssertTrue(health.isHealthy)
        let degraded = try decoder.decode(HealthResponse.self, from: Data(#"{"status":"degraded"}"#.utf8))
        XCTAssertFalse(degraded.isHealthy)
    }

    func testTaskListItemComputedPendingFields() {
        let pending = [
            makeApproval(id: "a-final", kind: "FINAL", choices: ["ACCEPT", "RETURN"], executable: false, remainingSeconds: 300, taskRev: "3"),
            makeApproval(id: "a-corr", kind: "CORRECTION", executable: true, remainingSeconds: 600, taskRev: "3"),
            makeApproval(id: "a-done", kind: "CORRECTION", state: "DECIDED", executable: false, taskRev: "3"),
        ]
        let item = TaskListItem(
            summary: makeTaskSummary(phase: "WAITING_DECISION", rev: "2"),
            phase: "WAITING_DECISION",
            rev: "3",
            pendingApprovals: TaskPresentation.pendingApprovals(in: pending)
        )
        XCTAssertEqual(item.pendingApprovalCount, 2)
        XCTAssertEqual(item.pendingApprovalKinds, ["CORRECTION", "FINAL"])
        XCTAssertTrue(item.hasActionableApproval)
        XCTAssertEqual(item.phase, "WAITING_DECISION")
        XCTAssertEqual(item.rev, "3")

        let unavailable = TaskListItem(summary: makeTaskSummary(), pendingApprovals: nil, approvalsUnavailableReason: "HTTP 500")
        XCTAssertNil(unavailable.pendingApprovalCount)
        XCTAssertEqual(unavailable.pendingApprovalKinds, [])
        XCTAssertFalse(unavailable.hasActionableApproval)
    }

    // MARK: - P3 / P4 / Q6 models

    func testDecodesGoalRevisionAcceptedAndTaskCommandAcceptedTolerantly() throws {
        let revisionJSON = """
        {"taskId":"task-9","goalVersion":3,"previousGoalVersion":"2","phase":"QUEUED","taskRev":"7","commandId":"cmd-start-2","extra":true}
        """
        let revision = try decoder.decode(GoalRevisionAccepted.self, from: Data(revisionJSON.utf8))
        XCTAssertEqual(revision.taskId, "task-9")
        XCTAssertEqual(revision.goalVersion, "3")
        XCTAssertEqual(revision.previousGoalVersion, "2")
        XCTAssertEqual(revision.phase, "QUEUED")
        XCTAssertEqual(revision.taskRev, "7")
        XCTAssertEqual(revision.commandId, "cmd-start-2")

        let minimalRevision = try decoder.decode(
            GoalRevisionAccepted.self,
            from: Data(#"{"taskId":"t","goalVersion":"2","phase":"QUEUED","taskRev":4,"commandId":"c"}"#.utf8)
        )
        XCTAssertEqual(minimalRevision.goalVersion, "2")
        XCTAssertEqual(minimalRevision.taskRev, "4")
        XCTAssertNil(minimalRevision.previousGoalVersion)

        let acceptedJSON = """
        {"taskId":"task-9","commandId":"cmd-1","kind":"REQUEST_STOP","status":"PENDING","phase":"STOPPING","taskRev":8,"commandUrl":"/v1/commands/cmd-1","extra":true}
        """
        let accepted = try decoder.decode(TaskCommandAccepted.self, from: Data(acceptedJSON.utf8))
        XCTAssertEqual(accepted.commandId, "cmd-1")
        XCTAssertEqual(accepted.kind, "REQUEST_STOP")
        XCTAssertEqual(accepted.status, "PENDING")
        XCTAssertEqual(accepted.phase, "STOPPING")
        XCTAssertEqual(accepted.taskRev, "8")
        XCTAssertEqual(accepted.commandUrl, "/v1/commands/cmd-1")

        let noStatus = try decoder.decode(
            TaskCommandAccepted.self,
            from: Data(#"{"taskId":"t","commandId":"c","kind":"CANCEL_RUN","phase":"STOPPING","taskRev":"9"}"#.utf8)
        )
        XCTAssertEqual(noStatus.status, "PENDING")
        XCTAssertNil(noStatus.commandUrl)
    }

    func testDecodesContextManifestPageAndAuditSummaryFields() throws {
        let json = """
        {
          "items": [
            {
              "manifestId": "manifest-1",
              "taskId": "task-1",
              "runId": "run-1",
              "commandId": "cmd-1",
              "goalVersion": "1",
              "p0Digest": "sha256:p0",
              "manifestDigest": "sha256:manifest-one",
              "createdAt": "2026-12-23T04:00:00Z",
              "manifest": {
                "goalVersion": "1",
                "planRef": "S1",
                "p0Digest": "sha256:p0",
                "includedEvidence": [
                  {"kind": "GOAL", "ref": "goal:web/index.html", "digest": "sha256:goal"},
                  {"kind": "CONSTRAINT", "ref": "constraint:allow", "digest": "sha256:constraint"}
                ],
                "omittedEntries": [{"ref": "history:1", "reason": "BUDGET"}],
                "summarySources": [{"ref": "summary:1", "digest": "sha256:summary"}],
                "renderer": {"name": "context-renderer", "version": "1.0.0"},
                "tokenEstimate": {"method": "heuristic", "value": 321},
                "createdAt": "2026-12-23T03:59:59Z",
                "ignoredExtra": true
              },
              "extra": true
            },
            {
              "manifestId": "manifest-2",
              "taskId": "task-1",
              "runId": "run-2",
              "commandId": null,
              "goalVersion": 2,
              "p0Digest": "sha256:p0-two",
              "manifestDigest": "sha256:manifest-two",
              "createdAt": "2026-12-23T04:05:00Z",
              "manifest": {
                "goalVersion": "2",
                "planRef": "S2",
                "p0Digest": "sha256:p0-two",
                "includedEvidence": [{"kind": "GOAL", "ref": "goal:v2"}],
                "omittedEntries": [],
                "summarySources": [],
                "renderer": {"name": "context-renderer", "version": "1.0.0"},
                "tokenEstimate": {"method": "heuristic", "value": "640"}
              }
            }
          ],
          "nextCursor": "2",
          "hasMore": false
        }
        """
        let page = try decoder.decode(ContextManifestPage.self, from: Data(json.utf8))
        XCTAssertEqual(page.items.map(\.manifestId), ["manifest-1", "manifest-2"])
        XCTAssertEqual(page.nextCursor, "2")
        XCTAssertFalse(page.hasMore)

        let first = page.items[0]
        XCTAssertEqual(first.taskId, "task-1")
        XCTAssertEqual(first.runId, "run-1")
        XCTAssertEqual(first.commandId, "cmd-1")
        XCTAssertEqual(first.goalVersion, "1")
        XCTAssertEqual(first.p0Digest, "sha256:p0")
        XCTAssertEqual(first.manifestDigest, "sha256:manifest-one")
        XCTAssertEqual(first.createdAt, "2026-12-23T04:00:00Z")
        XCTAssertEqual(first.manifest.planRef, "S1")
        XCTAssertEqual(first.manifest.includedEvidence.count, 2)
        XCTAssertEqual(first.manifest.omittedEntries.count, 1)
        XCTAssertEqual(first.manifest.summarySources.count, 1)
        XCTAssertEqual(first.manifest.renderer?.name, "context-renderer")
        XCTAssertEqual(first.manifest.tokenEstimate?.value, 321)
        XCTAssertEqual(first.manifest.tokenEstimate?.method, "heuristic")
        XCTAssertEqual(first.manifest.createdAt, "2026-12-23T03:59:59Z")

        let second = page.items[1]
        XCTAssertNil(second.commandId)
        XCTAssertEqual(second.goalVersion, "2")
        XCTAssertEqual(second.manifest.tokenEstimate?.value, 640)
        XCTAssertNil(second.manifest.createdAt)

        // The summary projection exposes metadata only.
        let summaries = ContextAudit.summaries(for: page)
        XCTAssertEqual(summaries.map(\.manifestId), ["manifest-2", "manifest-1"])
        XCTAssertEqual(summaries[1].tokenEstimate, "321 tokens (heuristic)")

        let empty = try decoder.decode(ContextManifestPage.self, from: Data(#"{"items":[],"nextCursor":"0","hasMore":false}"#.utf8))
        XCTAssertEqual(empty.items, [])
    }

    func testContextManifestDecodingIsTolerantOfMissingManifestFields() throws {
        let recordJSON = """
        {"manifestId":"m","taskId":"task-1","runId":"run-1","goalVersion":"2","p0Digest":"sha256:p0","manifestDigest":"sha256:m","createdAt":"2026-12-23T04:00:00Z","manifest":{"goalVersion":"2"}}
        """
        let record = try decoder.decode(ContextManifestRecord.self, from: Data(recordJSON.utf8))
        XCTAssertEqual(record.manifestId, "m")
        XCTAssertEqual(record.goalVersion, "2")
        XCTAssertEqual(record.manifest.goalVersion, "2")
        XCTAssertEqual(record.manifest.planRef, "")
        XCTAssertEqual(record.manifest.includedEvidence, [])
        XCTAssertNil(record.manifest.tokenEstimate)
        XCTAssertNil(record.manifest.renderer)
    }

    func testDecodesSteerInstructionInControlCommandAndTaskControlRequest() throws {
        let commandJSON = """
        {"commandId":"cmd-steer-1","kind":"STEER_RUN","status":"APPLIED","runId":"run-1","epoch":"1","expectedPhase":"RUNNING","instruction":"  Prefer smaller edits.  ","targetNodeId":"N3","claimedBy":"N3","nativeReceipt":{"receiptSeq":"1","status":"APPLIED","nativeRef":"turn-9","observedAt":"2026-12-23T06:00:01Z","reason":"steer delivered to active turn"},"createdAt":"2026-12-23T06:00:00Z","updatedAt":"2026-12-23T06:00:01Z"}
        """
        let command = try decoder.decode(ControlCommand.self, from: Data(commandJSON.utf8))
        XCTAssertEqual(command.kind, "STEER_RUN")
        XCTAssertEqual(command.instruction, "  Prefer smaller edits.  ")
        XCTAssertEqual(command.nativeReceipt?.nativeRef, "turn-9")
        XCTAssertEqual(command.nativeReceipt?.reason, "steer delivered to active turn")

        let hardJSON = """
        {"commandId":"cmd-stop-1","kind":"REQUEST_STOP","status":"PENDING","runId":"run-1","epoch":"1","expectedPhase":"STOPPING","instruction":null,"targetNodeId":"N3","claimedBy":null,"nativeReceipt":null,"createdAt":"2026-12-23T06:00:00Z","updatedAt":"2026-12-23T06:00:00Z"}
        """
        let hard = try decoder.decode(ControlCommand.self, from: Data(hardJSON.utf8))
        XCTAssertNil(hard.instruction)

        let requestJSON = """
        {"expectedTaskRev":"3","runId":"run-1","epoch":"1","kind":"STEER_RUN","instruction":"Keep tests green.","reason":"native client: steer active turn"}
        """
        let request = try decoder.decode(TaskControlRequest.self, from: Data(requestJSON.utf8))
        XCTAssertEqual(request.kind, "STEER_RUN")
        XCTAssertEqual(request.instruction, "Keep tests green.")
        XCTAssertEqual(request.reason, "native client: steer active turn")
    }
}
