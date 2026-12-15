package com.seaway.smallutils

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.speech.tts.UtteranceProgressListener
import android.speech.tts.TextToSpeech
import android.util.Log
import java.util.Locale
import java.util.UUID

/** Serialize initialization, shutdown, queue changes and engine callbacks on the main looper. */
object TtsUtils {
    private const val TAG = "TtsUtils"
    private val main = Handler(Looper.getMainLooper())
    private var context: Context? = null
    private var tts: TextToSpeech? = null
    private var generation = 0
    private val queue = SpeechQueue(SystemClock::elapsedRealtime, ::connect, ::submit)
    @Volatile var observer: ((String, String, String, String?) -> Unit)? = null
    private val utterances = mutableMapOf<String, String>()

    private fun onMain(block: () -> Unit) {
        if (Looper.myLooper() == main.looper) block() else main.post { block() }
    }

    private fun report(stage: String, id: String, detail: String? = null) {
        val text = utterances[id] ?: return
        if (stage == "completed" || stage == "failed" || stage == "interrupted") utterances.remove(id)
        try { observer?.invoke(stage, id, text, detail) } catch (_: Exception) { }
    }

    fun init(context: Context) = onMain {
        this.context = context.applicationContext
        queue.connect()
    }

    private fun releaseEngine() {
        generation++
        val old = tts
        tts = null
        runCatching { old?.stop() }
        runCatching { old?.shutdown() }
        utterances.keys.toList().forEach { report("interrupted", it, "engine_closed") }
    }

    private fun connect() {
        val app = context ?: return queue.prepared(false)
        releaseEngine()
        val ticket = generation
        try {
            tts = TextToSpeech(app) { status ->
                main.post {
                    if (ticket != generation) return@post
                    val engine = tts ?: return@post
                    val success = status == TextToSpeech.SUCCESS && runCatching {
                        if (engine.setLanguage(Locale.CHINA) < 0) engine.language = Locale.getDefault()
                        engine.setOnUtteranceProgressListener(progress) == TextToSpeech.SUCCESS
                    }.getOrDefault(false)
                    if (!success) Log.w(TAG, "TTS initialization failed, status=$status")
                    queue.prepared(success)
                }
            }
        } catch (error: RuntimeException) {
            Log.w(TAG, "TTS connection failed", error)
            queue.prepared(false)
        }
    }

    private val progress = object : UtteranceProgressListener() {
        override fun onStart(id: String?) { id?.let { onMain { report("started", it) } } }
        override fun onDone(id: String?) { id?.let { onMain { report("completed", it) } } }
        @Deprecated("Deprecated in Java")
        override fun onError(id: String?) { id?.let { onMain { report("failed", it) } } }
        override fun onError(id: String?, code: Int) { id?.let { onMain { report("failed", it, code.toString()) } } }
        override fun onStop(id: String?, interrupted: Boolean) {
            id?.let { onMain { report("interrupted", it, interrupted.toString()) } }
        }
    }

    fun speak(text: String, interrupt: Boolean = false) = onMain {
        if (text.isNotBlank()) queue.offer(text, interrupt)
    }

    fun stop() = onMain {
        queue.clear()
        runCatching { tts?.stop() }
    }

    private fun submit(text: String, interrupt: Boolean): Boolean {
        val id = UUID.randomUUID().toString()
        utterances[id] = text
        report("requested", id)
        val mode = if (interrupt) TextToSpeech.QUEUE_FLUSH else TextToSpeech.QUEUE_ADD
        val accepted = runCatching { tts?.speak(text, mode, null, id) == TextToSpeech.SUCCESS }.getOrDefault(false)
        if (!accepted) {
            report("failed", id, "speak_rejected")
            Log.w(TAG, "TTS rejected speech, dropping connection")
        }
        return accepted
    }

    fun shutdown() = onMain {
        queue.prepared(false)
        releaseEngine()
        context = null
    }
}
