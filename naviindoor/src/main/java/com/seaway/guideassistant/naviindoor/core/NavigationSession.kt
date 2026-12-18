package com.seaway.guideassistant.naviindoor.core

enum class NavigationPhase { orienting, navigating, arrived, stopped }
enum class RouteCaptureMode { native, flutterMedium }
data class NavigationUpdate(val text: String, val target: Int, val accepted: Int,
                            val phase: NavigationPhase, val decision: MatchDecision? = null,
                            val scores: Map<Int, Double> = emptyMap(), val limit: Int = target,
                            val localEvidence: Map<Int, GeometryEvidence>? = null,
                            val hypotheses: List<PositionHypothesis> = emptyList(), val turnReady: Boolean? = null,
                            val guideMode: OutdoorGuideMode? = null, val motionSupportedIndex: Int? = null,
                            val motionDetail: RouteMotionDetail? = null, val turnDistanceMeters: Double? = null)

class NavigationSession(path: IndoorPath, val destination: String, private val visualMovementFallback: Boolean = false) {
    val path = path.copy(waypoints = inferTurns(path.waypoints)).also { it.validate() }
    var phase = NavigationPhase.orienting; private set
    var target = 0; private set
    private val tracker = WaypointTracker()
    private val adaptive = AdaptiveRouteProgress(this.path.waypoints, strictIndoor = true)
    private val adaptiveGuidance = OutdoorGuidance(this.path.waypoints)
    private var enhanced = false
    fun verificationCandidates(vector: List<Double>, heading: Double) = adaptive.candidates(vector, heading)
    private var manualMovement = 0
    var captureMode = RouteCaptureMode.native; private set
    private var startMismatches = 0
    private var automaticCompatibilityTried = false
    private var acceptedFrame: List<Double>? = null
    private val vioGate = VioRouteGate()
    private var acceptedSteps = 0
    private var acceptedManualMovement = 0

    fun useCaptureMode(mode: RouteCaptureMode) {
        require(target == 0)
        captureMode = mode
        startMismatches = 0
        automaticCompatibilityTried = true
        tracker.interrupt()
    }

    fun tryLegacyCapture(update: NavigationUpdate): Boolean {
        if (automaticCompatibilityTried || captureMode != RouteCaptureMode.native ||
            phase != NavigationPhase.navigating || target != 0) return false
        startMismatches = if (update.decision?.reason == MatchReason.belowThreshold &&
            (!enhanced || (update.scores[0] ?: 1.0) < visualWaypointThreshold(path.waypoints, 0))) startMismatches + 1 else 0
        if (startMismatches < 4) return false
        useCaptureMode(RouteCaptureMode.flutterMedium)
        return true
    }
    fun confirmPosition() { manualMovement++; tracker.interrupt(); adaptive.requestRelocalization() }
    fun interrupt() { tracker.interrupt(); adaptive.interrupt(); adaptiveGuidance.reset() }
    fun stop() { phase = NavigationPhase.stopped; interrupt() }
    fun orient(heading: Double?): NavigationUpdate {
        if (phase != NavigationPhase.orienting) return update(guidance())
        if (departureAligned(heading, path.waypoints.first().heading)) {
            phase = NavigationPhase.navigating
            return update("开始导航")
        }
        val delta = heading?.let { relativeHeading(it, path.waypoints.first().heading) }
        return update(if (delta == null) "请停下，等待方向信息"
                      else (if (delta > 0) "停下，向右调整" else "停下，向左调整"))
    }
    internal fun outdoorTurnRecoveryTarget(embedding: List<Double>, heading: Double): Int? {
        if (!visualMovementFallback || phase != NavigationPhase.navigating || target == 0) return null
        val points = path.waypoints
        val turnIndex = (target + 1..minOf(target + 2, points.lastIndex - 1)).firstOrNull {
            points[it].turn != Turn.straight
        } ?: return null
        if (points[target].turn != Turn.straight) return null
        val turn = points[turnIndex]
        if (!turnConfirmed(turn.turn, points[turnIndex - 1].heading, turn.heading, heading)) return null
        val turnScore = cosine(embedding, turn.embedding)
        val previousScore = (target until turnIndex).maxOf { cosine(embedding, points[it].embedding) }
        return turnIndex.takeIf { turnScore >= .80 && turnScore - previousScore >= .06 }
    }

    fun observe(embedding: List<Double>, capturedAt: Long, steps: Int, heading: Double?, vio: VioObservation? = null,
                local: Map<Int, GeometryEvidence>? = null): NavigationUpdate {
        if (local == null) return observeAt(embedding, capturedAt, steps, heading, target, vio)
        return observeRoute(embedding, capturedAt, steps, heading, vio, local)
    }

    fun observeRoute(embedding: List<Double>, capturedAt: Long, steps: Int, heading: Double?,
                     vio: VioObservation?, local: Map<Int, GeometryEvidence> = emptyMap()): NavigationUpdate {
        enhanced = true
        if (phase != NavigationPhase.navigating) return update(guidance())
        if (heading == null || !heading.isFinite() || !usableEmbedding(embedding)) {
            interrupt(); return update("请停下，正在定位", MatchDecision(MatchReason.invalid)).copy(guideMode = OutdoorGuideMode.stop)
        }
        val points = path.waypoints
        val scores = points.associate { it.sequence to waypointSimilarity(embedding, it, heading) }
        val result = adaptive.observe(scores, local, capturedAt, heading, steps, vio)
        target = result.target
        if (target >= points.size) {
            phase = NavigationPhase.arrived
            return update("到达目的地", result.decision, scores).copy(localEvidence = local, hypotheses = result.hypotheses)
        }
        val base = update("", result.decision, scores, forwardLimit(points, target)).copy(localEvidence = local, hypotheses = result.hypotheses, turnReady = result.turnReady, motionSupportedIndex = result.motionSupportedIndex,
            motionDetail = result.motionDetail, turnDistanceMeters = result.turnDistanceMeters)
        val guide = adaptiveGuidance.update(target, result.anchor, result.corrected, base, heading, capturedAt)
        return base.copy(text = guide.text, guideMode = guide.mode)
    }

    internal fun observeOutdoorTurn(embedding: List<Double>, capturedAt: Long, steps: Int, heading: Double,
                                   turnIndex: Int): NavigationUpdate =
        observeAt(embedding, capturedAt, steps, heading, turnIndex)

    private fun observeAt(embedding: List<Double>, capturedAt: Long, steps: Int, heading: Double?,
                          matchTarget: Int, vio: VioObservation? = null): NavigationUpdate {
        if (phase != NavigationPhase.navigating) return update(guidance())
        val points = path.waypoints
        val point = points[matchTarget]
        val scores = points.associate { it.sequence to cosine(embedding, it.embedding) }
        var limit = forwardLimit(points, matchTarget)
        val movement = if (vio != null) vioGate.evaluate(vio, capturedAt) else null
        // VIO is authoritative while tracking. Temporary fallbacks use the nearest view; measured motion bounds local skips.
        if (vio != null) {
            limit = (matchTarget..limit).takeWhile { index ->
                index == matchTarget || (movement?.reliable == true &&
                    movement.permits(movementThreshold(recordedDistance(points, target - 1, index), index - target)))
            }.lastOrNull() ?: matchTarget
        }
        val turned = matchTarget > 0 && turnConfirmed(point.turn, points[matchTarget - 1].heading, point.heading, heading)
        val visualMovement = vio?.usable(capturedAt) != true && visualMovementFallback && target > 0 && heading != null &&
            kotlin.math.abs(relativeHeading(heading, point.heading)) <= 25 &&
            (scores[target] ?: -1.0) >= maxOf(.80, waypointThreshold(points, target)) &&
            (scores[target] ?: -1.0) - (scores[target - 1] ?: 1.0) >= .04 &&
            acceptedFrame?.let { cosine(it, embedding) < .97 } == true
        val movementOverride = if (vio == null) null else manualMovement > acceptedManualMovement ||
            if (vio.usable(capturedAt)) movement?.permits(movementThreshold(recordedDistance(points, target - 1, matchTarget))) == true
            else steps > acceptedSteps
        val decision = tracker.observe(matchTarget, scores, waypointThreshold(points, matchTarget), capturedAt, limit,
                                       steps + manualMovement, turned, visualMovement, movementOverride)
        if (!decision.accepted) return update(if (decision.reason == MatchReason.waitingMovement) {
            if (vio != null) "正在核对行走进度，请保持手机朝前，沿已确认的通道慢行。" else decision.message
        } else guidance(), decision, scores, limit)
        acceptedFrame = embedding.toList()
        acceptedSteps = steps; acceptedManualMovement = manualMovement
        vioGate.accept(vio)
        target = decision.candidate!! + 1
        if (target == points.size) {
            phase = NavigationPhase.arrived
            return update("到达目的地", decision, scores, limit)
        }
        return update(guidance(), decision, scores, limit)
    }
    fun guidance(): String {
        if (phase == NavigationPhase.arrived) return "到达目的地"
        if (phase == NavigationPhase.stopped) return "导航已结束。"
        val point = path.waypoints[target]
        if (point.turn != Turn.straight) return (if (point.turn == Turn.left) "前方左转" else "前方右转")
        if (target == path.waypoints.lastIndex) return "前方到达目的地"
        return "直行"
    }
    private fun update(text: String, decision: MatchDecision? = null, scores: Map<Int, Double> = emptyMap(), limit: Int = target) =
        NavigationUpdate(text, target, target, phase, decision, scores, limit)
}

/** Directed route graph: reverse travel requires a recording in that direction. */
fun planRoute(paths: List<IndoorPath>, startId: String, endId: String): IndoorPath? {
    if (startId == endId) return null
    data class Entry(val node: String, val distance: Int, val segments: List<IndoorPath>)
    val queue = java.util.PriorityQueue<Entry>(compareBy { it.distance })
    val visited = mutableSetOf<String>()
    queue.add(Entry(startId, 0, emptyList()))
    while (queue.isNotEmpty()) {
        val item = queue.remove()
        if (!visited.add(item.node)) continue
        if (item.node == endId) {
            val first = item.segments.first()
            val points = item.segments.flatMap { segment -> inferTurns(segment.waypoints).mapIndexed { i, w -> w.copy(decision = w.decision || i == 0 || i == segment.waypoints.lastIndex) } }.mapIndexed { index, w -> w.copy(sequence = index) }
            return first.copy(name = item.segments.joinToString(" → ") { it.name }, endId = endId, waypoints = points)
        }
        paths.filter { it.startId == item.node && it.waypoints.size >= 2 }.forEach {
            queue.add(Entry(it.endId, item.distance + it.waypoints.size, item.segments + it))
        }
    }
    return null
}
