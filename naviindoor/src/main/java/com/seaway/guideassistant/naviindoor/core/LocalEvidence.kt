package com.seaway.guideassistant.naviindoor.core

enum class GeometryState { verified, rejected, insufficient, missing }
data class GeometryEvidence(val state: GeometryState, val matches: Int = 0, val inliers: Int = 0,
                            val coverage: Double = 0.0, val cells: Int = 0, val referenceId: String? = null) {
    val reliable get() = state == GeometryState.verified && matches >= inliers && inliers >= 12 &&
        inliers.toDouble() / matches.coerceAtLeast(1) >= .45 && coverage >= .10 && cells >= 3
    // Partial geometry never confirms a turn, endpoint, skip, or startup location.
    val adjacentSupport get() = state == GeometryState.insufficient && matches >= inliers && inliers >= 6 &&
        inliers.toDouble() / matches.coerceAtLeast(1) >= .80 && coverage >= .18 && cells >= 4
    val strength get() = if (!reliable) 0.0 else (.50 * inliers / matches.coerceAtLeast(1) +
        .25 * (inliers / 40.0).coerceAtMost(1.0) + .25 * (coverage / .4).coerceAtMost(1.0)).coerceIn(0.0, 1.0)
}

data class PositionHypothesis(val index: Int, val weight: Double)
data class SequenceFix(val index: Int?, val candidates: List<PositionHypothesis>, val confirming: Boolean = false)

/** A bounded, rolling beam over positions. A single image never commits a farther position. */
class RouteSequence {
    private var beam = emptyList<PositionHypothesis>()
    private var pending = -1
    private var count = 0
    private var lastAt = -1L
    fun interrupt() { pending = -1; count = 0 }
    fun reset(index: Int) { beam = listOf(PositionHypothesis(index, 1.0)); interrupt(); lastAt = -1 }
    fun observe(scores: Map<Int, Double>, geometry: Map<Int, GeometryEvidence>, anchor: Int, target: Int,
                at: Long, moved: Boolean, forwardLimit: Int = target + 3,
                distanceCosts: Map<Int, Double> = emptyMap()): SequenceFix {
        if (at <= lastAt || (lastAt >= 0 && at - lastAt < 350)) return SequenceFix(null, beam)
        if (lastAt >= 0 && at - lastAt > 6000) { beam = emptyList(); interrupt() }
        lastAt = at
        val scope = scores.keys.filter { it in maxOf(0, anchor - 8)..forwardLimit }
        val values = scope.mapNotNull { index ->
            val image = scores[index]?.takeIf { it.isFinite() && it >= .45 } ?: return@mapNotNull null
            val local = geometry[index]
            val visual = if (local?.reliable == true) 2.5 + 4 * local.strength + 2 * image
                else if (local?.state == GeometryState.rejected) -5.0 else -1.5 + 2 * image
            val prior = beam.maxOfOrNull { previous ->
                val delta = index - previous.index
                val cost = when {
                    delta == 0 -> 0.0
                    delta < 0 -> .65 * -delta
                    moved -> .55 * delta
                    else -> 2.0 * delta
                }
                kotlin.math.ln(previous.weight.coerceAtLeast(.001)) - cost
            } ?: (-.5 * kotlin.math.abs(index - maxOf(anchor, 0)))
            index to (visual + prior - (distanceCosts[index] ?: 0.0))
        }.sortedByDescending { it.second }.take(5)
        if (values.isEmpty()) { interrupt(); return SequenceFix(null, beam) }
        val max = values.first().second
        val weights = values.map { it.first to kotlin.math.exp((it.second - max).coerceAtLeast(-30.0)) }
        val sum = weights.sumOf { it.second }
        beam = weights.map { PositionHypothesis(it.first, it.second / sum) }
        val best = beam.first()
        val decisive = geometry[best.index]?.reliable == true && best.weight >= .55 &&
            best.weight - (beam.getOrNull(1)?.weight ?: 0.0) >= .15
        if (!decisive) { interrupt(); return SequenceFix(null, beam) }
        count = if (pending == best.index) count + 1 else 1
        pending = best.index
        val required = if (best.index < anchor || best.index > target) 3 else 2
        return SequenceFix(best.index.takeIf { count >= required }, beam, count < required)
    }
}
