package com.seaway.guideassistant.naviindoor.core

import kotlin.math.*

/** A session-wide movement budget, independent of how often a reference is accepted. */
class RouteOdometry {
    var distance: Double? = null; private set
    private var anchor: VioObservation? = null
    private var lastAt = -1L
    fun rebase(observation: VioObservation?, meters: Double) {
        val valid = observation?.takeIf { it.usable(it.capturedAt) }
        anchor = valid; lastAt = valid?.capturedAt ?: -1
        distance = meters.takeIf { valid != null && it.isFinite() }
    }
    fun observe(observation: VioObservation?, at: Long): Double? {
        val old = anchor
        if (observation?.usable(at) != true || old == null || old.position!!.segment != observation.position!!.segment ||
            lastAt >= 0 && observation.capturedAt - lastAt !in 0..4000) {
            distance = null; anchor = null; lastAt = -1
            return null
        }
        if (observation.capturedAt <= lastAt) return distance
        val p = observation.position!!; val a = old.position
        val dx = p.x - a.x; val dy = p.y - a.y
        val dt = (observation.capturedAt - old.capturedAt) / 1000.0
        lastAt = observation.capturedAt
        if (hypot(dx, dy) > max(.35, dt * 3) || abs(p.z - a.z) > .6) {
            distance = null; anchor = null; return null
        }
        val norm = hypot(old.forwardX, old.forwardY)
        if (norm < .3) { distance = null; anchor = null; return null }
        val forward = (dx * old.forwardX + dy * old.forwardY) / norm
        val lateral = abs(dx * old.forwardY - dy * old.forwardX) / norm
        if (abs(forward) >= .06 && lateral <= max(.25, abs(forward) * 1.25)) {
            distance = distance?.plus(forward)?.coerceAtLeast(0.0)
            anchor = observation
        } else if (old.forwardX * observation.forwardX + old.forwardY * observation.forwardY < .8 * norm) {
            anchor = observation
        }
        return distance
    }
    fun permits(expected: Double?): Boolean {
        val measured = distance ?: return true
        if (expected == null) return true
        val tolerance = (expected * .12).coerceIn(.6, 1.5)
        return expected <= measured + tolerance
    }
}
