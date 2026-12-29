import Foundation

/// Normalizes and bounds Q1 `latestHandoff` (run handoff summary) for display.
///
/// Mirrors the web client's handoff normalization/caps:
/// - 16 prior approvals, 32 manifest digests, 16 missing assertion ids,
///   32 unresolved effects, 160-char refs, 512-char general fields, 128-char
///   ids/digests, 32/64-char epochs/timestamps;
/// - missing/malformed fields are displayed as `—` with warnings;
/// - only refs, digests, counts, states and choices are rendered (never
///   workspace contents, prompts, raw manifests, assertion values, boundFacts,
///   cookies or tokens);
/// - advisory prior-run context only: it never grants write permission,
///   expands allow policy or overrides P0/current goal; the node validates the
///   current run and approval/A4 still govern execution.
public enum RunHandoffParser {
    public static let maxApprovals = 16
    public static let maxManifestDigests = 32
    public static let maxMissingAssertions = 16
    public static let maxUnresolvedEffects = 32
    public static let maxRefChars = 160
    public static let maxFieldChars = 512
    public static let maxIDChars = 128
    public static let maxEpochChars = 32
    public static let maxTimestampChars = 64
    public static let maxKindChars = 64
    public static let maxChoiceChars = 128
    public static let maxWarnings = 20
    public static let placeholder = "—"

    public static let advisoryNote =
        "Advisory prior-run context only: this handoff never grants write permission, expands allow policy or overrides P0, hard guard or deny rules. P0 and the current goal remain authoritative; approval and A4 still govern execution. The node validates the current run; this handoff is not an authorization or A4 override."

    public static let malformedMessage =
        "Run handoff unavailable: malformed handoff data (handoff summary is not an object). No handoff fields are shown; task controls are unaffected."

    // MARK: - Entry points

    public static func state(for task: TaskDetail) -> RunHandoffState {
        state(for: task.latestHandoff, currentRunID: task.currentRunId)
    }

    public static func state(for raw: JSONValue?, currentRunID: String? = nil) -> RunHandoffState {
        guard let raw else { return .missing }
        if case .null = raw { return .missing }
        guard case .object(let object) = raw else {
            return .malformed(reason: "handoff summary is not an object")
        }
        return .available(normalize(object, currentRunID: currentRunID))
    }

    /// Extract the handoff's `fromRunId`/`toRunId` for takeover tracking
    /// without requiring a fully valid summary. Returns nil when unavailable.
    public static func runTransition(from raw: JSONValue?) -> (fromRunID: String, toRunID: String)? {
        guard let raw, case .object(let object) = raw,
              let from = object["fromRunId"]?.stringValue, !from.isEmpty,
              let to = object["toRunId"]?.stringValue, !to.isEmpty
        else { return nil }
        return (from, to)
    }

    // MARK: - Normalization

    private static func normalize(_ raw: [String: JSONValue], currentRunID: String?) -> RunHandoffSummary {
        var warnings: [String] = []
        var displayTruncated = false
        var cutText = false
        var missingFields = 0

        func boundedString(_ value: JSONValue?, max: Int, required: Bool) -> String {
            guard let value else {
                if required { missingFields += 1 }
                return placeholder
            }
            if case .null = value {
                if required { missingFields += 1 }
                return placeholder
            }
            let text: String
            switch value {
            case .string(let string):
                text = string
            case .number(let n) where n.isFinite && n >= 0 && n.rounded() == n && n <= Double(Int.max):
                text = String(Int(n))
            case .bool(let flag):
                text = flag ? "true" : "false"
            default:
                missingFields += 1
                return placeholder
            }
            if text.isEmpty {
                if required { missingFields += 1 }
                return placeholder
            }
            let safe = SafeDisplayText.sanitize(text, maxCharacters: max, allowNewlines: false, appendEllipsis: true)
            if safe.truncated {
                displayTruncated = true
                cutText = true
            }
            return safe.text
        }

        func number(_ value: JSONValue?) -> Int? {
            guard let value else { return nil }
            switch value {
            case .number(let n):
                guard n.isFinite, n >= 0, n.rounded() == n, n <= Double(Int.max) else { return nil }
                return Int(n)
            default:
                return nil
            }
        }

        func list(_ value: JSONValue?) -> [JSONValue]? {
            guard let value else { return nil }
            if case .array(let items) = value { return items }
            return nil
        }

        // Assertions (assertions or assertionSummary mirror).
        let assertionsObject: [String: JSONValue]? = {
            if case .object(let object)? = raw["assertions"] { return object }
            if case .object(let object)? = raw["assertionSummary"] { return object }
            return nil
        }()
        if assertionsObject == nil { missingFields += 1 }
        let assertionsRaw = assertionsObject ?? [:]
        let missingIDsRaw = list(assertionsRaw["missingAssertionIds"]) ?? []
        let missingIDsCapped = missingIDsRaw.count > maxMissingAssertions
        if missingIDsCapped { displayTruncated = true }
        let missingIDs = missingIDsRaw.prefix(maxMissingAssertions).map { item -> String in
            guard case .string(let text) = item else { return placeholder }
            let safe = SafeDisplayText.sanitize(text, maxCharacters: maxRefChars, allowNewlines: false, appendEllipsis: true)
            if safe.truncated {
                displayTruncated = true
                cutText = true
            }
            return safe.text
        }
        let total = number(assertionsRaw["total"]) ?? missingIDsRaw.count
        let pass = number(assertionsRaw["PASS"]) ?? number(assertionsRaw["pass"]) ?? 0
        let fail = number(assertionsRaw["FAIL"]) ?? number(assertionsRaw["fail"]) ?? 0
        let unknown = number(assertionsRaw["UNKNOWN"]) ?? number(assertionsRaw["unknown"]) ?? 0
        let missing = number(assertionsRaw["missing"]) ?? missingIDsRaw.count
        let assertionSummary = RunHandoffAssertionSummary(
            total: total,
            pass: pass,
            fail: fail,
            unknown: unknown,
            missing: missing,
            missingAssertionIDs: missingIDs
        )

        // Prior approvals.
        var approvalsCapped = false
        var malformedApprovals = 0
        var approvals: [RunHandoffApproval] = []
        if let approvalsValue = raw["priorApprovals"] {
            if let approvalsRaw = list(approvalsValue) {
                if approvalsRaw.count > maxApprovals {
                    approvalsCapped = true
                    displayTruncated = true
                    warnings.append("Approval list bounded to \(maxApprovals) entries for display.")
                }
                for item in approvalsRaw.prefix(maxApprovals) {
                    guard case .object(let entry) = item else {
                        malformedApprovals += 1
                        continue
                    }
                    approvals.append(
                        RunHandoffApproval(
                            approvalID: boundedString(entry["approvalId"], max: maxIDChars, required: true),
                            kind: boundedString(entry["kind"], max: maxKindChars, required: true),
                            state: boundedString(entry["state"], max: maxKindChars, required: true),
                            choice: boundedString(entry["choice"], max: maxChoiceChars, required: false),
                            decisionRef: boundedString(entry["decisionRef"], max: maxChoiceChars, required: false),
                            approvalRev: boundedString(entry["approvalRev"], max: maxEpochChars, required: true),
                            createdAt: boundedString(entry["createdAt"], max: maxTimestampChars, required: false),
                            updatedAt: boundedString(entry["updatedAt"], max: maxTimestampChars, required: false)
                        )
                    )
                }
                if malformedApprovals > 0 {
                    warnings.append(
                        "\(malformedApprovals) malformed prior approval entr\(malformedApprovals == 1 ? "y was" : "ies were") omitted."
                    )
                }
            } else if case .null = approvalsValue {
                // null treated as absent list
            } else {
                warnings.append("priorApprovals was not an array; no approvals displayed.")
            }
        }
        let priorApprovalCount = max(number(raw["priorApprovalCount"]) ?? approvals.count, approvals.count)
        if priorApprovalCount > approvals.count {
            displayTruncated = true
            warnings.append("Showing \(approvals.count) of \(priorApprovalCount) prior approvals (bounded display).")
        }

        // Prior manifests.
        let manifestsObject: [String: JSONValue]? = {
            if case .object(let object)? = raw["priorManifests"] { return object }
            return nil
        }()
        if let manifestsValue = raw["priorManifests"], manifestsObject == nil, !(manifestsValue == .null) {
            warnings.append("priorManifests was not an object; digest list used best-effort.")
        }
        let manifestsRaw = manifestsObject ?? [:]
        let digestSource: [JSONValue] = {
            if let digests = list(manifestsRaw["digests"]) { return digests }
            if let digests = list(raw["priorManifestDigests"]) { return digests }
            return []
        }()
        let digestsCapped = digestSource.count > maxManifestDigests
        if digestsCapped { displayTruncated = true }
        let manifestDigests = digestSource.prefix(maxManifestDigests).map { item -> String in
            guard case .string(let text) = item else { return placeholder }
            let safe = SafeDisplayText.sanitize(text, maxCharacters: maxIDChars, allowNewlines: false, appendEllipsis: true)
            if safe.truncated {
                displayTruncated = true
                cutText = true
            }
            return safe.text
        }
        let manifestCountRaw = number(manifestsRaw["count"]) ?? number(raw["priorManifestCount"]) ?? manifestDigests.count
        let manifestCount = max(manifestCountRaw, manifestDigests.count)
        let manifestsNodeTruncated = (manifestsRaw["truncated"].map { if case .bool(let flag) = $0 { return flag } else { return false } } ?? false)
        let manifestTruncated = manifestsNodeTruncated || manifestCount > manifestDigests.count || digestsCapped
        if manifestTruncated { displayTruncated = true }
        if manifestCount > manifestDigests.count {
            warnings.append("Showing \(manifestDigests.count) of \(manifestCount) prior manifest digests (bounded display).")
        }
        if digestsCapped {
            warnings.append("Manifest digest list bounded to \(maxManifestDigests) entries for display.")
        }
        if manifestsNodeTruncated {
            warnings.append("The prior manifest list was marked truncated by the coordinator.")
        }

        // Instruction refs.
        let instructionObject: [String: JSONValue]? = {
            if case .object(let object)? = raw["instructionRefs"] { return object }
            return nil
        }()
        if let instructionValue = raw["instructionRefs"], instructionObject == nil, !(instructionValue == .null) {
            warnings.append("instructionRefs was not an object; refs rendered best-effort.")
        }
        let instructionRaw = instructionObject ?? [:]
        let instructionPrior = boundedString(instructionRaw["prior"], max: maxRefChars, required: false)
        let instructionNew = boundedString(instructionRaw["new"], max: maxRefChars, required: false)

        // Unresolved effects.
        var effectsCapped = false
        var malformedEffects = 0
        var effects: [String] = []
        if let effectsValue = raw["unresolvedEffects"] {
            if let effectsRaw = list(effectsValue) {
                if effectsRaw.count > maxUnresolvedEffects {
                    effectsCapped = true
                    displayTruncated = true
                }
                for item in effectsRaw.prefix(maxUnresolvedEffects) {
                    guard case .string(let text) = item else {
                        malformedEffects += 1
                        continue
                    }
                    let safe = SafeDisplayText.sanitize(text, maxCharacters: maxRefChars, allowNewlines: false, appendEllipsis: true)
                    if safe.truncated {
                        displayTruncated = true
                        cutText = true
                    }
                    effects.append(safe.text)
                }
                if malformedEffects > 0 {
                    warnings.append("\(malformedEffects) malformed unresolved effect entr\(malformedEffects == 1 ? "y was" : "ies were") omitted.")
                }
            } else if case .null = effectsValue {
                // absent
            } else {
                warnings.append("unresolvedEffects was not an array; none displayed.")
            }
        }
        if effectsCapped {
            warnings.append("Showing the first \(maxUnresolvedEffects) of \((list(raw["unresolvedEffects"]) ?? []).count) unresolved effects (bounded display).")
        }
        if missingIDsCapped {
            warnings.append("Showing the first \(maxMissingAssertions) of \(missingIDsRaw.count) missing assertion ids (bounded display).")
        }
        let nodeTruncated: Bool = {
            if case .bool(let flag)? = raw["truncated"] { return flag }
            return false
        }()
        if nodeTruncated {
            displayTruncated = true
            warnings.append("The handoff summary is marked truncated; lists/refs may be incomplete.")
        }

        let handoffID = boundedString(raw["handoffId"], max: maxIDChars, required: true)
        let fromRunID = boundedString(raw["fromRunId"], max: maxIDChars, required: true)
        let fromEpoch = boundedString(raw["fromEpoch"], max: maxEpochChars, required: true)
        let fromGoalVersion = boundedString(raw["fromGoalVersion"], max: maxEpochChars, required: true)
        let toRunID = boundedString(raw["toRunId"], max: maxIDChars, required: true)
        let toEpoch = boundedString(raw["toEpoch"], max: maxEpochChars, required: true)
        let toGoalVersion = boundedString(raw["toGoalVersion"], max: maxEpochChars, required: true)

        if let currentRunID, !currentRunID.isEmpty, toRunID != placeholder, toRunID != currentRunID {
            warnings.append("Handoff toRunId \(toRunID) differs from currentRunId \(currentRunID); shown as advisory prior-run context only.")
        }

        let priorBundleEligible: String = {
            guard let value = raw["priorBundleEligible"], !(value == .null) else { return placeholder }
            if case .bool(let flag) = value { return flag ? "true" : "false" }
            missingFields += 1
            return placeholder
        }()
        if cutText {
            warnings.append("Long handoff text fields were truncated for display.")
        }
        if missingFields > 0 {
            warnings.append("\(missingFields) handoff field(s) were missing or malformed and displayed as —.")
        }
        if warnings.count > maxWarnings {
            warnings = Array(warnings.prefix(maxWarnings))
        }

        return RunHandoffSummary(
            handoffID: handoffID,
            fromRunID: fromRunID,
            fromEpoch: fromEpoch,
            fromGoalVersion: fromGoalVersion,
            toRunID: toRunID,
            toEpoch: toEpoch,
            toGoalVersion: toGoalVersion,
            priorWorkspaceRev: boundedString(raw["priorWorkspaceRev"], max: maxIDChars, required: false),
            priorBundleID: boundedString(raw["priorBundleId"], max: maxIDChars, required: false),
            priorBundleRef: boundedString(raw["priorBundleRef"], max: maxIDChars, required: false),
            priorArtifactRef: boundedString(raw["priorArtifactRef"], max: maxIDChars, required: false),
            priorBundleEligible: priorBundleEligible,
            priorBundleDigest: boundedString(raw["priorBundleDigest"], max: maxIDChars, required: false),
            assertions: assertionSummary,
            priorApprovals: approvals,
            priorApprovalCount: priorApprovalCount,
            priorManifestCount: manifestCount,
            priorManifestDigests: manifestDigests,
            priorManifestsNodeTruncated: manifestsNodeTruncated,
            instructionRefsPrior: instructionPrior,
            instructionRefsNew: instructionNew,
            unresolvedEffects: effects,
            handoffDigest: boundedString(raw["handoffDigest"], max: maxIDChars, required: true),
            createdAt: boundedString(raw["createdAt"], max: maxTimestampChars, required: true),
            nodeTruncated: nodeTruncated,
            displayTruncated: displayTruncated,
            warnings: warnings,
            missingFieldCount: missingFields,
            approvalsCapped: approvalsCapped,
            manifestDigestsCapped: digestsCapped,
            missingAssertionsCapped: missingIDsCapped,
            unresolvedEffectsCapped: effectsCapped
        )
    }
}
