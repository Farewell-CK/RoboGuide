package com.seaway.guideassistant.naviindoor.core

import kotlin.math.abs

enum class OutdoorGuideMode { walk, prepareTurn, turnNow, align, slow, stop, entrance }
data class OutdoorGuide(val mode: OutdoorGuideMode, val text: String)

/** Navigation instructions persist through brief visual dropouts; turns and lost tracking are explicit. */
class OutdoorGuidance(private val points: List<Waypoint>) {
    private var reliableAt = -1L
    private var stopped = true
    private var recoveryFrames = 0
    fun reset() { reliableAt = -1; stopped = true; recoveryFrames = 0 }
    fun update(progress: OutdoorProgress, update: NavigationUpdate, heading: Double, at: Long): OutdoorGuide {
        return update(progress.target, progress.anchor, progress.corrected, update, heading, at)
    }
    fun update(targetIndex: Int, anchor: Int, corrected: Boolean, update: NavigationUpdate, heading: Double, at: Long): OutdoorGuide {
        val target = targetIndex.coerceAtMost(points.lastIndex)
        val nearbyScore = listOf(target, anchor).mapNotNull { update.scores[it] }.maxOrNull() ?: -1.0
        val expectedHeading = if (anchor >= 0 && points[target].turn != Turn.straight)
            turnApproachHeading(points, target) else points[target].heading
        val delta = relativeHeading(heading, expectedHeading)
        val nextTurn = (maxOf(1, target)..points.lastIndex).firstOrNull { points[it].turn != Turn.straight }
        val turn = nextTurn?.takeIf {
            if (it == target) true
            else update.turnDistanceMeters?.let { remaining -> remaining <= 3.0 } ?: (it <= target + 1)
        }
        val atCorner = turn != null && turn == target && anchor == turn - 1 && update.turnReady != false
        if (atCorner) {
            val incoming = abs(delta) <= 35
            val outgoing = turnConfirmed(points[target].turn, expectedHeading, points[target].heading, heading)
            val change = relativeHeading(expectedHeading, points[target].heading)
            val rotation = relativeHeading(expectedHeading, heading)
            val midway = (update.scores[target] ?: -1.0) >= waypointThreshold(points, target) && rotation * change >= 0 && abs(rotation) <= abs(change) + 15
            if (nearbyScore < .70 || (!incoming && !outgoing && !midway)) {
                stopped = true; recoveryFrames = 0
                return OutdoorGuide(OutdoorGuideMode.stop, "请停下，正在定位")
            }
            reliableAt = at
            if (outgoing && update.turnReady == true)
                return OutdoorGuide(OutdoorGuideMode.slow, "正在确认转后位置")
            return OutdoorGuide(OutdoorGuideMode.turnNow, if (points[turn!!].turn == Turn.left) "左转" else "右转")
        }
        val reliable = nearbyScore >= .70 && abs(delta) <= 35
        if (reliable) {
            reliableAt = at
            recoveryFrames++
            if (recoveryFrames >= 2 || update.decision?.accepted == true) stopped = false
        } else recoveryFrames = 0
        if (abs(delta) > 35) {
            if (turn == target && update.turnReady == false &&
                turnConfirmed(points[target].turn, expectedHeading, points[target].heading, heading))
                return OutdoorGuide(OutdoorGuideMode.stop, "请停下，正在定位")
            stopped = true
            return OutdoorGuide(OutdoorGuideMode.align, if (delta < 0) "停下，向左调整" else "停下，向右调整")
        }
        if (reliableAt < 0 || at - reliableAt > 4000 || stopped) {
            stopped = true
            return OutdoorGuide(OutdoorGuideMode.stop, "请停下，正在定位")
        }
        if (!reliable)
            return OutdoorGuide(OutdoorGuideMode.slow, "减速直行")
        if (turn != null && (update.turnDistanceMeters?.let { it <= 3.0 } != false))
            return OutdoorGuide(OutdoorGuideMode.prepareTurn, if (points[turn].turn == Turn.left) "前方左转" else "前方右转")
        if (target == points.lastIndex) return OutdoorGuide(OutdoorGuideMode.entrance, "前方到达目的地")
        return OutdoorGuide(OutdoorGuideMode.walk, "直行")
    }
}
