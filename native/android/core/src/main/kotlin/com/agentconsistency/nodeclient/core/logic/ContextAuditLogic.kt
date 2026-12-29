package com.agentconsistency.nodeclient.core.logic

import com.agentconsistency.nodeclient.core.api.ClientError
import com.agentconsistency.nodeclient.core.models.ContextManifestSummary

/**
 * One bounded Q6 read batch in server order (oldest first).
 *
 * `pages` counts the pages fetched in this batch; `maxPages` bounds each call
 * so a single request/refresh never walks the whole audit trail. A batch can
 * reach the cap with `hasMore=true`; the caller then offers "Load more" from
 * `nextCursor`. `cursorStuck` means the server reported `hasMore=true` but did
 * not return an advancing cursor (or repeated a cursor), so Load more is not
 * offered.
 */
data class ContextManifestBatch(
    val items: List<ContextManifestSummary> = emptyList(),
    val pages: Int = 0,
    val nextCursor: String = "",
    val hasMore: Boolean = false,
    val cursorStuck: Boolean = false,
) {
    /** The server's page had more data and a usable cursor for another "Load more". */
    val canLoadMore: Boolean
        get() = hasMore && nextCursor.isNotEmpty() && !cursorStuck
}

/**
 * Pure Q6 audit presentation and failure mapping.
 *
 * Only summary metadata is exposed: goal version, run/command references, plan
 * reference, P0/manifest digests, token estimate, renderer, counts and
 * timestamps. Raw manifest evidence references/contents, cookies and tokens are
 * never retained by the summary model and never displayed.
 */
object ContextAudit {
    /** Q6 page size used by the client; the coordinator accepts 1..100. */
    const val DEFAULT_LIMIT: Int = 100

    /** Bounded pages fetched per initial load / refresh / load-more batch. */
    const val MAX_PAGES_PER_BATCH: Int = 5

    /** Display order: the API returns insertion order (oldest first); the UI shows newest first. */
    fun newestFirst(items: List<ContextManifestSummary>): List<ContextManifestSummary> = items.asReversed()

    /**
     * Merge a newly loaded batch (oldest first, newer rows than the existing
     * ones because Q6 cursors advance forward in insertion order) into the
     * existing newest-first display list.
     */
    fun mergeNewestFirst(
        existingNewestFirst: List<ContextManifestSummary>,
        batchOldestFirst: List<ContextManifestSummary>,
    ): List<ContextManifestSummary> = batchOldestFirst.asReversed() + existingNewestFirst

    /** Text for the bounded-view notice shown when more records exist. */
    fun boundedNotice(
        loadedCount: Int,
        pagesLoaded: Int,
        hasMore: Boolean,
        canLoadMore: Boolean,
        pageSize: Int = DEFAULT_LIMIT,
    ): String? {
        if (!hasMore || loadedCount == 0) return null
        return if (canLoadMore) {
            "Bounded audit view: loaded $loadedCount record(s) from $pagesLoaded oldest-first page(s) × $pageSize; " +
                "more records exist beyond the fetched pages. Load more to fetch newer pages."
        } else {
            "Bounded audit view: loaded $loadedCount record(s) from $pagesLoaded page(s) × $pageSize; " +
                "the server reports more records but did not return an advancing cursor, so Load more is unavailable. Refresh or try again."
        }
    }

    /**
     * Map Q6 failures. A `403` usually means the reader is not the task
     * creator/claimant, or (in a trusted deployment) that the edge/web
     * allowlist does not expose `context-manifests` yet; a `404` can also mean
     * the route or task is not available. Neither exposes raw manifest contents
     * or credentials.
     */
    fun failure(error: ClientError): MutationFailure {
        val code = error.code.orEmpty()
        return when (code) {
            "FORBIDDEN" -> MutationFailure(
                title = "Context audit unavailable",
                message = "Not authorized to read context-manifest audit records (FORBIDDEN): ${error.message}",
                hint = "Q6 requires the task creator, a matching project claim, or the assigned node. In trusted deployments the web/edge allowlist must also expose GET /api/v1/tasks/{taskId}/context-manifests.",
                code = code,
                shouldRefresh = false,
            )

            "NOT_FOUND" -> MutationFailure(
                title = "Context audit unavailable",
                message = error.userFacingMessage,
                hint = "The task may have been removed, or the web/edge proxy does not expose GET /api/v1/tasks/{taskId}/context-manifests (dev mode proxies all /api/* routes).",
                code = code,
                shouldRefresh = false,
            )

            else -> MutationFailure(
                title = "Context audit unavailable",
                message = error.userFacingMessage,
                hint = error.recoverySuggestion,
                code = error.code,
                shouldRefresh = error.isRetryable || error.isStaleConflict,
            )
        }
    }
}
