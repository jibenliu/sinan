package com.agentconsistency.nodeclient.core.api

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import java.net.HttpURLConnection
import java.net.URL

data class HttpRequest(
    val method: String,
    val url: String,
    val headers: Map<String, String> = emptyMap(),
    val body: ByteArray? = null,
    val connectTimeoutMs: Int = 15_000,
    val readTimeoutMs: Int = 20_000,
)

data class HttpResponse(
    val statusCode: Int,
    val headers: Map<String, String> = emptyMap(),
    val data: ByteArray = ByteArray(0),
) {
    val contentType: String?
        get() = headers.entries.firstOrNull { it.key.equals("content-type", ignoreCase = true) }?.value
}

/**
 * Transport seam so API behavior, identity headers, idempotency keys and
 * error mapping can be tested without a network. The production implementation
 * ([LiveHttpTransport]) is a plain `HttpURLConnection` client: no third-party
 * HTTP library, no cookie jar, no cache and no automatic redirect following.
 */
interface HttpTransport {
    suspend fun send(request: HttpRequest): HttpResponse
}

/**
 * Production transport.
 *
 * - `instanceFollowRedirects = false`: the edge redirects unauthenticated
 *   requests to the IdP sign-in page; the API layer must surface that as
 *   "sign in required" instead of following it and receiving HTML.
 * - No `CookieHandler` is installed, so the trusted-mode `Cookie` header set
 *   explicitly by [NodeClientApi] is the only cookie source.
 * - `useCaches = false` and `Accept-Encoding: identity` keep responses
 *   uncached and unmangled.
 */
class LiveHttpTransport(
    private val connectTimeoutMs: Int = 15_000,
    private val readTimeoutMs: Int = 20_000,
) : HttpTransport {
    override suspend fun send(request: HttpRequest): HttpResponse = withContext(Dispatchers.IO) {
        var connection: HttpURLConnection? = null
        try {
            connection = (URL(request.url).openConnection() as HttpURLConnection).apply {
                requestMethod = request.method
                instanceFollowRedirects = false
                useCaches = false
                connectTimeout = if (request.connectTimeoutMs > 0) request.connectTimeoutMs else connectTimeoutMs
                readTimeout = if (request.readTimeoutMs > 0) request.readTimeoutMs else readTimeoutMs
                setRequestProperty("Accept-Encoding", "identity")
            }
            for ((name, value) in request.headers) {
                connection.setRequestProperty(name, value)
            }
            val body = request.body
            if (body != null) {
                connection.doOutput = true
                connection.setFixedLengthStreamingMode(body.size)
                connection.outputStream.use { it.write(body) }
            }
            val status = connection.responseCode
            val headers = mutableMapOf<String, String>()
            connection.headerFields?.forEach { (key, values) ->
                if (key != null && !values.isNullOrEmpty()) {
                    headers[key.lowercase()] = values.joinToString(", ")
                }
            }
            val stream = if (status in 300..399 || status in 200..299) connection.inputStream else connection.errorStream
            val data = try {
                stream?.use { it.readBytes() } ?: ByteArray(0)
            } catch (_: Exception) {
                ByteArray(0)
            }
            HttpResponse(statusCode = status, headers = headers, data = data)
        } catch (error: CancellationException) {
            throw error
        } catch (error: ClientError) {
            throw error
        } catch (error: Exception) {
            throw ClientError.fromException(error)
        } finally {
            connection?.disconnect()
        }
    }
}
