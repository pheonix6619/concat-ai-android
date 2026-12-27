// SPDX-License-Identifier: AGPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Jareer Abdullah

package app.concat.editor.automation

import android.content.Context
import android.util.Log
import app.concat.editor.api.ConcatApi
import java.io.BufferedReader
import java.io.BufferedWriter
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketTimeoutException
import java.nio.charset.StandardCharsets
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.concurrent.CopyOnWriteArraySet
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import java.util.concurrent.atomic.AtomicLong
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import org.json.JSONObject

data class AutomationState(
    val running: Boolean = false,
    val address: String = "127.0.0.1:${AutomationServer.DEFAULT_PORT}",
    val token: String = "",
    val connected: Int = 0,
    val error: String? = null,
)

/**
 * Opt-in loopback JSON-RPC server mirroring desktop `concat-server`.
 *
 * Disabled by default. Binds strictly to `127.0.0.1`, requires a 128-bit
 * random token as the first JSON-RPC line (`method: "auth"`), compares tokens
 * in constant time, caps line size and concurrent connections, and backs off
 * after failed authentication attempts.
 */
class AutomationServer(
    private val appContext: Context,
    private val api: ConcatApi,
    private val scope: CoroutineScope,
    val port: Int = DEFAULT_PORT,
) {
    private val prefs = appContext.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
    private val running = AtomicBoolean(false)
    private val connectedCount = AtomicInteger(0)
    private val failedAuthAttempts = AtomicInteger(0)
    private val authBlockedUntilMs = AtomicLong(0L)
    private val clients = CopyOnWriteArraySet<BufferedWriter>()
    private val random = SecureRandom()

    @Volatile private var serverSocket: ServerSocket? = null
    @Volatile private var executor: ExecutorService? = null
    @Volatile private var currentToken: String = loadOrMintToken()

    private val _state = MutableStateFlow(
        AutomationState(
            running = false,
            address = "127.0.0.1:$port",
            token = currentToken,
            connected = 0,
        ),
    )
    val state: StateFlow<AutomationState> = _state

    init {
        scope.launch {
            api.rawEvents.collect { event ->
                if (running.get() && clients.isNotEmpty()) {
                    broadcast(event.toString())
                }
            }
        }
    }

    fun start() {
        AutomationService.start(appContext)
    }

    fun stop() {
        stopServerOnly()
        AutomationService.stop(appContext)
    }

    internal fun startServerOnly() {
        if (!running.compareAndSet(false, true)) return
        _state.update { it.copy(error = null) }
        val pool = Executors.newCachedThreadPool()
        executor = pool
        pool.execute {
            try {
                val loopback = InetAddress.getByName("127.0.0.1")
                val socket = ServerSocket(port, BACKLOG, loopback)
                serverSocket = socket
                val bound = "127.0.0.1:${socket.localPort}"
                _state.update { it.copy(running = true, address = bound, error = null) }
                Log.i(TAG, "automation server listening on $bound")
                while (running.get()) {
                    val client = try {
                        socket.accept()
                    } catch (error: Exception) {
                        if (!running.get()) break
                        Log.w(TAG, "accept failed: ${error.message}")
                        Thread.sleep(100)
                        continue
                    }
                    if (connectedCount.get() >= MAX_CONNECTIONS) {
                        refuseAndClose(client, "busy", "too many connected clients")
                        continue
                    }
                    pool.execute { handleClient(client) }
                }
            } catch (error: Exception) {
                Log.e(TAG, "automation server failed to start", error)
                running.set(false)
                _state.update { it.copy(running = false, error = error.message ?: "could not start server") }
            } finally {
                closeSocket()
            }
        }
    }

    internal fun stopServerOnly() {
        if (!running.compareAndSet(true, false)) return
        closeSocket()
        clients.forEach { writer ->
            runCatching { writer.close() }
        }
        clients.clear()
        executor?.shutdownNow()
        executor = null
        connectedCount.set(0)
        _state.update { it.copy(running = false, connected = 0, error = null) }
        Log.i(TAG, "automation server stopped")
    }

    fun setEnabled(enabled: Boolean) {
        if (enabled) start() else stop()
    }

    fun regenerateToken(): String {
        val next = mintToken()
        currentToken = next
        prefs.edit().putString(KEY_TOKEN, next).apply()
        failedAuthAttempts.set(0)
        authBlockedUntilMs.set(0L)
        _state.update { it.copy(token = next) }
        return next
    }

    private fun handleClient(socket: Socket) {
        var writer: BufferedWriter? = null
        var seated = false
        try {
            socket.soTimeout = AUTH_TIMEOUT_MS
            val reader = BufferedReader(InputStreamReader(socket.getInputStream(), StandardCharsets.UTF_8))
            writer = BufferedWriter(OutputStreamWriter(socket.getOutputStream(), StandardCharsets.UTF_8))

            val authLine = readBoundedLine(reader, MAX_AUTH_LINE_CHARS) ?: return
            if (!authenticate(authLine, writer)) return

            socket.soTimeout = 0
            clients += writer
            seated = true
            val count = connectedCount.incrementAndGet()
            _state.update { it.copy(connected = count) }

            while (running.get()) {
                val line = readBoundedLine(reader, MAX_LINE_CHARS) ?: break
                if (line.isBlank()) continue
                val response = dispatch(line)
                synchronized(writer) {
                    writer.write(response)
                    writer.newLine()
                    writer.flush()
                }
            }
        } catch (_: SocketTimeoutException) {
            Log.w(TAG, "client timed out before authenticating")
        } catch (error: Exception) {
            if (running.get()) {
                Log.w(TAG, "client disconnected: ${error.message}")
            }
        } finally {
            writer?.let { clients -= it }
            if (seated) {
                val count = connectedCount.decrementAndGet().coerceAtLeast(0)
                _state.update { it.copy(connected = count) }
            }
            runCatching { socket.close() }
        }
    }

    private fun authenticate(line: String, writer: BufferedWriter): Boolean {
        val now = System.currentTimeMillis()
        if (now < authBlockedUntilMs.get()) {
            writeLine(writer, rpcError(JSONObject.NULL, "unauthorized", "too many failed attempts"))
            return false
        }
        val msg = runCatching { JSONObject(line) }.getOrNull()
        val id = msg?.opt("id") ?: JSONObject.NULL
        val method = msg?.optString("method")
        val presented = msg?.optJSONObject("params")?.optString("token")
            ?: msg?.optString("token").orEmpty()

        val expectedBytes = currentToken.toByteArray(StandardCharsets.UTF_8)
        val presentedBytes = presented.toByteArray(StandardCharsets.UTF_8)
        val ok = method == "auth" && presentedBytes.isNotEmpty() && MessageDigest.isEqual(expectedBytes, presentedBytes)
        if (!ok) {
            val fails = failedAuthAttempts.incrementAndGet()
            val delayMs = (500L shl (fails - 1).coerceAtMost(5)).coerceAtMost(10_000L)
            authBlockedUntilMs.set(now + delayMs)
            writeLine(writer, rpcError(id, "unauthorized", "unauthorized"))
            return false
        }
        failedAuthAttempts.set(0)
        authBlockedUntilMs.set(0L)
        writeLine(writer, JSONObject().put("jsonrpc", "2.0").put("id", id).put("result", JSONObject().put("ok", true)).toString())
        return true
    }

    private fun dispatch(line: String): String {
        val request = runCatching { JSONObject(line) }.getOrNull()
            ?: return rpcError(JSONObject.NULL, "invalid", "invalid JSON")
        val hasEnvelope = request.has("jsonrpc") || request.has("id")
        val id = if (request.has("id")) request.opt("id") else JSONObject.NULL
        val method = request.optString("method")
        if (method.isEmpty()) {
            return rpcError(id, "invalid", "missing method")
        }
        val call = if (request.has("params") && request.optJSONObject("params") != null) {
            JSONObject(request.getJSONObject("params").toString()).put("method", method)
        } else {
            JSONObject(request.toString()).apply {
                remove("jsonrpc")
                remove("id")
            }
        }
        val rawReply = runCatching { api.engine.call(call.toString()) }
            .getOrElse { error ->
                return rpcError(id, "failed", error.message ?: "engine call failed")
            }
        if (!hasEnvelope) return rawReply
        val parsed = runCatching { JSONObject(rawReply) }.getOrNull()
            ?: return rpcError(id, "failed", "malformed engine reply")
        val envelope = JSONObject().put("jsonrpc", "2.0").put("id", id)
        if (parsed.has("error")) {
            envelope.put("error", parsed.get("error"))
        } else {
            envelope.put("result", parsed.opt("result") ?: JSONObject())
        }
        return envelope.toString()
    }

    private fun broadcast(json: String) {
        for (writer in clients) {
            try {
                synchronized(writer) {
                    writer.write(json)
                    writer.newLine()
                    writer.flush()
                }
            } catch (_: Exception) {
                clients -= writer
            }
        }
    }

    private fun refuseAndClose(socket: Socket, code: String, message: String) {
        runCatching {
            val writer = BufferedWriter(OutputStreamWriter(socket.getOutputStream(), StandardCharsets.UTF_8))
            writeLine(writer, rpcError(JSONObject.NULL, code, message))
            socket.close()
        }
    }

    private fun writeLine(writer: BufferedWriter, line: String) {
        synchronized(writer) {
            writer.write(line)
            writer.newLine()
            writer.flush()
        }
    }

    private fun readBoundedLine(reader: BufferedReader, maxChars: Int): String? {
        val builder = StringBuilder()
        while (true) {
            val ch = reader.read()
            if (ch == -1) return if (builder.isEmpty()) null else builder.toString()
            if (ch == '\n'.code) return builder.toString().trimEnd('\r')
            if (builder.length >= maxChars) {
                throw IllegalArgumentException("line too long")
            }
            builder.append(ch.toChar())
        }
    }

    private fun closeSocket() {
        runCatching { serverSocket?.close() }
        serverSocket = null
    }

    private fun loadOrMintToken(): String {
        val saved = prefs.getString(KEY_TOKEN, null)
        if (saved != null && saved.length >= 20) return saved
        val fresh = mintToken()
        prefs.edit().putString(KEY_TOKEN, fresh).apply()
        return fresh
    }

    private fun mintToken(): String {
        val bytes = ByteArray(16)
        random.nextBytes(bytes)
        return bytes.joinToString("") { "%02x".format(it) }
    }

    private fun rpcError(id: Any?, code: String, message: String): String =
        JSONObject()
            .put("jsonrpc", "2.0")
            .put("id", id ?: JSONObject.NULL)
            .put("error", JSONObject().put("code", code).put("message", message))
            .toString()

    companion object {
        private const val TAG = "concat-automation"
        private const val PREFS_NAME = "concat_automation"
        private const val KEY_TOKEN = "token"
        const val DEFAULT_PORT = 7420
        private const val BACKLOG = 8
        private const val MAX_CONNECTIONS = 8
        private const val AUTH_TIMEOUT_MS = 5_000
        private const val MAX_AUTH_LINE_CHARS = 4 * 1024
        private const val MAX_LINE_CHARS = 4 * 1024 * 1024
    }
}
