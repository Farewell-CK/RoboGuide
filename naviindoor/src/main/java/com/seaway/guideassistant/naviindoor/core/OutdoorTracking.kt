package com.seaway.guideassistant.naviindoor.core

import com.seaway.guideassistant.naviindoor.data.*
import kotlin.math.*

/** Bounded local progression: appearance is checked against walking evidence, never a free +8 search. */
class OutdoorProgress(val points: List<Waypoint>, initialIndex: Int = 0) {
    var target = initialIndex.coerceIn(0, points.lastIndex); private set
    var phase = NavigationPhase.navigating; private set
    var anchor = initialIndex - 1; private set
    var corrected = false; private set
    private var observedAt = -1L
    private var candidate = -1
    private var count = 0
    private var lastEligibleAt = -1L
    private var acceptedAt = -1L
    private var acceptedSteps = 0
    private var acceptedFrame: List<Double>? = null
    private var correctionCandidate = -1
    private var correctionCount = 0
    private var correctionAt = -1L
    private val vioGate = VioRouteGate()
    private val adaptive = AdaptiveRouteProgress(points, initialIndex)
    fun interrupt() { candidate = -1; count = 0; lastEligibleAt = -1; correctionCount = 0; correctionAt = -1; adaptive.interrupt() }
    fun verificationCandidates(vector: List<Double>, heading: Double) = adaptive.candidates(vector, heading)
    fun observe(vector: List<Double>, at: Long, heading: Double, steps: Int = 0, vio: VioObservation? = null,
                local: Map<Int, GeometryEvidence>? = null): NavigationUpdate {
        corrected = false
        if (phase == NavigationPhase.arrived) return NavigationUpdate("", target, target, phase)
        if (local != null) {
            val scores = points.associate { it.sequence to waypointSimilarity(vector, it, heading) }
            val result = adaptive.observe(scores, local, at, heading, steps, vio)
            anchor = result.anchor; target = result.target; corrected = result.corrected
            if (target >= points.size) phase = NavigationPhase.arrived
            return NavigationUpdate("", target, target, phase, result.decision, scores,
                minOf(points.lastIndex, target + 3), local, result.hypotheses, result.turnReady, motionSupportedIndex = result.motionSupportedIndex, motionDetail = result.motionDetail, turnDistanceMeters = result.turnDistanceMeters)
        }
        val scores = points.associate { it.sequence to cosine(vector, it.embedding) }
        fun result(reason: MatchReason, winner: Int? = null, limit: Int = target, required: Int = 2): NavigationUpdate =
            NavigationUpdate("", target, target, phase, MatchDecision(reason, count, required, winner), scores, limit)
        if (at <= observedAt || (observedAt >= 0 && at - observedAt < 350))
            return result(MatchReason.repeatedFrame)
        observedAt = at
        if (!usableEmbedding(vector) || !heading.isFinite()) { interrupt(); return result(MatchReason.invalid) }
        val moved = (steps - acceptedSteps).coerceAtLeast(0)
        val movement = if (vio != null) vioGate.evaluate(vio, at) else null
        fun stepsNeeded(index: Int): Int {
            if (anchor < 0) return 0
            val old = points[anchor].recordedSteps
            val next = points[index].recordedSteps
            return if (old != null && next != null && next > old) (next - old).coerceIn(1, 30)
                else 1 + 2 * (index - target).coerceAtLeast(0)
        }
        var limit = if (anchor < 0) target else minOf(target + 2, points.lastIndex)
        if (vio != null && anchor >= 0) {
            limit = (target..limit).takeWhile { index ->
                index == target || (movement?.reliable == true &&
                    movement.permits(movementThreshold(recordedDistance(points, anchor, index), index - target)))
            }.lastOrNull() ?: target
        }
        val turn = (maxOf(1, target)..limit).firstOrNull { points[it].turn != Turn.straight }
        if (turn != null && !turnConfirmed(points[turn].turn, points[turn - 1].heading, points[turn].heading, heading))
            limit = minOf(limit, turn - 1)
        // Correct a recent overestimate locally after three consistent observations.
        if (anchor > 0 && (scores[anchor] ?: -1.0) < .65) {
            val earlier = (maxOf(0, anchor - 2) until anchor).filter {
                abs(relativeHeading(heading, points[it].heading)) <= 30 && (scores[it] ?: -1.0) >= .82
            }.maxByOrNull { scores[it]!! }
            if (earlier != null) {
                correctionCount = if (correctionCandidate == earlier && correctionAt >= 0 && at - correctionAt <= 4000)
                    correctionCount + 1 else 1
                correctionCandidate = earlier
                correctionAt = at
                if (correctionCount >= 3) {
                    anchor = earlier; target = earlier + 1; acceptedAt = at; acceptedSteps = steps
                    acceptedFrame = vector.toList(); corrected = true
                    vioGate.accept(vio)
                    interrupt()
                    return result(MatchReason.accepted, earlier)
                }
                return result(MatchReason.confirming, earlier)
            } else correctionCount = 0
        } else correctionCount = 0
        if (limit < target) { interrupt(); return result(MatchReason.belowThreshold) }
        val eligible = (target..limit).filter {
            abs(relativeHeading(heading, points[it].heading)) <= 35 &&
                (scores[it] ?: -1.0) >= waypointThreshold(points, it)
        }
        if (eligible.isEmpty()) { interrupt(); return result(MatchReason.belowThreshold, limit = limit) }
        // Prefer the nearest near-best view: tiny score fluctuations must not select a farther point.
        val bestScore = eligible.maxOf { scores[it]!! }
        val winner = eligible.first { scores[it]!! >= bestScore - .025 }
        val turnInPlace = points[winner].turn != Turn.straight && winner == target &&
            turnConfirmed(points[winner].turn, points[winner - 1].heading, points[winner].heading, heading)
        val visualChange = anchor >= 0 && winner == target && (scores[winner] ?: -1.0) >= .75 &&
            (scores[winner] ?: -1.0) - (scores[anchor] ?: 1.0) >= .06 &&
            acceptedFrame?.let { cosine(it, vector) < .96 } == true &&
            acceptedAt >= 0 && at - acceptedAt >= 1500
        val vioMoved = movement?.reliable == true &&
            movement.permits(movementThreshold(recordedDistance(points, anchor, winner), winner - target))
        val permitted = anchor < 0 || turnInPlace || if (vio?.usable(at) == true) vioMoved
            else moved >= stepsNeeded(winner) || visualChange
        if (!permitted || (acceptedAt >= 0 && at - acceptedAt < 800)) {
            interrupt(); return result(MatchReason.waitingMovement, winner, limit)
        }
        if (acceptedFrame?.let { cosine(it, vector) >= .997 } == true && !turnInPlace && !vioMoved) {
            interrupt(); return result(MatchReason.repeatedFrame, winner, limit)
        }
        val required = if (!vioMoved && moved < stepsNeeded(winner) && !turnInPlace && anchor >= 0) 3 else 2
        if (candidate != winner || lastEligibleAt < 0 || at - lastEligibleAt > 6000) { candidate = winner; count = 0 }
        lastEligibleAt = at
        count++
        if (count < required) return result(MatchReason.confirming, winner, limit, required)
        acceptedFrame = vector.toList(); acceptedAt = at; acceptedSteps = steps
        vioGate.accept(vio)
        anchor = winner; target = winner + 1
        if (target == points.size) phase = NavigationPhase.arrived
        val update = result(MatchReason.accepted, winner, limit, required)
        interrupt()
        return update
    }
}

data class RouteFix(val route: OutdoorRoute, val index: Int, val score: Double, val heading: Double, val referenceId: String? = null)
data class RouteSelection(val fix: RouteFix?, val confirming: Boolean = false, val ambiguous: Boolean = false,
                          val bestScore: Double? = null)

/** Find a recorded starting area, or reacquire a distinctive point partway along a route. */
class OutdoorRouteLocator(private val routes: List<OutdoorRoute>, private val allowMidroute: Boolean = false) {
    private var pending: RouteFix? = null
    private var lastAt = -1L
    private var confirmations = 0
    fun reset() { pending = null; lastAt = -1; confirmations = 0 }
    @Suppress("UNUSED_PARAMETER")
    fun observe(vector: List<Double>, heading: Double, at: Long, position: RoutePosition? = null,
                profileVectors: Map<String, List<Double>>? = null, verifiedStarts: Map<String, GeometryEvidence>? = null): RouteSelection {
        if (!usableEmbedding(vector) || !heading.isFinite()) { reset(); return RouteSelection(null) }
        if (lastAt >= 0 && at - lastAt < 350) return RouteSelection(null, confirming = pending != null)
        val previousAt = lastAt
        lastAt = at
        val ranked = routes.mapNotNull { route ->
            val routeVector = if (profileVectors == null) vector else profileVectors[route.encodingProfile] ?: return@mapNotNull null
            val path = compactOutdoorPath(route.path)
            val candidates = path.waypoints.filter { allowMidroute || it.sequence == 0 }.flatMap { point ->
                (listOf(WaypointView(point.id, point.embedding, point.heading)) + point.views.orEmpty()).mapNotNull { view ->
                    if (abs(relativeHeading(heading, view.heading)) > 45) null else
                        RouteFix(route, point.sequence, cosine(routeVector, view.embedding), view.heading, view.id)
                }
            }.toMutableList()
            val startFarAway = position?.takeIf { it.valid() }?.let { current ->
                route.startPosition?.takeIf { it.valid() }?.let { start ->
                    distanceMeters(current, start) > maxOf(150.0, current.accuracyMeters + start.accuracyMeters.toDouble())
                }
            } == true
            if (!startFarAway) route.startViews.orEmpty().forEach { view ->
                if (abs(relativeHeading(heading, view.heading)) <= 45)
                    candidates.add(RouteFix(route, 0, cosine(routeVector, view.embedding), view.heading, view.referenceId))
            }
            candidates.filter { !startFarAway || it.index > 2 }.maxByOrNull { it.score }
                ?.takeIf { it.score >= if (it.index <= 2) .78 else .82 }
        }.sortedByDescending { it.score }
        val best = ranked.firstOrNull()
        if (best == null) { pending = null; return RouteSelection(null) }
        if (ranked.getOrNull(1)?.let { best.score - it.score < .05 } == true) {
            pending = null; confirmations = 0; return RouteSelection(null, ambiguous = true, bestScore = best.score)
        }
        val previous = pending
        pending = best
        val continuous = previous != null && previous.route.path.id == best.route.path.id &&
            abs(previous.index - best.index) <= 2 && previousAt >= 0 && at - previousAt <= 6000
        confirmations = if (continuous) confirmations + 1 else 1
        val required = 2
        if (confirmations >= required) return RouteSelection(best, bestScore = best.score)
        return RouteSelection(null, confirming = true, bestScore = best.score)
    }
}

fun distanceMeters(a: RoutePosition, b: RoutePosition): Double {
    val lat = Math.toRadians(b.latitude - a.latitude)
    val lon = Math.toRadians(b.longitude - a.longitude)
    val x = sin(lat / 2).pow(2) + cos(Math.toRadians(a.latitude)) * cos(Math.toRadians(b.latitude)) * sin(lon / 2).pow(2)
    return 6371000 * 2 * asin(sqrt(x.coerceIn(0.0, 1.0)))
}

/** Recording saves only changed frames, at 3 s normally and 1 s around a turn. */
class OutdoorCapturePolicy {
    private var savedAt = -1L
    private var heading = 0.0
    private var fingerprint: List<Double>? = null
    private var turnUntil = -1L
    fun reset() { savedAt = -1; fingerprint = null; turnUntil = -1 }
    fun shouldSave(at: Long, currentHeading: Double, pixels: List<Double>, markedTurn: Boolean): Boolean {
        require(pixels.isNotEmpty() && pixels.all(Double::isFinite) && currentHeading.isFinite())
        val delta = if (savedAt < 0) 0.0 else abs(relativeHeading(heading, currentHeading))
        if (markedTurn || delta >= 20) turnUntil = at + 3000
        val interval = if (at <= turnUntil) 1000 else 3000
        if (savedAt >= 0 && at - savedAt < interval) return false
        val difference = fingerprint?.takeIf { it.size == pixels.size }?.let { old ->
            pixels.indices.sumOf { abs(pixels[it] - old[it]) } / pixels.size
        } ?: 1.0
        if (savedAt >= 0 && difference < .035 && delta < 12 && !markedTurn) return false
        savedAt = at; heading = currentHeading; fingerprint = pixels.toList()
        return true
    }
}
