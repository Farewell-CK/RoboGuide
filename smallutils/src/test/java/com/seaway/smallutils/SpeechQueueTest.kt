package com.seaway.smallutils

import org.junit.Assert.*
import org.junit.Test

class SpeechQueueTest {
    private var now = 0L
    private var connections = 0
    private var reject = true
    private val log = mutableListOf<String>()
    private val q = SpeechQueue({ now }, { connections++ }) { text, _ -> log.add(text); !reject }
    init { q.connect(); q.prepared(true) }

    @Test fun oneRetryAfterRejectedSpeak() {
        q.offer("a", true)
        assertEquals(2, connections)
        reject = false
        q.prepared(true)
        assertEquals(listOf("a","a"), log)
    }

    @Test fun newGuidanceReplacesPendingRetry() {
        q.offer("a", true)
        q.offer("b", true)
        reject = false
        q.prepared(true)
        assertEquals(listOf("a","b"), log)
    }

    @Test fun stopAndExpiredRetryNeverReplay() {
        q.offer("a", true)
        q.clear()
        q.prepared(true)
        q.offer("b", true)
        now += 2000
        q.prepared(true)
        assertEquals(listOf("a","b"), log)
    }

    @Test fun brokenEngineCannotLoopAndNextRequestCanReconnect() {
        q.offer("a", true)
        q.prepared(true)
        assertEquals(2, connections)
        q.offer("b", true)
        assertEquals(3, connections)
        reject = false
        q.prepared(true)
        assertEquals(listOf("a","a","b"), log)
    }
}
