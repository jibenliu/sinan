package com.agentconsistency.nodeclient.core.models

import com.agentconsistency.nodeclient.core.api.JsonSupport
import kotlinx.serialization.KSerializer
import kotlinx.serialization.Serializable
import kotlinx.serialization.SerializationException
import kotlinx.serialization.descriptors.buildClassSerialDescriptor
import kotlinx.serialization.descriptors.element
import kotlinx.serialization.encoding.Decoder
import kotlinx.serialization.encoding.Encoder
import kotlinx.serialization.json.JsonDecoder
import kotlinx.serialization.json.JsonEncoder
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put

/**
 * A goal clause from `contracts/policy/v1/goal.schema.json`.
 *
 * Decoding is tolerant of omitted optional fields (`phase`, `conditions`,
 * `exceptions`, `confirmedBy`, `verification`) so older or hand-written goals
 * still display; required fields are validated by [GoalValidator].
 */
@Serializable
data class GoalClause(
    val clauseId: String,
    val sourceRef: String,
    val subject: String,
    val polarity: String,
    val objectRef: String,
    val action: String,
    val phase: String? = null,
    val conditions: List<String> = emptyList(),
    val exceptions: List<String> = emptyList(),
    val confirmedBy: String? = null,
    val verification: String? = null,
)

/**
 * Source reference accepts both schema objects (`{"ref": "...", "locator": ...}`)
 * and the bare string form used by the local demo sample goal.
 */
@Serializable(with = GoalSourceRefSerializer::class)
data class GoalSourceRef(
    val ref: String,
    val locator: String? = null,
)

object GoalSourceRefSerializer : KSerializer<GoalSourceRef> {
    override val descriptor = buildClassSerialDescriptor("GoalSourceRef") {
        element<String>("ref")
        element<String?>("locator", isOptional = true)
    }

    override fun serialize(encoder: Encoder, value: GoalSourceRef) {
        val jsonEncoder = encoder as? JsonEncoder
            ?: throw SerializationException("GoalSourceRef can only be encoded to JSON")
        jsonEncoder.encodeJsonElement(
            buildJsonObject {
                put("ref", value.ref)
                if (value.locator != null) put("locator", value.locator)
            },
        )
    }

    override fun deserialize(decoder: Decoder): GoalSourceRef {
        val jsonDecoder = decoder as? JsonDecoder
            ?: throw SerializationException("GoalSourceRef can only be decoded from JSON")
        val element = jsonDecoder.decodeJsonElement()
        if (element is JsonPrimitive && element.isString) {
            return GoalSourceRef(ref = element.content)
        }
        val obj: JsonObject = element as? JsonObject
            ?: throw SerializationException("goal.sourceRefs[] must be a string or object")
        val ref = obj["ref"]?.takeIf { it !is JsonNull }?.jsonPrimitive?.contentOrNull
            ?: throw SerializationException("goal.sourceRefs[].ref is required")
        val locator = obj["locator"]?.takeIf { it !is JsonNull }?.jsonPrimitive?.contentOrNull
        return GoalSourceRef(ref = ref, locator = locator)
    }
}

/** Goal contract sent on P2 task creation and returned in task detail. */
@Serializable
data class Goal(
    val instructionRef: String,
    val allow: List<GoalClause> = emptyList(),
    val deny: List<GoalClause> = emptyList(),
    val acceptanceRefs: List<String> = emptyList(),
    val sourceRefs: List<GoalSourceRef> = emptyList(),
    val sopRef: String? = null,
    val digest: String? = null,
)

sealed class GoalParseException(message: String) : Exception(message) {
    open val issues: List<String> get() = emptyList()

    class Empty : GoalParseException("Goal JSON is empty.")
    class InvalidJson(detail: String) : GoalParseException("Goal JSON is invalid: $detail")
    class Validation(override val issues: List<String>) : GoalParseException(
        "Goal needs attention:\n" + issues.joinToString("\n") { "• $it" },
    )
}

object GoalValidator {
    val allowedSubjects: Set<String> = setOf("DEVELOPMENT", "RUNTIME", "AGENT", "USER")

    /**
     * Validate the semantic rules the coordinator/goal schema rely on. The
     * native client rejects obviously malformed goals before sending them.
     */
    fun validate(goal: Goal): List<String> {
        val issues = mutableListOf<String>()
        fun nonEmpty(value: String, path: String) {
            if (value.isBlank()) issues += "$path must not be empty."
        }

        nonEmpty(goal.instructionRef, "goal.instructionRef")

        if (goal.acceptanceRefs.isEmpty()) {
            issues += "goal.acceptanceRefs must contain at least one acceptance reference."
        }
        val seenAcceptance = mutableSetOf<String>()
        goal.acceptanceRefs.forEachIndexed { index, ref ->
            nonEmpty(ref, "goal.acceptanceRefs[$index]")
            val trimmed = ref.trim()
            if (trimmed.isNotEmpty() && !seenAcceptance.add(trimmed)) {
                issues += "goal.acceptanceRefs[$index] duplicates '$trimmed'."
            }
        }

        if (goal.sourceRefs.isEmpty()) {
            issues += "goal.sourceRefs must contain at least one source reference."
        }
        goal.sourceRefs.forEachIndexed { index, source ->
            nonEmpty(source.ref, "goal.sourceRefs[$index].ref")
            source.locator?.let { nonEmpty(it, "goal.sourceRefs[$index].locator") }
        }

        val seenClauseIds = mutableSetOf<String>()
        fun validateClauses(clauses: List<GoalClause>, section: String, expectedPolarity: String) {
            clauses.forEachIndexed { index, clause ->
                val path = "goal.$section[$index]"
                nonEmpty(clause.clauseId, "$path.clauseId")
                nonEmpty(clause.sourceRef, "$path.sourceRef")
                nonEmpty(clause.objectRef, "$path.objectRef")
                nonEmpty(clause.action, "$path.action")
                if (clause.subject.isEmpty() || clause.subject !in allowedSubjects) {
                    issues += "$path.subject must be one of ${allowedSubjects.sorted().joinToString(", ")}."
                }
                if (clause.polarity != expectedPolarity) {
                    issues += "$path.polarity must be '$expectedPolarity' in goal.$section."
                }
                clause.phase?.let { nonEmpty(it, "$path.phase") }
                clause.confirmedBy?.let { nonEmpty(it, "$path.confirmedBy") }
                clause.verification?.let { nonEmpty(it, "$path.verification") }
                clause.conditions.forEachIndexed { conditionIndex, condition ->
                    nonEmpty(condition, "$path.conditions[$conditionIndex]")
                }
                clause.exceptions.forEachIndexed { exceptionIndex, exception ->
                    nonEmpty(exception, "$path.exceptions[$exceptionIndex]")
                }
                val clauseId = clause.clauseId.trim()
                if (clauseId.isNotEmpty() && !seenClauseIds.add(clauseId)) {
                    issues += "$path.clauseId '$clauseId' is duplicated across allow/deny clauses."
                }
            }
        }
        validateClauses(goal.allow, "allow", "ALLOW")
        validateClauses(goal.deny, "deny", "DENY")

        goal.sopRef?.let { nonEmpty(it, "goal.sopRef") }
        return issues
    }
}

object GoalText {
    /** Parse the goal editor JSON and validate it. */
    fun parse(text: String): Goal {
        val trimmed = text.trim()
        if (trimmed.isEmpty()) throw GoalParseException.Empty()
        val goal: Goal = try {
            JsonSupport.json.decodeFromString(Goal.serializer(), trimmed)
        } catch (error: SerializationException) {
            val detail = error.message?.lineSequence()?.firstOrNull()?.trim().orEmpty()
            throw GoalParseException.InvalidJson(detail.ifEmpty { "unexpected JSON structure" })
        } catch (error: Exception) {
            throw GoalParseException.InvalidJson(error.message ?: "unexpected JSON structure")
        }
        val issues = GoalValidator.validate(goal)
        if (issues.isNotEmpty()) throw GoalParseException.Validation(issues)
        return goal
    }

    fun prettyJson(goal: Goal): String =
        JsonSupport.prettyJson.encodeToString(Goal.serializer(), goal)

    /**
     * Local demo goal matching the web client's "Sample goal" (single allowed
     * write path `web/index.html`, acceptance `AC01`).
     */
    fun sample(): Goal = Goal(
        instructionRef = "Create or replace web/index.html with a minimal page containing the text: Hello from AgentConsistency. Only modify web/index.html.",
        allow = listOf(
            GoalClause(
                clauseId = "C-ALLOW-1",
                sourceRef = "user-message:demo:instruction#p1",
                subject = "DEVELOPMENT",
                polarity = "ALLOW",
                objectRef = "path:web/index.html",
                action = "write",
                phase = "IMPLEMENT",
                conditions = listOf("only inside the isolated workspace"),
                exceptions = emptyList(),
                confirmedBy = "actor:U7",
                verification = "AC01",
            ),
        ),
        deny = emptyList(),
        acceptanceRefs = listOf("AC01"),
        sourceRefs = listOf(GoalSourceRef(ref = "user-message:demo:instruction")),
    )
}
