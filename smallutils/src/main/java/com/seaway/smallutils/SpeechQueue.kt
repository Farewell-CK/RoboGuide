package com.seaway.smallutils

/** All calls come from the main looper. A delayed reconnect must not replay old guidance. */
internal class SpeechQueue(
    private val now: () -> Long,
    private val reconnect: () -> Unit,
    private val submit: (String, Boolean) -> Boolean
) {
    private data class Message(val text: String, val interrupt: Boolean, val added: Long, val retry: Boolean)
    private val pending = java.util.ArrayDeque<Message>()
    private var ready = false
    private var connecting = false

    fun connect() {
        if (ready || connecting) return
        connecting = true
        reconnect()
    }

    fun prepared(success: Boolean) {
        connecting = false
        ready = success
        if (!success) pending.clear() else drain()
    }

    fun offer(text: String, interrupt: Boolean) {
        if (interrupt) pending.clear()
        pending.addLast(Message(text, interrupt, now(), false))
        if (ready) drain() else connect()
    }

    fun clear() = pending.clear()

    private fun drain() {
        while (ready && pending.isNotEmpty()) {
            val message = pending.removeFirst()
            if ((message.interrupt || message.retry) && now() - message.added > 1500L) continue
            if (submit(message.text, message.interrupt)) continue
            ready = false
            if (!message.retry) pending.addFirst(message.copy(retry = true))
            if (pending.isNotEmpty()) connect()
        }
    }
}
