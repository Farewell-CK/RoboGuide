package com.seaway.guideassistant.naviindoor.core

import org.junit.Assert.*
import org.junit.Test

class VioNavigationTest {
    private fun v(i: Int) = List(768) { if (it == i) 1.0 else 0.0 }
    private fun pose(at: Long, x: Double = 0.0, y: Double = 0.0, z: Double = 0.0, segment: String = "session-a") =
        VioObservation(at, VioState.tracking, VioPosition(segment, x, y, z), 1.0, 0.0, 80)
    private fun points(metric: Boolean = false) = (0..6).map {
        Waypoint("p$it", it, v(it), 0.0, distanceFromPrevious = if (metric && it > 0) 1.0 else null)
    }
    private fun outdoor(metric: Boolean = false) = OutdoorProgress(points(metric)).apply {
        observe(v(0), 1000, 0.0, 0, pose(1000))
        observe(v(0), 1600, 0.0, 0, pose(1600))
    }
    private fun indoor(metric: Boolean = false) = NavigationSession(IndoorPath("r", "r", "a", "b", points(metric)), "目的地").apply {
        orient(0.0)
        observe(v(0), 1000, 0, 0.0, pose(1000))
        observe(v(0), 1800, 0, 0.0, pose(1800))
    }

    @Test fun outdoorSmallForwardMovementWorksWithoutAnyStep() {
        val p = outdoor()
        assertEquals(MatchReason.confirming, p.observe(v(1), 2600, 0.0, 0, pose(2600, .25)).decision!!.reason)
        assertEquals(2, p.observe(v(1), 3200, 0.0, 0, pose(3200, .27)).target)
    }
    @Test fun indoorSmallForwardMovementWorksWithoutAnyStep() {
        val p = indoor()
        assertEquals(1, p.observe(v(1), 2600, 0, 0.0, pose(2600, .25)).target)
        assertEquals(2, p.observe(v(1), 3400, 0, 0.0, pose(3400, .27)).target)
    }
    @Test fun stationaryVioOverridesFalseStepsAndStrongImageMatchInBothModules() {
        val out = outdoor(); val inside = indoor()
        repeat(8) {
            val at = 3000 + it * 800L
            out.observe(v(1), at, 0.0, it + 10, pose(at, .01))
            inside.observe(v(1), at, it + 10, 0.0, pose(at, .01))
        }
        assertEquals(1, out.target); assertEquals(1, inside.target)
    }
    @Test fun rotatingPhoneWithoutTranslationCannotAdvance() {
        val p = outdoor()
        repeat(5) {
            val at = 3000 + it * 800L
            p.observe(v(1), at, 0.0, 0, pose(at).copy(forwardX = 0.0, forwardY = 1.0))
        }
        assertEquals(1, p.target)
    }
    @Test fun consumedMovementCannotPayForTheNextReference() {
        val p = outdoor()
        p.observe(v(1), 2600, 0.0, 0, pose(2600, .3))
        p.observe(v(1), 3200, 0.0, 0, pose(3200, .3))
        repeat(5) { val at = 4200 + it * 800L; p.observe(v(2), at, 0.0, 20, pose(at, .3)) }
        assertEquals(2, p.target)
    }
    @Test fun handJitterDoesNotAccumulateIntoForwardDistance() {
        val gate = VioRouteGate(); gate.accept(pose(1000))
        repeat(20) {
            val at = 1800 + it * 800L
            assertFalse(gate.evaluate(pose(at, if (it % 2 == 0) .06 else -.06), at).permits(.22))
        }
    }
    @Test fun backwardSidewaysAndVerticalMovementsDoNotCountAsForwardWalking() {
        for (sample in listOf(pose(2000, -.5), pose(2000, 0.0, .5), pose(2000, .25, 0.0, .6))) {
            val gate = VioRouteGate(); gate.accept(pose(1000))
            assertFalse(gate.evaluate(sample, 2000).permits(.22))
        }
    }
    @Test fun segmentResetRebasesInsteadOfSpendingCoordinateJump() {
        val p = outdoor()
        p.observe(v(1), 2600, 0.0, 20, pose(2600, 100.0, segment = "session-b"))
        p.observe(v(1), 3400, 0.0, 20, pose(3400, 100.0, segment = "session-b"))
        assertEquals(1, p.target)
    }
    @Test fun implausiblePositionJumpCannotUseStepsAsABypass() {
        val p = outdoor()
        p.observe(v(1), 2600, 0.0, 20, pose(2600, 50.0))
        p.observe(v(1), 3400, 0.0, 20, pose(3400, 50.0))
        assertEquals(1, p.target)
    }
    @Test fun oldRouteCannotSkipBasedOnlyOnDistantFacadeSimilarity() {
        val p = outdoor()
        repeat(4) { val at = 2600 + it * 800L; p.observe(v(3), at, 0.0, 20, pose(at, .8)) }
        assertEquals(1, p.target)
    }
    @Test fun recordedSpacingBlocksFastSkipButPermitsItAfterRealProgress() {
        val p = outdoor(metric = true)
        p.observe(v(3), 2600, 0.0, 20, pose(2600, .8))
        p.observe(v(3), 3400, 0.0, 20, pose(3400, .8))
        assertEquals(1, p.target)
        p.observe(v(3), 4200, 0.0, 0, pose(4200, 1.8))
        p.observe(v(3), 5000, 0.0, 0, pose(5000, 1.8))
        assertEquals(4, p.target)
    }
    @Test fun oldRouteAllowsABoundedSkipAfterEnoughFreshForwardDisplacement() {
        val p = outdoor()
        p.observe(v(3), 2600, 0.0, 0, pose(2600, 1.8))
        p.observe(v(3), 3400, 0.0, 0, pose(3400, 1.8))
        assertEquals(4, p.target)
        repeat(4) { val at = 4400 + it * 800L; p.observe(v(4), at, 0.0, 20, pose(at, 1.8)) }
        assertEquals(4, p.target)
    }
    @Test fun indoorRecordedSpacingAlsoConstrainsCandidateWindow() {
        val p = indoor(metric = true)
        repeat(3) { val at = 2600 + it * 800L; p.observe(v(3), at, 20, 0.0, pose(at, .8)) }
        assertEquals(1, p.target)
        p.observe(v(3), 5000, 0, 0.0, pose(5000, 1.8))
        assertEquals(4, p.observe(v(3), 5800, 0, 0.0, pose(5800, 1.8)).target)
    }
    @Test fun unavailableVioFallsBackToNearestReferenceWithoutAnUnboundedSkip() {
        val p = outdoor(metric = true)
        fun lost(at: Long) = VioObservation(at, VioState.unavailable)
        p.observe(v(3), 2600, 0.0, 20, lost(2600)); p.observe(v(3), 3400, 0.0, 20, lost(3400))
        assertEquals(1, p.target)
        p.observe(v(1), 4200, 0.0, 20, lost(4200)); p.observe(v(1), 5000, 0.0, 20, lost(5000))
        assertEquals(2, p.target)
    }
    @Test fun recoveryDiscardsDisplacementFromBeforeTheOutage() {
        val gate = VioRouteGate(); gate.accept(pose(1000))
        gate.evaluate(VioObservation(2000, VioState.recovering), 2000)
        assertFalse(gate.evaluate(pose(3000, 2.0), 3000).permits(.22))
        assertFalse(gate.evaluate(pose(3800, 2.02), 3800).permits(.22))
        assertTrue(gate.evaluate(pose(4600, 2.3), 4600).permits(.22))
    }
    @Test fun stalePoseAndLowFeaturePoseCannotProvideMotionEvidence() {
        assertFalse(pose(1000).usable(1300))
        assertFalse(pose(1000).copy(features = 5).usable(1000))
        assertFalse(pose(1000).copy(position = VioPosition("a", Double.NaN, 0.0, 0.0)).usable(1000))
    }
    @Test fun sufficientMovementStillRequiresCorrectReferenceImage() {
        val p = outdoor()
        repeat(4) { val at = 2600 + it * 800L; p.observe(v(99), at, 0.0, 0, pose(at, 1.0)) }
        assertEquals(1, p.target)
    }
    @Test fun recordingDoesNotJoinSeparateEstimatorOrigins() {
        assertNull(recordingDistance(pose(1000).position, pose(2000, 1.0, segment = "b").position))
        assertEquals(.3, recordingDistance(pose(1000).position, pose(2000, .3).position)!!, 1e-9)
    }
    @Test fun compactingDuplicateFramesPreservesTheirCombinedDistance() {
        val p = points(metric = true).toMutableList()
        p[1] = p[1].copy(embedding = v(0))
        val compact = compactOutdoorPath(IndoorPath("r", "r", "a", "b", p))
        assertEquals("p2", compact.waypoints[1].id)
        assertEquals(2.0, compact.waypoints[1].distanceFromPrevious!!, 1e-9)
    }
}
