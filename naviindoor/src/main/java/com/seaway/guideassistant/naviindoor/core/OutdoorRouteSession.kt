package com.seaway.guideassistant.naviindoor.core

import java.util.Locale
import kotlin.math.abs

fun normalizedShopText(text: String): String =
    text.lowercase(Locale.ROOT).filter { it.isLetterOrDigit() }

/** POI branch suffixes describe an address, not the visible storefront lettering. */
fun storefrontName(text: String): String =
    text.substringBefore('(').substringBefore('（').substringBefore('·').trim()

private fun editDistance(a: String, b: String): Int {
    var previous = IntArray(b.length + 1) { it }
    for (i in a.indices) {
        val current = IntArray(b.length + 1)
        current[0] = i + 1
        for (j in b.indices) current[j + 1] = minOf(current[j] + 1, previous[j + 1] + 1,
            previous[j] + if (a[i] == b[j]) 0 else 1)
        previous = current
    }
    return previous[b.length]
}

enum class SignMatch { none, exact, possible }
fun shopSignMatch(expected: String, observed: String): SignMatch {
    val key = normalizedShopText(storefrontName(expected))
    if (key.length < 2) return SignMatch.none
    val lines = observed.lines().map(::normalizedShopText).filter(String::isNotBlank)
    if (lines.any { it.contains(key) }) return SignMatch.exact
    // One OCR substitution in a name of four or more characters requires two observations.
    if (key.length >= 4 && lines.any { line ->
        line.length >= key.length && (0..line.length - key.length).any { start ->
            editDistance(key, line.substring(start, start + key.length)) <= 1
        }
    }) return SignMatch.possible
    return SignMatch.none
}
fun shopSignMatches(expected: String, observed: String): Boolean = shopSignMatch(expected, observed) == SignMatch.exact

enum class DoorReason { view, heading, sign, signPossible, confirming, arrived }
data class DoorUpdate(val score: Double?, val confirmations: Int, val arrived: Boolean,
                      val reason: DoorReason, val signSeen: Boolean = false)

/** The user can look up at the sign, then return to the entrance. Both frames stay fresh. */
class OutdoorDoorConfirmation(private val references: List<List<Double>>, private val sign: String) {
    private var lastAt = -1L
    private var lastSignFrame = -1L
    private var signSeenAt = -1L
    private var possibleAt = -1L
    private var confirmations = 0
    fun reset() {
        lastAt = -1; lastSignFrame = -1; signSeenAt = -1; possibleAt = -1; confirmations = 0
    }
    fun observe(vector: List<Double>, text: String, at: Long, heading: Double?, targetHeading: Double,
                minScore: Double = .80, maxHeadingDelta: Double = 60.0): DoorUpdate {
        if (lastSignFrame >= 0 && at <= lastSignFrame)
            return DoorUpdate(null, confirmations, false, DoorReason.confirming)
        lastSignFrame = at
        when (shopSignMatch(sign, text)) {
            SignMatch.exact -> { signSeenAt = at; possibleAt = -1 }
            SignMatch.possible -> {
                if (possibleAt >= 0 && at - possibleAt in 600..15_000) signSeenAt = at
                possibleAt = at
            }
            SignMatch.none -> possibleAt = -1
        }
        val seen = signSeenAt >= 0 && at - signSeenAt in 0..45_000
        val score = references.map { cosine(vector, it) }.filter(Double::isFinite).maxOrNull()
        val reason = when {
            score == null || score < minScore -> DoorReason.view
            heading == null || !heading.isFinite() || abs(relativeHeading(heading, targetHeading)) > maxHeadingDelta -> DoorReason.heading
            !seen -> if (possibleAt >= 0) DoorReason.signPossible else DoorReason.sign
            else -> null
        }
        if (reason != null) {
            confirmations = 0; lastAt = -1
            return DoorUpdate(score, 0, false, reason, seen)
        }
        if (lastAt >= 0 && at - lastAt < 600)
            return DoorUpdate(score, confirmations, false, DoorReason.confirming, seen)
        if (lastAt < 0 || at - lastAt > 15_000) confirmations = 0
        lastAt = at
        confirmations = (confirmations + 1).coerceAtMost(2)
        val arrived = confirmations >= 2
        return DoorUpdate(score, confirmations, arrived, if (arrived) DoorReason.arrived else DoorReason.confirming, seen)
    }
}

/** Collapse near-identical stationary captures while preserving turns and the final entrance view. */
fun compactOutdoorPath(path: IndoorPath): IndoorPath {
    val source = referenceAreas(path)
    val kept = mutableListOf(source.waypoints.first())
    for (point in source.waypoints.drop(1)) {
        val previous = kept.last()
        val duplicate = point.views.isNullOrEmpty() && previous.views.isNullOrEmpty() &&
            (recordedDistance(source.waypoints, previous.sequence, point.sequence)?.let { it <= 2.0 } ?: true) &&
            point.turn == Turn.straight && previous.turn == Turn.straight &&
            abs(relativeHeading(previous.heading, point.heading)) < 15 &&
            cosine(previous.embedding, point.embedding) >= .985
        if (!duplicate) kept.add(point)
        else if (point == source.waypoints.last() && kept.size > 1) kept[kept.lastIndex] = point
    }
    if (kept.size == 1) kept.add(source.waypoints.last())
    return path.copy(waypoints = kept.mapIndexed { i, w ->
        w.copy(sequence = i, distanceFromPrevious = if (i == 0) null
            else recordedDistance(source.waypoints, kept[i - 1].sequence, w.sequence))
    })
}

data class OutdoorRouteUpdate(val text: String, val accepted: Int, val total: Int,
                              val arrived: Boolean = false, val score: Double? = null,
                              val doorReason: DoorReason? = null, val matchedIndex: Int? = null,
                              val threshold: Double? = null, val routeReason: MatchReason? = null,
                              val doorConfirmations: Int = 0, val guideMode: OutdoorGuideMode? = null,
                              val hypotheses: List<PositionHypothesis> = emptyList(), val local: GeometryEvidence? = null,
                              val motionDetail: RouteMotionDetail? = null, val turnDistanceMeters: Double? = null)

class OutdoorRouteSession(path: IndoorPath, expectedSign: String,
                          doorReferences: List<List<Double>>? = null, doorHeading: Double? = null,
                          initialIndex: Int = 0) {
    val path = compactOutdoorPath(path)
    private val points = inferTurns(this.path.waypoints)
    private val progress = OutdoorProgress(points, initialIndex)
    private val guidance = OutdoorGuidance(points)
    private val finalHeading = doorHeading ?: path.waypoints.last().heading
    private val explicitDoor = doorReferences.orEmpty().filter(::usableEmbedding)
    private val door = OutdoorDoorConfirmation(explicitDoor.ifEmpty { listOf(path.waypoints.last().embedding) }, expectedSign)
    private var entranceViewAt: Long? = null
    val shouldReadSign get() = progress.phase == NavigationPhase.arrived || nearEntrance()
    private fun nearEntrance() = progress.target >= maxOf(2, points.size - 9)
    fun interrupt() { progress.interrupt(); guidance.reset(); door.reset(); entranceViewAt = null }
    fun confirmMovement() { progress.interrupt() } // Compatibility only; outdoor progress has no manual movement gate.
    fun verificationCandidates(vector: List<Double>, heading: Double) = progress.verificationCandidates(vector, heading)
    fun observe(vector: List<Double>, text: String, at: Long, steps: Int, heading: Double?, vio: VioObservation? = null,
                local: Map<Int, GeometryEvidence>? = null): OutdoorRouteUpdate {
        if (heading == null || !heading.isFinite() || !usableEmbedding(vector)) {
            interrupt()
            return OutdoorRouteUpdate("请停下｜画面或朝向不可用，保持手机朝前，等待恢复。", progress.target, points.size,
                guideMode = OutdoorGuideMode.stop)
        }
        if (progress.phase == NavigationPhase.arrived) {
            return doorUpdate(door.observe(vector, text, at, heading, finalHeading, minScore = .80), .80)
        }
        if (nearEntrance() && explicitDoor.isNotEmpty()) {
            val minimum = .85
            val final = door.observe(vector, text, at, heading, finalHeading, minScore = minimum, maxHeadingDelta = 35.0)
            if ((final.score ?: -1.0) >= minimum && abs(relativeHeading(heading, finalHeading)) <= 35) entranceViewAt = at
            if (final.arrived || entranceViewAt?.let { at - it in 0..20_000 } == true)
                return doorUpdate(final, minimum)
        }
        val previousTarget = progress.target
        val update = progress.observe(vector, at, heading, steps, vio, local)
        val matched = update.decision?.candidate ?: previousTarget
        val score = update.scores[matched]
        if (update.phase == NavigationPhase.arrived) {
            door.reset()
            return OutdoorRouteUpdate("已接近店门，请停下，缓慢上抬后摄识别店名。", points.size, points.size,
                guideMode = OutdoorGuideMode.entrance)
        }
        val guide = guidance.update(progress, update, heading, at)
        return OutdoorRouteUpdate(guide.text, progress.target, points.size, score = score,
            matchedIndex = matched, threshold = if (local == null) waypointThreshold(points, matched) else visualWaypointThreshold(points, matched),
            routeReason = update.decision?.reason, guideMode = guide.mode,
            hypotheses = update.hypotheses, local = local?.get(matched), motionDetail = update.motionDetail,
            turnDistanceMeters = update.turnDistanceMeters)
    }

    private fun doorUpdate(final: DoorUpdate, threshold: Double): OutdoorRouteUpdate {
        val hint = when (final.reason) {
            DoorReason.view -> if (final.signSeen) "店名已识别，请将镜头放回店门入口，保持稳定。"
                else "请停留，将后摄缓慢上抬看店名，再放回店门入口。"
            DoorReason.heading -> "店门视角偏转较大，请将后摄朝向店门中央。"
            DoorReason.sign -> "尚未读到店名，请停留并缓慢上抬后摄；持续无法识别时可补采店门与招牌。"
            DoorReason.signPossible -> "店名文字不够清晰，请保持镜头稳定，我再识别一次。"
            DoorReason.confirming -> "店名已识别，正在确认店门，请保持镜头稳定。"
            DoorReason.arrived -> "已找到目标店铺入口，请停下并核对实际入口。"
        }
        return OutdoorRouteUpdate(hint, progress.target, points.size, final.arrived, final.score,
            final.reason, threshold = threshold, doorConfirmations = final.confirmations, guideMode = OutdoorGuideMode.entrance)
    }
}
