package com.seaway.guideassistant.naviindoor.core

import kotlin.math.abs

data class AdaptiveUpdate(val anchor: Int, val target: Int, val decision: MatchDecision,
                          val hypotheses: List<PositionHypothesis>, val corrected: Boolean = false,
                          val turnReady: Boolean = false, val motionSupportedIndex: Int? = null,
                          val motionDetail: RouteMotionDetail? = null, val turnDistanceMeters: Double? = null)

enum class TravelEvidence(val permits: Boolean) {
    vio(true), routeDistance(true), stepsAndHorizontalVio(true), steps(true),
    recordedDistanceShort(false), verticalDrift(false), movingBackwards(false),
    sidewaysMotion(false), forwardDistanceShort(false), poseOrStepsMissing(false)
}

data class RouteMotionDetail(val forwardMeters: Double?, val lateralMeters: Double?, val verticalMeters: Double?,
                             val routeMeters: Double?, val expectedRouteMeters: Double?, val requiredLegMeters: Double,
                             val newSteps: Int, val evidence: TravelEvidence, val targetTurn: Turn)

/** Confirms route order from full-frame similarity, heading and travel since the last accepted point. */
class AdaptiveRouteProgress(private val points: List<Waypoint>, initialIndex: Int = 0, private val strictIndoor: Boolean = false) {
    private val motion = VioRouteGate()
    private val odometry = RouteOdometry()
    private var anchor = initialIndex - 1
    private var target = initialIndex
    private var metricOrigin = initialIndex
    private var acceptedAt = -1L
    private var acceptedSteps = 0
    private var anchorVioSegment: String? = null
    private var lastAt = -1L
    private var pending = -1
    private var count = 0
    private var relocalizing = false
    private var cornerReachedAt = -1L

    fun interrupt() { pending = -1; count = 0; relocalizing = false; cornerReachedAt = -1L }
    fun requestRelocalization() { interrupt(); relocalizing = true }
    private fun expected(index: Int): Double? = if (index == metricOrigin) 0.0 else recordedDistance(points, metricOrigin, index)
    private fun routeLimit(window: Int): Int {
        val base = forwardLimit(points, target)
        if (strictIndoor || base == target) return base
        return (target + 1..minOf(target + window, points.lastIndex))
            .takeWhile { waypointThreshold(points, it) < .8 }.lastOrNull() ?: target
    }
    fun candidates(vector: List<Double>, heading: Double): List<Int> {
        if (target !in points.indices) return emptyList()
        val ranked = (maxOf(0, anchor - 8)..routeLimit(3)).filter { waypointSimilarity(vector, points[it], heading) >= .45 }
            .sortedByDescending { waypointSimilarity(vector, points[it], heading) }
        return (listOf(target, anchor) + ranked).filter { it in points.indices }.distinct().take(5)
    }

    @Suppress("UNUSED_PARAMETER") // Local observations may still be supplied by diagnostic callers.
    fun observe(scores: Map<Int, Double>, local: Map<Int, GeometryEvidence>, at: Long, heading: Double,
                steps: Int, vio: VioObservation?): AdaptiveUpdate {
        var candidates = emptyList<PositionHypothesis>()
        var turnReady = false
        var movedTo: Int? = null
        var motionDetail: RouteMotionDetail? = null
        var turnDistance: Double? = null
        fun result(reason: MatchReason, index: Int? = null, required: Int = 2, corrected: Boolean = false) =
            AdaptiveUpdate(anchor, target, MatchDecision(reason, count, required, index), candidates, corrected,
                turnReady, movedTo, motionDetail, turnDistance)
        if (target !in points.indices || at <= lastAt || lastAt >= 0 && at - lastAt < 350)
            return result(MatchReason.repeatedFrame)
        if (lastAt >= 0 && at - lastAt > 6000) { pending = -1; count = 0 }
        lastAt = at

        val currentTurn = points[target].turn
        val routeHeading = when {
            anchor < 0 -> heading
            currentTurn != Turn.straight -> turnApproachHeading(points, target)
            else -> points[anchor].heading
        }
        val displacement = motion.evaluate(vio, at, relativeHeading(routeHeading, heading))
        val validPose = vio?.takeIf { it.usable(at) }
        if (anchor >= 0 && validPose != null && anchorVioSegment != validPose.position?.segment) anchorVioSegment = null
        val distance = odometry.observe(vio, at)
        val newSteps = (steps - acceptedSteps).coerceAtLeast(0)
        fun score(index: Int) = scores[index]?.takeIf { it.isFinite() } ?: -1.0
        fun aligned(index: Int) = abs(relativeHeading(heading, points[index].heading)) <= 35
        fun advanceThreshold(index: Int) = visualWaypointThreshold(points, index)
        fun legMeters(index: Int) = recordedDistance(points, anchor, index)
        fun requiredLeg(index: Int) = if (index == target && currentTurn != Turn.straight)
            legMeters(index)?.let { maxOf(.35, it * .70) } ?: .55
            else movementThreshold(legMeters(index), index - target)
        fun travelEvidence(index: Int): TravelEvidence {
            val required = requiredLeg(index)
            val budgetOk = odometry.permits(expected(index))
            if (budgetOk && displacement.permits(required)) return TravelEvidence.vio
            val routeMeters = expected(index)
            if (budgetOk && index == target && routeMeters != null && distance != null && displacement.reliable &&
                distance >= routeMeters + .25 && displacement.forwardMeters >= -.05) return TravelEvidence.routeDistance

            val adjacent = index == target
            val turnApproach = adjacent && currentTurn != Turn.straight
            val direction = if (turnApproach) routeHeading else points[index].heading
            val closeHeading = abs(relativeHeading(heading, direction)) <= 25
            val smallBudgetDifference = routeMeters != null && distance != null && routeMeters - distance <= .95
            // Preserve the cumulative guard when the distance estimate is healthy and the mismatch is large.
            val canUseLegEvidence = budgetOk || smallBudgetDifference || displacement.verticalMeters > .45
            if (adjacent && index < points.lastIndex && closeHeading && score(index) >= .90 && newSteps >= 2 &&
                canUseLegEvidence && displacement.supportsHorizontalTravel(if (turnApproach) required else maxOf(.28, required * .72))) {
                return TravelEvidence.stepsAndHorizontalVio
            }
            val readyForSteps = !displacement.reliable || anchorVioSegment == null
            val minimumSteps = if (turnApproach) maxOf(2, kotlin.math.ceil(required / .55).toInt()) else 1
            if (budgetOk && adjacent && newSteps >= minimumSteps &&
                (readyForSteps || (!turnApproach && displacement.permits(.12)))) return TravelEvidence.steps
            if (!budgetOk) return TravelEvidence.recordedDistanceShort
            if (displacement.supportsHorizontalTravel(required) && !displacement.permits(required)) return TravelEvidence.verticalDrift
            if (displacement.reliable && displacement.forwardMeters < -.12) return TravelEvidence.movingBackwards
            if (displacement.reliable && displacement.lateralMeters > maxOf(.25, displacement.forwardMeters * 1.25))
                return TravelEvidence.sidewaysMotion
            return if (displacement.reliable) TravelEvidence.forwardDistanceShort else TravelEvidence.poseOrStepsMissing
        }
        fun traveled(index: Int) = travelEvidence(index).permits
        fun distanceToTurn(from: Int, next: Int, walked: Double): Double? {
            if (from < 0) return null
            val turn = (next..points.lastIndex).firstOrNull { points[it].turn != Turn.straight } ?: return null
            return recordedDistance(points, from, turn)?.minus(walked)?.coerceAtLeast(0.0)
        }
        if (anchor >= 0) {
            val along = displacement.forwardMeters.takeIf { displacement.reliable }?.coerceAtLeast(0.0) ?: 0.0
            turnDistance = distanceToTurn(anchor, target, along)
            val evidence = travelEvidence(target)
            motionDetail = RouteMotionDetail(displacement.forwardMeters.takeIf { displacement.reliable },
                displacement.lateralMeters.takeIf { displacement.reliable }, displacement.verticalMeters.takeIf { displacement.reliable },
                distance, expected(target), requiredLeg(target), newSteps, evidence, currentTurn)
            if (currentTurn != Turn.straight) {
                val incoming = abs(relativeHeading(heading, routeHeading)) <= 40
                val outgoing = turnConfirmed(currentTurn, routeHeading, points[target].heading, heading)
                val seesCorner = score(target) >= advanceThreshold(target)
                // A route with only a post-turn view can still cue a measured, nearly completed approach.
                val reachedKnownCorner = legMeters(target) != null && turnDistance?.let { it <= .45 } == true &&
                    displacement.permits(requiredLeg(target)) && score(anchor) >= .78
                if (evidence.permits && (incoming || outgoing) && (seesCorner || incoming && reachedKnownCorner)) cornerReachedAt = at
                turnReady = cornerReachedAt >= 0 && at - cornerReachedAt <= 7000
            }
        }
        val window = if (!strictIndoor && acceptedAt >= 0 && at - acceptedAt > 5000 && displacement.permits(1.5)) 6 else 3
        val limit = if (acceptedAt < 0 || relocalizing) target else routeLimit(window)
        fun reaches(index: Int): Boolean {
            if (acceptedAt < 0) return true
            if (relocalizing && index == target && waypointThreshold(points, index) < .8 &&
                score(index) - score(anchor) >= .06) return true
            if (index == target && currentTurn != Turn.straight) {
                return turnConfirmed(currentTurn, routeHeading, points[index].heading, heading) && turnReady
            }
            return traveled(index)
        }
        val visuallyMatched = (target..limit).filter { aligned(it) && score(it) >= advanceThreshold(it) }
        val reachable = visuallyMatched.filter {
            reaches(it) && (it == target || score(it) >= maxOf(.85, score(target) + .05))
        }
        var index = reachable.firstOrNull()
        if (index == null && acceptedAt >= 0 && !relocalizing && waypointThreshold(points, target) < .8) {
            val earlier = (maxOf(0, anchor - 8) until anchor)
                .filter { aligned(it) && score(it) >= .85 && (it + 1..anchor).all { j -> waypointThreshold(points, j) < .8 } }
                .sortedByDescending { score(it) }
            val best = earlier.firstOrNull()
            if (best != null && score(best) - maxOf(score(anchor), score(target), earlier.getOrNull(1)?.let(::score) ?: -1.0) >= .08)
                index = best
        }

        val visible = (reachable + listOfNotNull(index) + listOf(anchor).filter { it in points.indices && score(it) >= .45 }).distinct()
        val weights = visible.map { kotlin.math.exp(10 * (score(it) - 1)) }
        val total = weights.sum()
        candidates = visible.zip(weights).map { (i, w) -> PositionHypothesis(i, w / total) }.sortedByDescending { it.weight }
        if (index == null) {
            pending = -1; count = 0
            val currentMatch = visuallyMatched.firstOrNull()
            return if (currentMatch != null && !reaches(currentMatch)) result(MatchReason.waitingMovement, currentMatch)
                else result(MatchReason.belowThreshold, target)
        }

        val required = if (index != target || index == points.lastIndex || relocalizing) 3 else 2
        count = if (pending == index) count + 1 else 1
        pending = index
        if (count < required || acceptedAt >= 0 && at - acceptedAt < 800)
            return result(MatchReason.confirming, index, required)

        val corrected = index < anchor
        val usedLegFallback = !corrected && acceptedAt >= 0 && travelEvidence(index) == TravelEvidence.stepsAndHorizontalVio
        movedTo = index.takeIf { acceptedAt >= 0 && !corrected && traveled(index) }
        val routeMeters = expected(index)
        if (routeMeters == null) {
            metricOrigin = index
            odometry.rebase(validPose, 0.0)
        } else if (acceptedAt < 0 || corrected || relocalizing || distance == null || usedLegFallback && !odometry.permits(routeMeters)) {
            odometry.rebase(validPose, routeMeters)
        }
        anchor = index; target = index + 1; acceptedAt = at; acceptedSteps = steps
        anchorVioSegment = validPose?.position?.segment
        val nextHeading = if (target in points.indices && points[target].turn != Turn.straight)
            turnApproachHeading(points, target) else points[index].heading
        motion.accept(validPose, relativeHeading(nextHeading, heading))
        turnDistance = distanceToTurn(anchor, target, 0.0)
        turnReady = false
        val accepted = result(MatchReason.accepted, index, required, corrected)
        interrupt()
        return accepted
    }
}
