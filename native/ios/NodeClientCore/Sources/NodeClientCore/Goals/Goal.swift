import Foundation

/// A goal clause from `contracts/policy/v1/goal.schema.json`.
///
/// Decoding is tolerant of omitted optional fields (`phase`, `conditions`,
/// `exceptions`, `confirmedBy`, `verification`) so older or hand-written goals
/// still display; required fields are validated by `GoalValidator`.
public struct GoalClause: Codable, Equatable, Sendable {
    public var clauseId: String
    public var sourceRef: String
    public var subject: String
    public var polarity: String
    public var objectRef: String
    public var action: String
    public var phase: String?
    public var conditions: [String]
    public var exceptions: [String]
    public var confirmedBy: String?
    public var verification: String?

    public init(
        clauseId: String,
        sourceRef: String,
        subject: String,
        polarity: String,
        objectRef: String,
        action: String,
        phase: String? = nil,
        conditions: [String] = [],
        exceptions: [String] = [],
        confirmedBy: String? = nil,
        verification: String? = nil
    ) {
        self.clauseId = clauseId
        self.sourceRef = sourceRef
        self.subject = subject
        self.polarity = polarity
        self.objectRef = objectRef
        self.action = action
        self.phase = phase
        self.conditions = conditions
        self.exceptions = exceptions
        self.confirmedBy = confirmedBy
        self.verification = verification
    }

    private enum CodingKeys: String, CodingKey {
        case clauseId
        case sourceRef
        case subject
        case polarity
        case objectRef
        case action
        case phase
        case conditions
        case exceptions
        case confirmedBy
        case verification
    }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.clauseId = try container.decode(String.self, forKey: .clauseId)
        self.sourceRef = try container.decode(String.self, forKey: .sourceRef)
        self.subject = try container.decode(String.self, forKey: .subject)
        self.polarity = try container.decode(String.self, forKey: .polarity)
        self.objectRef = try container.decode(String.self, forKey: .objectRef)
        self.action = try container.decode(String.self, forKey: .action)
        self.phase = (try? container.decodeIfPresent(String.self, forKey: .phase)) ?? nil
        self.conditions = (try? container.decodeIfPresent([String].self, forKey: .conditions)) ?? []
        self.exceptions = (try? container.decodeIfPresent([String].self, forKey: .exceptions)) ?? []
        self.confirmedBy = (try? container.decodeIfPresent(String.self, forKey: .confirmedBy)) ?? nil
        self.verification = (try? container.decodeIfPresent(String.self, forKey: .verification)) ?? nil
    }
}

/// Source reference accepts both schema objects (`{"ref": "...", "locator": ...}`)
/// and the bare string form used by the local demo sample goal.
public struct GoalSourceRef: Codable, Equatable, Sendable {
    public var ref: String
    public var locator: String?

    public init(ref: String, locator: String? = nil) {
        self.ref = ref
        self.locator = locator
    }

    private enum CodingKeys: String, CodingKey {
        case ref
        case locator
    }

    public init(from decoder: Decoder) throws {
        if let single = try? decoder.singleValueContainer(), let value = try? single.decode(String.self) {
            self.ref = value
            self.locator = nil
            return
        }
        let container = try decoder.container(keyedBy: CodingKeys.self)
        self.ref = try container.decode(String.self, forKey: .ref)
        self.locator = (try? container.decodeIfPresent(String.self, forKey: .locator)) ?? nil
    }

    public func encode(to encoder: Encoder) throws {
        var container = encoder.container(keyedBy: CodingKeys.self)
        try container.encode(ref, forKey: .ref)
        try container.encodeIfPresent(locator, forKey: .locator)
    }
}

/// Goal contract sent on P2 task creation and returned in task detail.
public struct Goal: Codable, Equatable, Sendable {
    public var instructionRef: String
    public var allow: [GoalClause]
    public var deny: [GoalClause]
    public var acceptanceRefs: [String]
    public var sourceRefs: [GoalSourceRef]
    public var sopRef: String?
    public var digest: String?

    public init(
        instructionRef: String,
        allow: [GoalClause],
        deny: [GoalClause],
        acceptanceRefs: [String],
        sourceRefs: [GoalSourceRef],
        sopRef: String? = nil,
        digest: String? = nil
    ) {
        self.instructionRef = instructionRef
        self.allow = allow
        self.deny = deny
        self.acceptanceRefs = acceptanceRefs
        self.sourceRefs = sourceRefs
        self.sopRef = sopRef
        self.digest = digest
    }
}

public enum GoalParseError: Error, Equatable, LocalizedError, Sendable {
    case empty
    case invalidJSON(String)
    case validation([String])

    public var errorDescription: String? {
        switch self {
        case .empty:
            return "Goal JSON is empty."
        case .invalidJSON(let message):
            return "Goal JSON is invalid: \(message)"
        case .validation(let issues):
            return "Goal needs attention:\n" + issues.map { "• \($0)" }.joined(separator: "\n")
        }
    }

    public var validationIssues: [String] {
        if case .validation(let issues) = self { return issues }
        return []
    }
}

public enum GoalValidator {
    public static let allowedSubjects: Set<String> = ["DEVELOPMENT", "RUNTIME", "AGENT", "USER"]

    /// Validate the semantic rules the coordinator/goal schema rely on. The
    /// coordinator's own `_validate_goal` is looser for local demos, but the
    /// native client rejects obviously malformed goals before sending them.
    public static func validate(_ goal: Goal) -> [String] {
        var issues: [String] = []
        func nonEmpty(_ value: String, _ path: String) {
            if value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                issues.append("\(path) must not be empty.")
            }
        }

        nonEmpty(goal.instructionRef, "goal.instructionRef")

        if goal.acceptanceRefs.isEmpty {
            issues.append("goal.acceptanceRefs must contain at least one acceptance reference.")
        }
        var seenAcceptance: Set<String> = []
        for (index, ref) in goal.acceptanceRefs.enumerated() {
            nonEmpty(ref, "goal.acceptanceRefs[\(index)]")
            let trimmed = ref.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmed.isEmpty, !seenAcceptance.insert(trimmed).inserted {
                issues.append("goal.acceptanceRefs[\(index)] duplicates '\(trimmed)'.")
            }
        }

        if goal.sourceRefs.isEmpty {
            issues.append("goal.sourceRefs must contain at least one source reference.")
        }
        for (index, source) in goal.sourceRefs.enumerated() {
            nonEmpty(source.ref, "goal.sourceRefs[\(index)].ref")
            if let locator = source.locator {
                nonEmpty(locator, "goal.sourceRefs[\(index)].locator")
            }
        }

        var seenClauseIDs: Set<String> = []
        func validateClauses(_ clauses: [GoalClause], section: String, expectedPolarity: String) {
            for (index, clause) in clauses.enumerated() {
                let path = "goal.\(section)[\(index)]"
                nonEmpty(clause.clauseId, "\(path).clauseId")
                nonEmpty(clause.sourceRef, "\(path).sourceRef")
                nonEmpty(clause.objectRef, "\(path).objectRef")
                nonEmpty(clause.action, "\(path).action")
                if clause.subject.isEmpty || !allowedSubjects.contains(clause.subject) {
                    issues.append("\(path).subject must be one of \(allowedSubjects.sorted().joined(separator: ", ")).")
                }
                if clause.polarity != expectedPolarity {
                    issues.append("\(path).polarity must be '\(expectedPolarity)' in goal.\(section).")
                }
                if let phase = clause.phase {
                    nonEmpty(phase, "\(path).phase")
                }
                if let confirmedBy = clause.confirmedBy {
                    nonEmpty(confirmedBy, "\(path).confirmedBy")
                }
                if let verification = clause.verification {
                    nonEmpty(verification, "\(path).verification")
                }
                for (conditionIndex, condition) in clause.conditions.enumerated() {
                    nonEmpty(condition, "\(path).conditions[\(conditionIndex)]")
                }
                for (exceptionIndex, exception) in clause.exceptions.enumerated() {
                    nonEmpty(exception, "\(path).exceptions[\(exceptionIndex)]")
                }
                let clauseID = clause.clauseId.trimmingCharacters(in: .whitespacesAndNewlines)
                if !clauseID.isEmpty, !seenClauseIDs.insert(clauseID).inserted {
                    issues.append("\(path).clauseId '\(clauseID)' is duplicated across allow/deny clauses.")
                }
            }
        }
        validateClauses(goal.allow, section: "allow", expectedPolarity: "ALLOW")
        validateClauses(goal.deny, section: "deny", expectedPolarity: "DENY")

        if let sopRef = goal.sopRef {
            nonEmpty(sopRef, "goal.sopRef")
        }
        return issues
    }
}

public enum GoalText {
    /// Parse the goal editor JSON and validate it.
    public static func parse(_ text: String) throws -> Goal {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { throw GoalParseError.empty }
        let goal: Goal
        do {
            goal = try JSONDecoder().decode(Goal.self, from: Data(trimmed.utf8))
        } catch let error as DecodingError {
            throw GoalParseError.invalidJSON(describe(error))
        } catch {
            throw GoalParseError.invalidJSON(error.localizedDescription)
        }
        let issues = GoalValidator.validate(goal)
        if !issues.isEmpty {
            throw GoalParseError.validation(issues)
        }
        return goal
    }

    public static func prettyJSON(_ goal: Goal) -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        guard let data = try? encoder.encode(goal), let text = String(data: data, encoding: .utf8) else {
            return "{}"
        }
        return text
    }

    /// Local demo goal matching the web client's "Sample goal" (single allowed
    /// write path `web/index.html`, acceptance `AC01`).
    public static func sample() -> Goal {
        Goal(
            instructionRef: "Create or replace web/index.html with a minimal page containing the text: Hello from AgentConsistency. Only modify web/index.html.",
            allow: [
                GoalClause(
                    clauseId: "C-ALLOW-1",
                    sourceRef: "user-message:demo:instruction#p1",
                    subject: "DEVELOPMENT",
                    polarity: "ALLOW",
                    objectRef: "path:web/index.html",
                    action: "write",
                    phase: "IMPLEMENT",
                    conditions: ["only inside the isolated workspace"],
                    exceptions: [],
                    confirmedBy: "actor:U7",
                    verification: "AC01"
                ),
            ],
            deny: [],
            acceptanceRefs: ["AC01"],
            sourceRefs: [GoalSourceRef(ref: "user-message:demo:instruction")]
        )
    }

    private static func describe(_ error: DecodingError) -> String {
        func path(_ codingPath: [CodingKey]) -> String {
            var result = "goal"
            for key in codingPath {
                if let index = key.intValue {
                    result += "[\(index)]"
                } else {
                    result += ".\(key.stringValue)"
                }
            }
            return result
        }
        switch error {
        case .keyNotFound(let key, let context):
            return "\(path(context.codingPath + [key])) is missing."
        case .typeMismatch(let type, let context):
            return "\(path(context.codingPath)) has the wrong type (expected \(type))."
        case .valueNotFound(_, let context):
            return "\(path(context.codingPath)) is null or missing."
        case .dataCorrupted(let context):
            return "\(path(context.codingPath)): \(context.debugDescription)"
        @unknown default:
            return "The goal JSON could not be decoded."
        }
    }
}
