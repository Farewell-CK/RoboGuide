package com.seaway.guideassistant.naviindoor.core

import kotlin.math.*

enum class VioState { initializing, tracking, recovering, unavailable }

/** The segment changes after every camera bind or estimator reset. Never compare two segments. */
data class VioPosition(val segment: String, val x: Double, val y: Double, val z: Double) {
    fun valid() = segment.isNotBlank() && listOf(x, y, z).all { it.isFinite() }
}

data class VioObservation(val capturedAt: Long, val state: VioState, val position: VioPosition? = null,
                          val forwardX: Double = 0.0, val forwardY: Double = 0.0, val features: Int = 0) {
    fun usable(at: Long) = state == VioState.tracking && position?.valid() == true && features >= 20 &&
        abs(at - capturedAt) <= 120 && forwardX.isFinite() && forwardY.isFinite()
    val description: String get() = when (state) {
        VioState.initializing -> "移动感知：正在准备，保持手机朝前"
        VioState.tracking -> "移动感知：已就绪"
        VioState.recovering -> "移动感知：正在恢复，暂用图像与计步"
        VioState.unavailable -> "移动感知：暂用图像与计步"
    }
}

data class VioMovement(val reliable: Boolean, val forwardMeters: Double = 0.0,
                       val lateralMeters: Double = 0.0, val verticalMeters: Double = 0.0) {
    fun permits(requiredMeters: Double): Boolean = reliable && forwardMeters >= requiredMeters &&
        lateralMeters <= maxOf(.25, forwardMeters * 1.25) && verticalMeters <= .45

    /** Walking evidence corroborates forward motion when VIO's height drifts. */
    fun supportsHorizontalTravel(requiredMeters: Double): Boolean = reliable &&
        forwardMeters >= requiredMeters && lateralMeters <= maxOf(.40, forwardMeters * 1.5)
}

/** Each accepted reference consumes net forward displacement, not accumulated hand jitter or old steps. */
class VioRouteGate {
    private var anchor: VioObservation? = null
    private var last: VioObservation? = null
    private var continuous = 0

    fun accept(observation: VioObservation?, routeOffsetDegrees: Double = 0.0) {
        val pose = observation?.takeIf { it.usable(it.capturedAt) }
        val angle = Math.toRadians(routeOffsetDegrees)
        // Compass increases clockwise, whereas +Z rotation in VIO increases counterclockwise.
        anchor = pose?.copy(forwardX = cos(angle) * pose.forwardX - sin(angle) * pose.forwardY,
            forwardY = sin(angle) * pose.forwardX + cos(angle) * pose.forwardY)
        last = pose
        continuous = if (anchor == null) 0 else 1
    }

    fun evaluate(observation: VioObservation?, at: Long, routeOffsetDegrees: Double = 0.0): VioMovement {
        if (observation?.usable(at) != true) {
            // A later valid pose establishes a new baseline. Do not spend movement from before a gap.
            anchor = null; last = null; continuous = 0
            return VioMovement(false)
        }
        val p = observation.position!!
        val previous = last
        val a = anchor
        if (a == null || previous == null || a.position!!.segment != p.segment ||
            observation.capturedAt - previous.capturedAt !in 0..4000) {
            accept(observation, routeOffsetDegrees)
            return VioMovement(false)
        }
        if (observation.capturedAt <= previous.capturedAt) return VioMovement(false)
        val dt = (observation.capturedAt - previous.capturedAt) / 1000.0
        val previousPosition = previous.position!!
        val increment = hypot(p.x - previousPosition.x, p.y - previousPosition.y)
        if (increment > maxOf(.35, dt * 3.0) || abs(p.z - previousPosition.z) > maxOf(.30, dt * 2)) {
            accept(observation, routeOffsetDegrees)
            return VioMovement(false)
        }
        last = observation; continuous++
        val norm = hypot(a.forwardX, a.forwardY)
        if (continuous < 2 || norm < .3) return VioMovement(false)
        val dx = p.x - a.position!!.x
        val dy = p.y - a.position.y
        val forward = (dx * a.forwardX + dy * a.forwardY) / norm
        val lateral = abs(dx * a.forwardY - dy * a.forwardX) / norm
        return VioMovement(true, forward, lateral, abs(p.z - a.position.z))
    }
}

/** Recorded metric spacing is optional; old routes retain bounded local skips using a conservative motion budget. */
fun recordedDistance(points: List<Waypoint>, from: Int, to: Int): Double? {
    if (from < 0 || to <= from || to > points.lastIndex) return null
    var total = 0.0
    for (i in from + 1..to) {
        val distance = points[i].distanceFromPrevious?.takeIf { it.isFinite() && it in .05..30.0 } ?: return null
        total += distance
    }
    return total
}

fun movementThreshold(distance: Double?, skipped: Int = 0): Double =
    distance?.let { (it * .55).coerceIn(.22, 12.0) } ?: (.22 + skipped * .65)

fun recordingDistance(a: VioPosition?, b: VioPosition?): Double? =
    if (a?.valid() != true || b?.valid() != true || a.segment != b.segment) null
    else hypot(b.x - a.x, b.y - a.y).takeIf { it in .05..30.0 && abs(b.z - a.z) <= 1.5 }
