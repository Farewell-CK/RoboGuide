package com.seaway.guideassistant.naviindoor.core

import org.junit.Assert.*
import org.junit.Test

class NavigationProgressOptimizationTest {
    private fun v(i: Int) = List(768) { if (it == i) 1.0 else 0.0 }
    private fun points(metric: Boolean = true) = (0..7).map { Waypoint("p$it", it, v(it), 0.0,
        distanceFromPrevious = if (metric && it > 0) 1.0 else null) }
    private fun pose(at: Long, x: Double, segment: String = "walk") = VioObservation(at, VioState.tracking,
        VioPosition(segment, x, 0.0, 0.0), 1.0, 0.0, 80)
    private val strong = GeometryEvidence(GeometryState.verified, 40, 32, .4, 6)
    private val weak = GeometryEvidence(GeometryState.insufficient, 9)
    private val partial = GeometryEvidence(GeometryState.insufficient, 9, 8, .3, 5)
    private fun start(points: List<Waypoint> = points()) = AdaptiveRouteProgress(points, strictIndoor = true).apply {
        observe(mapOf(0 to .95), mapOf(0 to strong), 1000, 0.0, 0, pose(1000, 0.0))
        assertEquals(1, observe(mapOf(0 to .95), mapOf(0 to strong), 1800, 0.0, 0, pose(1800, 0.0)).target)
    }
    private fun frame(p: AdaptiveRouteProgress, n: Int, x: Double, local: GeometryEvidence = weak,
                      score: Double = .89, heading: Double = 0.0, vio: Boolean = true): AdaptiveUpdate {
        val at = 2600L + n * 800
        return p.observe(mapOf(0 to .98, 1 to score), mapOf(0 to strong, 1 to local), at, heading, 100,
            if (vio) pose(at, x) else null)
    }
    @Test fun measuredTravelAndTwoFramesAdvanceWithoutOldAnchorStarvation() {
        val p = start()
        assertEquals(1, frame(p, 0, .9).target)
        val u = frame(p, 1, .9)
        assertEquals(2, u.target); assertTrue(u.decision.accepted); assertEquals(1, u.motionSupportedIndex)
    }
    @Test fun verifiedImageWithoutNewMotionReportsMovementAsTheBlocker() {
        val p = start()
        repeat(2) { n ->
            val at = 2600L + 800L * n
            val u = p.observe(mapOf(0 to .89, 1 to .897), mapOf(0 to strong, 1 to strong),
                at, 0.0, 0, null)
            assertEquals(1, u.target)
            assertEquals(1, u.decision.candidate)
            assertEquals(MatchReason.waitingMovement, u.decision.reason)
        }
    }

    @Test fun highScoresAndOldStepsNeverAdvanceStationaryPhone() {
        val p = start()
        repeat(10) { assertEquals(1, frame(p, it, 0.0, partial, .99).target) }
    }
    @Test fun strongImageAndMeasuredTravelUseTheSameRuleOnOlderRoutesWithoutPointDistances() {
        val p = start(points(false))
        assertEquals(1, frame(p, 0, .3).target)
        assertEquals(2, frame(p, 1, .4).target)
    }
    @Test fun delayedVioInitializationDoesNotEraseStepsTakenSincePointOne() {
        val p = AdaptiveRouteProgress(points(), strictIndoor = true)
        p.observe(mapOf(0 to .95), emptyMap(), 1000, 0.0, 0, null)
        assertEquals(1, p.observe(mapOf(0 to .94), emptyMap(), 1800, 0.0, 0, null).target)
        val rejected = mapOf(1 to GeometryEvidence(GeometryState.rejected, 18, 13, .05, 3))
        val frames = listOf(mapOf(0 to .92, 1 to .88, 2 to .905), mapOf(0 to .90, 1 to .857, 2 to .885))
        assertEquals(1, p.observe(frames[0], rejected, 2600, 0.0, 4, pose(2600, .58)).target)
        assertEquals(2, p.observe(frames[1], rejected, 3400, 0.0, 4, pose(3400, .64)).target)
        repeat(4) { n ->
            val at = 4200L + 800 * n
            assertEquals(2, p.observe(mapOf(2 to .92), emptyMap(), at, 0.0, 4, pose(at, .64)).target)
        }
    }
    @Test fun stepsCanSupportAnAdjacentPointWhenVioIsUnavailableButNeverEnableASkip() {
        val p = start()
        repeat(4) { n ->
            assertEquals(1, p.observe(mapOf(3 to .99), emptyMap(), 2600L + 800 * n, 0.0, 4, null).target)
        }
        assertEquals(1, frame(p, 4, .9, partial, vio = false).target)
        assertEquals(2, frame(p, 5, .9, partial, vio = false).target)
    }
    @Test fun poorHeadingAndMarginalCoarseScoresCannotUseSoftConfirmation() {
        val p = start()
        repeat(4) { assertEquals(1, frame(p, it, .9, heading = 40.0).target) }
        repeat(4) { assertEquals(1, frame(p, it + 4, .9, score = .75).target) }
    }
    @Test fun criticalPointAndItsApproachAndEndpointStayStrict() {
        val routes = listOf(
            points().mapIndexed { i, w -> w.copy(decision = i == 1) },
            points().mapIndexed { i, w -> w.copy(decision = i == 2) },
            points().mapIndexed { i, w -> w.copy(turn = if (i == 1) Turn.right else Turn.straight) },
            points().mapIndexed { i, w -> w.copy(turn = if (i == 2) Turn.right else Turn.straight) },
            points().take(2))
        routes.forEach { route -> val p = start(route)
            repeat(5) { assertEquals(1, frame(p, it, 0.0, partial, .99).target) }
        }
    }
    @Test fun interruptionAndDuplicateTimestampDoNotCompleteTwoFrameConfirmation() {
        val p = start()
        frame(p, 0, .9); p.interrupt()
        assertEquals(1, frame(p, 2, .9).target)
        repeat(4) { assertEquals(1, frame(p, 2, .9).target) }
        assertEquals(2, frame(p, 3, .9).target)
    }
    @Test fun softTravelCreditCannotBeReusedForFurtherSimilarPoints() {
        val p = start()
        repeat(3) { frame(p, it, .9) }
        repeat(6) { val at = 5000L + it * 800
            assertEquals(2, p.observe(mapOf(2 to .99, 3 to .99), mapOf(2 to weak, 3 to weak),
                at, 0.0, 100, pose(at, .9)).target)
        }
    }
    @Test fun softRouteCatchupUsesAlreadyMeasuredTravelAndStopsAtItsBudget() {
        val p = start()
        frame(p, 0, 1.8); frame(p, 1, 2.1); assertEquals(2, frame(p, 2, 2.1).target)
        var u: AdaptiveUpdate? = null
        repeat(3) { val at = 5000L + it * 800
            u = p.observe(mapOf(2 to .90), mapOf(2 to weak), at, 0.0, 100, pose(at, 2.4))
        }
        assertEquals(3, u!!.target)
        repeat(5) { val at = 8000L + it * 800
            assertEquals(3, p.observe(mapOf(3 to .99), mapOf(3 to weak), at, 0.0, 100, pose(at, 2.4)).target)
        }
    }
    @Test fun strongOldAnchorDoesNotBlockReachableVerifiedNextPoint() {
        val p = start()
        assertEquals(1, frame(p, 0, .7, strong, .86).target)
        assertEquals(2, frame(p, 1, .7, strong, .86).target)
    }
    @Test fun unreachableFartherCandidateDoesNotShadowFeasibleAdjacentPoint() {
        val p = start()
        var u: AdaptiveUpdate? = null
        repeat(2) { val at = 2600L + it * 800
            u = p.observe(mapOf(1 to .86, 3 to .99), mapOf(1 to strong, 3 to strong), at, 0.0, 5, pose(at, .7))
        }
        assertEquals(2, u!!.target); assertFalse(u!!.hypotheses.any { it.index == 3 })
    }
    @Test fun missingFirstMetricIntervalDoesNotDisableAllLaterDistanceGuards() {
        val p = start(points().mapIndexed { i, w -> if (i == 1) w.copy(distanceFromPrevious = null) else w })
        frame(p, 0, .3, strong); assertEquals(2, frame(p, 1, .3, strong).target)
        repeat(5) { val at = 4400L + it * 800
            assertEquals(2, p.observe(mapOf(2 to .99), mapOf(2 to strong), at, 0.0, 100, pose(at, .6)).target)
        }
    }
    @Test fun pointFifteenCanAdvanceDespiteHeightDriftAndConservativeCumulativeDistance() {
        val route = points().mapIndexed { i, point -> if (i == 1) point.copy(distanceFromPrevious = 1.4) else point }
        val p = AdaptiveRouteProgress(route, strictIndoor = true)
        p.observe(mapOf(0 to .95), emptyMap(), 1000, 0.0, 24, pose(1000, 0.0))
        p.observe(mapOf(0 to .95), emptyMap(), 1800, 0.0, 24, pose(1800, 0.0))
        fun observe(at: Long, x: Double, z: Double, steps: Int, visualScore: Double) =
            p.observe(mapOf(0 to .947, 1 to visualScore, 2 to .928), emptyMap(), at, 0.0, steps,
                pose(at, x).copy(position = VioPosition("walk", x, 0.0, z)))
        assertEquals(1, observe(2600, .20, .25, 25, .86).target)
        val waiting = observe(3400, .60, .56, 32, .929)
        assertEquals(MatchReason.confirming, waiting.decision.reason)
        assertEquals(TravelEvidence.stepsAndHorizontalVio, waiting.motionDetail?.evidence)
        val advanced = observe(4200, .67, .57, 34, .927)
        assertEquals(2, advanced.target)
        repeat(4) { i ->
            val at = 5000L + 800 * i
            assertEquals(2, p.observe(mapOf(2 to .94), emptyMap(), at, 0.0, 34,
                pose(at, .67).copy(position = VioPosition("walk", .67, 0.0, .57))).target)
        }
    }

    @Test fun highScoreAndStepEventsDoNotTurnBackwardsVioIntoForwardProgress() {
        val p = start(points(false))
        repeat(4) { i ->
            val at = 2600L + i * 800
            val u = p.observe(mapOf(1 to .94), emptyMap(), at, 0.0, 5, pose(at, -.4 - i * .2))
            assertEquals(1, u.target)
            assertEquals(TravelEvidence.movingBackwards, u.motionDetail?.evidence)
        }
    }

    @Test fun cameraYawOffsetIsRemovedBeforeProjectingWalkingDirection() {
        val gate = VioRouteGate()
        gate.accept(pose(1000, 0.0).copy(forwardX = .5, forwardY = -kotlin.math.sqrt(.75)), 60.0)
        val travel = gate.evaluate(pose(1800, .50), 1800, 0.0)
        assertTrue(travel.permits(.45))
        assertEquals(.50, travel.forwardMeters, .001)
        assertEquals(0.0, travel.lateralMeters, .001)
    }

    @Test fun partialGeometryRequiresWideConsistentCorrespondences() {
        assertTrue(partial.adjacentSupport); assertFalse(partial.reliable)
        assertFalse(partial.copy(inliers = 5).adjacentSupport)
        assertFalse(partial.copy(coverage = .01).adjacentSupport)
        assertFalse(partial.copy(cells = 2).adjacentSupport)
        assertFalse(partial.copy(matches = 30).adjacentSupport)
        assertFalse(partial.copy(state = GeometryState.rejected).adjacentSupport)
    }
    @Test fun weakStraightEvidenceKeepsShortGuidanceButNeverInventsTurnOrArrival() {
        val guide = OutdoorGuidance(points())
        val update = NavigationUpdate("", 1, 1, NavigationPhase.navigating, scores = mapOf(1 to .89),
            localEvidence = mapOf(1 to weak), motionSupportedIndex = 1, turnReady = false)
        assertEquals(OutdoorGuideMode.stop, guide.update(1, 0, false, update, 0.0, 2000).mode)
        assertEquals("直行", guide.update(1, 0, false, update, 0.0, 2800).text)
        assertEquals(OutdoorGuideMode.stop, guide.update(1, 0, false,
            update.copy(scores = mapOf(1 to .40), motionSupportedIndex = null), 0.0, 8000).mode)
    }
}
