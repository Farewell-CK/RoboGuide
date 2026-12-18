package com.seaway.guideassistant.naviindoor.core
import kotlin.math.*
data class LocalizationMotion(val at: Long, val steps: Int = 0, val heading: Double? = null, val vio: VioObservation? = null)
enum class StartupState { preparing, slow, moved, searching, confirming, ambiguous, located }
data class StartupUpdate(val state: StartupState, val candidates: List<LocationCandidate> = emptyList(),
                         val best: LocationCandidate? = null, val confirmations: Int = 0, val required: Int = 2,
                         val elapsedMs: Long = 0, val stationaryExtension: Boolean = false)
/** Reference preparation is never a position observation. Slow startup frames require independent proof of stillness. */
class IndoorStartupSession {
    private val tracker = IndoorLocationTracker(10_000)
    private var previous: LocalizationMotion? = null
    fun interrupt() { tracker.reset(); previous = null }
    fun observe(vector: List<Double>, references: List<LocationReference>, local: Map<String, GeometryEvidence>,
                captured: LocalizationMotion, finished: LocalizationMotion, preparationPerformed: Boolean = false): StartupUpdate {
        val elapsed = finished.at - captured.at
        fun discard(state: StartupState): StartupUpdate { interrupt(); return StartupUpdate(state, elapsedMs = elapsed) }
        if (preparationPerformed) return discard(StartupState.preparing)
        val a = captured.vio; val b = finished.vio
        val poses = a?.usable(captured.at) == true && b?.usable(finished.at) == true && a.position!!.segment == b.position!!.segment
        val translation = if (poses) sqrt((a!!.position!!.x-b!!.position!!.x).pow(2)+(a.position.y-b.position.y).pow(2)+(a.position.z-b.position.z).pow(2)) else null
        val heading = if (captured.heading?.isFinite() == true && finished.heading?.isFinite() == true)
            abs(relativeHeading(captured.heading, finished.heading)) else null
        if ((translation ?: 0.0) > .35 || finished.steps-captured.steps > 1 || (heading ?: 0.0) > 45)
            return discard(StartupState.moved)
        val stationary = poses && translation!! <= .20 && captured.steps == finished.steps && heading != null && heading <= 12
        val valid = elapsed in 0..3500 || elapsed in 3501..8000 && stationary
        if (!valid) return discard(StartupState.slow)
        previous?.let { old ->
            val p = old.vio; val q = captured.vio
            val translated = p?.usable(old.at) == true && q?.usable(captured.at) == true && p.position!!.segment == q.position!!.segment &&
                hypot(p.position.x-q.position.x, p.position.y-q.position.y) > .35
            if (translated || captured.steps-old.steps > 1) tracker.reset()
        }
        val candidates = tracker.observe(vector, references, local, captured.at)
        previous = captured.takeIf { tracker.confirmations > 0 }
        val state = when {
            candidates.isNotEmpty() -> StartupState.located
            tracker.ambiguous -> StartupState.ambiguous
            tracker.confirmations > 0 -> StartupState.confirming
            else -> StartupState.searching
        }
        val best = tracker.best
        return StartupUpdate(state, candidates, best, tracker.confirmations,
            3, elapsed, elapsed > 3500)
    }
}
