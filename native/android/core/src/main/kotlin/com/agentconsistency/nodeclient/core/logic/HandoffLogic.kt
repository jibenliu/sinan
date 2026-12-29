package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.models.HandoffAssertions
import com.agentconsistency.nodeclient.core.models.HandoffApproval
import com.agentconsistency.nodeclient.core.models.HandoffBadge
import com.agentconsistency.nodeclient.core.models.HandoffInstructionRefs
import com.agentconsistency.nodeclient.core.models.HandoffManifests
import com.agentconsistency.nodeclient.core.models.HandoffState
import com.agentconsistency.nodeclient.core.models.HandoffSummaryRow
import com.agentconsistency.nodeclient.core.models.RunHandoffView
import com.agentconsistency.nodeclient.core.models.TaskDetail
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlin.math.floor

/** Display caps for Q1 `latestHandoff` (mirrors web caps on top of coordinator bounds). */
object HandoffLimits {
    const val MAX_APPROVALS = 16
    const val MAX_MANIFEST_DIGESTS = 32
    const val MAX_MISSING_ASSERTIONS = 16
    const val MAX_UNRESOLVED_EFFECTS = 32
    const val MAX_REF_CHARS = 256
    const val MAX_TEXT_CHARS = 512
    const val MAX_ID_CHARS = 128
    const val MAX_SHORT_CHARS = 64
    const val MAX_REV_CHARS = 32

    const val ADVISORY_NOTE =
        "Advisory prior-run context only: this handoff never grants write permission, expands allow policy or overrides P0, hard guard or deny rules. " +
            "P0 and the current goal remain authoritative; approval and A4 still govern execution."

    private const val DASH = "—"
    const val MISSING_TEXT = DASH
}

/**
 * Defensive parser for Q1 `latestHandoff` (and Q7 handoff summaries).
 *
 * Mirrors the web client's normalization: known fields only, defensive scalar
 * coercion, explicit display caps (16 approvals, 32 manifest digests, 16
 * missing assertion ids, 32 unresolved effects, 256-char refs, 512-char text),
 * per-field notices, and `toRunId`/`currentRunId` mismatch warnings. Unknown
 * keys (for example `boundFacts`, raw manifests, prompts or tokens) are never
 * read or copied.
 */
object HandoffParser {
    fun decode(task: TaskDetail): HandoffState = parse(task.latestHandoff, task.currentRunId)

    fun parse(raw: JsonElement?, currentRunId: String? = null): HandoffState {
        if (raw == null || raw is JsonNull) return HandoffState.Absent
        val obj = raw as? JsonObject ?: return HandoffState.Malformed("handoff summary is not an object")
        return HandoffState.Available(normalize(obj, currentRunId))
    }

    fun malformedMessage(reason: String): String =
        "Run handoff unavailable: malformed handoff data ($reason). No handoff fields are shown; task controls are unaffected."

    private const val DASH = HandoffLimits.MISSING_TEXT

    private class Ctx {
        val warnings = mutableListOf<String>()
        var displayTruncated = false
        var cutText = false
        var missingFields = 0
    }

    private fun normalize(raw: JsonObject, currentRunId: String?): RunHandoffView {
        val ctx = Ctx()

        // Assertions (accept both `assertions` and the `assertionSummary` mirror).
        val assertionsSource = (raw["assertions"] as? JsonObject) ?: (raw["assertionSummary"] as? JsonObject)
        if (assertionsSource == null) ctx.missingFields += 1
        val assertionsObj = assertionsSource ?: JsonObject(emptyMap())
        val missingIdsRaw = assertionsObj["missingAssertionIds"] as? JsonArray ?: JsonArray(emptyList())
        val missingIdsCapped = missingIdsRaw.size > HandoffLimits.MAX_MISSING_ASSERTIONS
        if (missingIdsCapped) ctx.displayTruncated = true
        val missingIds = missingIdsRaw.take(HandoffLimits.MAX_MISSING_ASSERTIONS).map { element ->
            text(element, HandoffLimits.MAX_REF_CHARS, ctx, required = false)
        }
        val assertions = HandoffAssertions(
            total = number(assertionsObj["total"], missingIdsRaw.size),
            pass = number(firstOf(assertionsObj, "PASS", "pass"), 0),
            fail = number(firstOf(assertionsObj, "FAIL", "fail"), 0),
            unknown = number(firstOf(assertionsObj, "UNKNOWN", "unknown"), 0),
            missing = number(assertionsObj["missing"], missingIdsRaw.size),
            missingAssertionIds = missingIds,
        )

        // Prior approvals (bounded, malformed entries omitted).
        val approvalsElement = raw["priorApprovals"]
        val approvalsRaw = approvalsElement as? JsonArray ?: JsonArray(emptyList())
        if (approvalsElement != null && approvalsElement !is JsonArray && approvalsElement !is JsonNull) {
            ctx.warnings += "priorApprovals was not an array; no approvals displayed."
        }
        val approvalsCapped = approvalsRaw.size > HandoffLimits.MAX_APPROVALS
        if (approvalsCapped) ctx.displayTruncated = true
        var malformedApprovals = 0
        val priorApprovals = mutableListOf<HandoffApproval>()
        for (element in approvalsRaw.take(HandoffLimits.MAX_APPROVALS)) {
            val item = element as? JsonObject
            if (item == null) {
                malformedApprovals += 1
                continue
            }
            priorApprovals += HandoffApproval(
                approvalId = requiredText(item["approvalId"], 128, ctx),
                kind = requiredText(item["kind"], 64, ctx),
                state = requiredText(item["state"], 64, ctx),
                choice = text(item["choice"], 128, ctx, required = false),
                decisionRef = text(item["decisionRef"], 128, ctx, required = false),
                approvalRev = requiredText(item["approvalRev"], 32, ctx),
                createdAt = text(item["createdAt"], 64, ctx, required = false),
                updatedAt = text(item["updatedAt"], 64, ctx, required = false),
            )
        }
        if (malformedApprovals > 0) {
            ctx.warnings += "$malformedApprovals malformed prior approval entr" +
                (if (malformedApprovals == 1) "y was" else "ies were") + " omitted."
        }
        val priorApprovalCount = maxOf(number(raw["priorApprovalCount"], priorApprovals.size), priorApprovals.size)
        if (priorApprovalCount > priorApprovals.size) {
            ctx.displayTruncated = true
            ctx.warnings += "Showing ${priorApprovals.size} of $priorApprovalCount prior approvals (bounded display)."
        }

        // Manifests (object + flat mirrors).
        val manifestsElement = raw["priorManifests"]
        val manifestsSource = manifestsElement as? JsonObject ?: JsonObject(emptyMap())
        if (manifestsElement != null && manifestsElement !is JsonObject && manifestsElement !is JsonNull) {
            ctx.warnings += "priorManifests was not an object; digest list used best-effort."
        }
        val digestSource = (manifestsSource["digests"] as? JsonArray)
            ?: (raw["priorManifestDigests"] as? JsonArray)
            ?: JsonArray(emptyList())
        val digestsCapped = digestSource.size > HandoffLimits.MAX_MANIFEST_DIGESTS
        if (digestsCapped) ctx.displayTruncated = true
        val manifestDigests = digestSource.take(HandoffLimits.MAX_MANIFEST_DIGESTS).map { element ->
            text(element, 128, ctx, required = false)
        }
        val manifestCount = maxOf(number(manifestsSource["count"] ?: raw["priorManifestCount"], manifestDigests.size), manifestDigests.size)
        val manifestTruncatedFlag = boolFlag(manifestsSource["truncated"])
        val manifestTruncated = manifestTruncatedFlag || manifestCount > manifestDigests.size || digestsCapped
        if (manifestTruncated) ctx.displayTruncated = true
        if (manifestCount > manifestDigests.size) {
            ctx.warnings += "Showing ${manifestDigests.size} of $manifestCount prior manifest digests (bounded display)."
        }

        // Instruction refs.
        val instructionElement = raw["instructionRefs"]
        val instructionSource = instructionElement as? JsonObject ?: JsonObject(emptyMap())
        if (instructionElement != null && instructionElement !is JsonObject && instructionElement !is JsonNull) {
            ctx.warnings += "instructionRefs was not an object; refs rendered best-effort."
        }
        val instructionRefs = HandoffInstructionRefs(
            prior = text(instructionSource["prior"], HandoffLimits.MAX_REF_CHARS, ctx, required = false),
            new = text(instructionSource["new"], HandoffLimits.MAX_REF_CHARS, ctx, required = false),
        )

        // Unresolved effects.
        val effectsElement = raw["unresolvedEffects"]
        val effectsRaw = effectsElement as? JsonArray ?: JsonArray(emptyList())
        if (effectsElement != null && effectsElement !is JsonArray && effectsElement !is JsonNull) {
            ctx.warnings += "unresolvedEffects was not an array; none displayed."
        }
        val effectsCapped = effectsRaw.size > HandoffLimits.MAX_UNRESOLVED_EFFECTS
        if (effectsCapped) ctx.displayTruncated = true
        val unresolvedEffects = effectsRaw.take(HandoffLimits.MAX_UNRESOLVED_EFFECTS).map { element ->
            text(element, HandoffLimits.MAX_REF_CHARS, ctx, required = false)
        }

        // Notices (mirror web ordering/bounds notices).
        if (effectsCapped) {
            ctx.warnings += "Showing the first ${HandoffLimits.MAX_UNRESOLVED_EFFECTS} of ${effectsRaw.size} unresolved effects (bounded display)."
        }
        if (missingIdsCapped) {
            ctx.warnings += "Showing the first ${HandoffLimits.MAX_MISSING_ASSERTIONS} of ${missingIdsRaw.size} missing assertion ids (bounded display)."
        }
        if (approvalsCapped) {
            ctx.warnings += "Approval list bounded to ${HandoffLimits.MAX_APPROVALS} entries for display."
        }
        if (digestsCapped) {
            ctx.warnings += "Manifest digest list bounded to ${HandoffLimits.MAX_MANIFEST_DIGESTS} entries for display."
        }

        val handoffId = requiredText(raw["handoffId"], 128, ctx)
        val taskId = text(raw["taskId"], 128, ctx, required = false)
        val fromRunId = requiredText(raw["fromRunId"], 128, ctx)
        val fromEpoch = requiredText(raw["fromEpoch"], 32, ctx)
        val fromGoalVersion = requiredText(raw["fromGoalVersion"], 32, ctx)
        val toRunId = requiredText(raw["toRunId"], 128, ctx)
        val toEpoch = requiredText(raw["toEpoch"], 32, ctx)
        val toGoalVersion = requiredText(raw["toGoalVersion"], 32, ctx)
        val priorWorkspaceRev = text(raw["priorWorkspaceRev"], 128, ctx, required = false)
        val priorBundleId = text(raw["priorBundleId"], 128, ctx, required = false)
        val priorBundleRef = text(raw["priorBundleRef"], 128, ctx, required = false)
        val priorArtifactRef = text(raw["priorArtifactRef"], 128, ctx, required = false)
        val priorBundleEligible = bundleEligible(raw["priorBundleEligible"])
        val priorBundleDigest = text(raw["priorBundleDigest"], 128, ctx, required = false)
        val handoffDigest = requiredText(raw["handoffDigest"], 128, ctx)
        val createdAt = requiredText(raw["createdAt"], 64, ctx)

        val rawTruncated = boolFlag(raw["truncated"])
        if (rawTruncated) {
            ctx.displayTruncated = true
            ctx.warnings += "The handoff summary is marked truncated; lists/refs may be incomplete."
        }
        if (manifestTruncatedFlag) {
            ctx.warnings += "The prior manifest list was marked truncated by the coordinator."
        }
        if (ctx.cutText) ctx.warnings += "Long handoff text fields were truncated for display."
        if (ctx.missingFields > 0) {
            ctx.warnings += "${ctx.missingFields} handoff field(s) were missing or malformed and displayed as —."
        }
        if (!currentRunId.isNullOrEmpty() && toRunId != DASH && toRunId != currentRunId) {
            ctx.warnings += "Handoff toRunId $toRunId differs from currentRunId $currentRunId; shown as advisory prior-run context only."
        }

        return RunHandoffView(
            handoffId = handoffId,
            taskId = taskId,
            fromRunId = fromRunId,
            fromEpoch = fromEpoch,
            fromGoalVersion = fromGoalVersion,
            toRunId = toRunId,
            toEpoch = toEpoch,
            toGoalVersion = toGoalVersion,
            priorWorkspaceRev = priorWorkspaceRev,
            priorBundleId = priorBundleId,
            priorBundleRef = priorBundleRef,
            priorArtifactRef = priorArtifactRef,
            priorBundleEligible = priorBundleEligible,
            priorBundleDigest = priorBundleDigest,
            assertions = assertions,
            priorApprovals = priorApprovals,
            priorApprovalCount = priorApprovalCount,
            manifests = HandoffManifests(
                count = manifestCount,
                digests = manifestDigests,
                truncated = manifestTruncated,
            ),
            instructionRefs = instructionRefs,
            unresolvedEffects = unresolvedEffects,
            handoffDigest = handoffDigest,
            createdAt = createdAt,
            truncated = ctx.displayTruncated,
            warnings = ctx.warnings,
        )
    }

    // MARK: - Render helpers (pure; unit-tested)

    fun summaryRows(handoff: RunHandoffView): List<HandoffSummaryRow> = listOf(
        HandoffSummaryRow("handoffId", handoff.handoffId),
        HandoffSummaryRow("fromRunId", handoff.fromRunId),
        HandoffSummaryRow("fromEpoch", handoff.fromEpoch),
        HandoffSummaryRow("fromGoalVersion", handoff.fromGoalVersion),
        HandoffSummaryRow("toRunId", handoff.toRunId),
        HandoffSummaryRow("toEpoch", handoff.toEpoch),
        HandoffSummaryRow("toGoalVersion", handoff.toGoalVersion),
        HandoffSummaryRow("priorWorkspaceRev", handoff.priorWorkspaceRev),
        HandoffSummaryRow("priorBundleEligible", handoff.priorBundleEligible),
        HandoffSummaryRow("priorApprovalCount", handoff.priorApprovalCount.toString()),
        HandoffSummaryRow("priorManifestCount", handoff.manifestCount.toString()),
        HandoffSummaryRow("unresolvedEffects", handoff.unresolvedEffectCount.toString()),
        HandoffSummaryRow("handoffDigest", handoff.handoffDigest),
        HandoffSummaryRow("createdAt", handoff.createdAt),
        HandoffSummaryRow("truncated", if (handoff.truncated) "true" else "false"),
    )

    fun badges(handoff: RunHandoffView): List<HandoffBadge> {
        val badges = mutableListOf(
            HandoffBadge("${handoff.fromRunId} → ${handoff.toRunId}", PresentationTone.INFO),
        )
        if (handoff.truncated) badges += HandoffBadge("truncated", PresentationTone.PENDING)
        badges += HandoffBadge("approvals: ${handoff.priorApprovalCount}", PresentationTone.NEUTRAL)
        badges += HandoffBadge("manifests: ${handoff.manifestCount}", PresentationTone.NEUTRAL)
        if (handoff.unresolvedEffectCount > 0) {
            badges += HandoffBadge("unresolved: ${handoff.unresolvedEffectCount}", PresentationTone.PENDING)
        }
        return badges
    }

    fun bundleRows(handoff: RunHandoffView): List<HandoffSummaryRow> = listOf(
        HandoffSummaryRow("priorBundleId", handoff.priorBundleId),
        HandoffSummaryRow("priorBundleRef", handoff.priorBundleRef),
        HandoffSummaryRow("priorArtifactRef", handoff.priorArtifactRef),
        HandoffSummaryRow("priorBundleDigest", handoff.priorBundleDigest),
        HandoffSummaryRow("priorWorkspaceRev", handoff.priorWorkspaceRev),
    )

    fun bundleEmpty(handoff: RunHandoffView): Boolean =
        handoff.priorBundleId == DASH && handoff.priorBundleRef == DASH

    fun assertionsText(assertions: HandoffAssertions): String =
        "total ${assertions.total} · PASS ${assertions.pass} · FAIL ${assertions.fail} · " +
            "UNKNOWN ${assertions.unknown} · missing ${assertions.missing}"

    fun approvalMainText(approval: HandoffApproval): String =
        "${approval.kind} · ${approval.state} · choice ${approval.choice} · ${approval.approvalId}"

    fun approvalDetailText(approval: HandoffApproval): String =
        "decisionRef ${approval.decisionRef} · approvalRev ${approval.approvalRev} · " +
            "created ${approval.createdAt} · updated ${approval.updatedAt}"

    fun approvalsHeading(handoff: RunHandoffView): String = "Prior approvals (${handoff.priorApprovalCount})"

    fun manifestsHeading(handoff: RunHandoffView): String = "Prior context manifests (${handoff.manifestCount})"

    fun manifestFallbackText(handoff: RunHandoffView): String =
        if (handoff.manifestCount > 0) {
            "No manifest digests available (count ${handoff.manifestCount})."
        } else {
            "No prior manifests recorded."
        }

    fun manifestTruncatedText(handoff: RunHandoffView): String =
        "Showing ${handoff.manifestDigests.size} of ${handoff.manifestCount} prior manifest digests."

    fun instructionRows(handoff: RunHandoffView): List<HandoffSummaryRow> = listOf(
        HandoffSummaryRow("prior", handoff.instructionRefs.prior),
        HandoffSummaryRow("new", handoff.instructionRefs.new),
    )

    fun unresolvedHeading(handoff: RunHandoffView): String =
        "Unresolved effects (${handoff.unresolvedEffectCount})"

    // MARK: - Defensive scalar parsing

    private fun firstOf(obj: JsonObject, vararg keys: String): JsonElement? {
        for (key in keys) {
            val value = obj[key]
            if (value != null && value !is JsonNull) return value
        }
        return null
    }

    private fun text(element: JsonElement?, maxChars: Int, ctx: Ctx, required: Boolean): String {
        val raw = when (element) {
            null, is JsonNull -> null
            is JsonPrimitive -> element.content.takeIf { it.isNotEmpty() }
            else -> null // objects/arrays are never dumped into display text
        }
        if (raw == null) {
            if (required) ctx.missingFields += 1
            return DASH
        }
        val sanitized = SafeText.stripControlCharacters(raw, keepNewlines = false)
        if (raw.length > maxChars || sanitized.length > maxChars) {
            ctx.displayTruncated = true
            ctx.cutText = true
            return sanitized.take(maxChars - 1) + "…"
        }
        return sanitized
    }

    private fun requiredText(element: JsonElement?, maxChars: Int, ctx: Ctx): String =
        text(element, maxChars, ctx, required = true)

    private fun number(element: JsonElement?, fallback: Int): Int {
        val primitive = element as? JsonPrimitive ?: return fallback
        if (primitive.isString) return fallback
        val value = primitive.doubleOrNull ?: return fallback
        if (!value.isFinite() || value < 0 || value > Int.MAX_VALUE) return fallback
        return floor(value).toInt()
    }

    private fun boolFlag(element: JsonElement?): Boolean {
        val primitive = element as? JsonPrimitive ?: return false
        return primitive.booleanOrNull == true
    }

    private fun bundleEligible(element: JsonElement?): String {
        if (element == null || element is JsonNull) return DASH
        val primitive = element as? JsonPrimitive ?: return DASH
        return primitive.booleanOrNull?.toString() ?: primitive.content.ifEmpty { DASH }
    }
}
