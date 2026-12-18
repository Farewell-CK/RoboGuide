package com.seaway.guideassistant.naviindoor.core

import com.seaway.guideassistant.naviindoor.data.*
import org.junit.Assert.*
import org.junit.Test
import kotlin.math.sqrt

class OutdoorTrackingTest {
    private val key = "a".repeat(64)
    private fun v(i: Int) = List(768) { if (it == i) 1.0 else 0.0 }
    private fun mix(a: Int, weight: Double, b: Int) = List(768) {
        when(it) { a -> weight; b -> sqrt(1 - weight * weight); else -> 0.0 }
    }
    private fun route(id: String, axis: Int = 0) = OutdoorRoute(targetKey = key, expectedSign = "示例商店",
        path = IndoorPath(id, id, "a", "b", (0..12).map { Waypoint("p$it", it, v(axis + it), 0.0) }),
        startName = id, startViews = listOf(StartView(v(axis + 30), 90.0)))
    private fun established(points: List<Waypoint> = route("r").path.waypoints): OutdoorProgress =
        OutdoorProgress(points).apply { observe(v(0), 1000, 0.0, 0); observe(v(0), 1500, 0.0, 0) }

    @Test fun highOutdoorStartScoreCanConfirmWithoutLocalGeometry() {
        val locator = OutdoorRouteLocator(listOf(route("r")))
        assertNull(locator.observe(mix(0, .910, 700), 0.0, 1000).fix)
        assertEquals("r", locator.observe(mix(0, .912, 700), 0.0, 1800).fix!!.route.path.id)
    }
    @Test fun outdoorSessionAdvancesFirstPointDespiteAlternatingLocalFailures() {
        val session = OutdoorRouteSession(route("r").path, "示例商店")
        val rejected = mapOf(0 to GeometryEvidence(GeometryState.rejected, 113, 76, .04, 5))
        assertEquals(0, session.observe(mix(0, .910, 700), "", 1000, 0, 0.0, null, rejected).accepted)
        assertEquals(1, session.observe(mix(0, .912, 700), "", 1800, 0, 0.0, null, rejected).accepted)
        assertEquals(1, session.observe(mix(1, .904, 700), "", 2600, 1, 0.0, null, emptyMap()).accepted)
        assertEquals(2, session.observe(mix(1, .896, 700), "", 3400, 1, 0.0, null, emptyMap()).accepted)
    }
    @Test fun selectedStartStillNeedsTwoActualObservations() {
        val locator=OutdoorRouteLocator(listOf(route("r")))
        val local=mapOf("r/p0" to GeometryEvidence(GeometryState.verified,40,32,.4,6))
        assertNull(locator.observe(v(0),0.0,1000,verifiedStarts=local).fix)
        assertEquals("r",locator.observe(v(0),0.0,1800,verifiedStarts=local).fix!!.route.path.id)
    }
    @Test fun stillUserCannotJumpAheadEvenWithTwoHighScoreFrames() {
        val p = established()
        repeat(10) { p.observe(mix(3, .9, 100 + it), 2500 + it * 500L, 0.0, 0) }
        assertEquals(1, p.target)
    }
    @Test fun highDistantReferenceCannotPullLocationFartherAhead() {
        val p = established()
        repeat(4) { p.observe(v(7), 2500 + it * 500L, 0.0, 10) }
        assertEquals(1, p.target)
    }
    @Test fun aboveThresholdCurrentPointNeedsTwoFramesWithWalkingEvidence() {
        val p = established()
        val frame = mix(1, .775, 100)
        assertEquals(MatchReason.confirming, p.observe(frame, 2500, 0.0, 1).decision!!.reason)
        assertEquals(2, p.observe(frame, 3000, 0.0, 1).target)
    }
    @Test fun walkingEvidenceIsConsumedAtEachAnchor() {
        val p = established()
        p.observe(v(1), 2500, 0.0, 1); p.observe(v(1), 3000, 0.0, 1)
        p.observe(v(3), 4000, 0.0, 1); p.observe(v(3), 4500, 0.0, 1)
        assertEquals(2, p.target)
    }
    @Test fun smallSkipWorksOnlyWithEnoughMovementAndConsistentFrames() {
        val p = established()
        p.observe(v(3), 2500, 0.0, 4); p.observe(v(3), 3000, 0.0, 4)
        assertEquals(1, p.target)
        p.observe(v(3), 3500, 0.0, 5); p.observe(v(3), 4000, 0.0, 5)
        assertEquals(4, p.target)
    }
    @Test fun recordedWalkingCountsConstrainSlowTraversal() {
        val points = route("r").path.waypoints.mapIndexed { i, w -> w.copy(recordedSteps = 20 + i * 3) }
        val p = established(points)
        p.observe(v(3), 2500, 0.0, 2); p.observe(v(3), 3000, 0.0, 2)
        assertEquals(1, p.target)
        p.observe(v(3), 3500, 0.0, 9); p.observe(v(3), 4000, 0.0, 9)
        assertEquals(4, p.target)
    }
    @Test fun noStepFallbackNeedsThreeDistinctlyBetterCurrentViews() {
        val p = established()
        p.observe(v(1), 3000, 0.0, 0); p.observe(v(1), 3500, 0.0, 0)
        assertEquals(1, p.target)
        p.observe(v(1), 4000, 0.0, 0)
        assertEquals(2, p.target)
    }
    @Test fun repeatedTimestampAndPauseCannotCompleteConfirmation() {
        val p = established()
        p.observe(v(3), 3000, 0.0, 5); p.observe(v(3), 3000, 0.0, 5)
        assertEquals(1, p.target)
        p.interrupt(); p.observe(v(3), 3500, 0.0, 5)
        assertEquals(1, p.target)
    }
    @Test fun nearlyEqualScoresPreferNearestReference() {
        val points = route("r").path.waypoints.toMutableList()
        points[1] = points[1].copy(embedding = mix(100, .80, 101))
        points[3] = points[3].copy(embedding = mix(100, .81, 102))
        val p = established(points)
        p.observe(v(100), 2500, 0.0, 5); p.observe(v(100), 3000, 0.0, 5)
        assertEquals(2, p.target)
    }
    @Test fun earlierLocationCanCorrectRecentOverestimate() {
        val p = established()
        p.observe(v(3), 2500, 0.0, 5); p.observe(v(3), 3000, 0.0, 5)
        repeat(2) { p.observe(v(1), 4000 + it * 500L, 0.0, 5) }
        assertEquals(4, p.target)
        p.observe(v(1), 5000, 0.0, 5)
        assertEquals(2, p.target); assertTrue(p.corrected)
    }
    @Test fun turnBarrierRequiresPostTurnDirection() {
        val points = route("r").path.waypoints.mapIndexed { i, w ->
            w.copy(heading = if (i >= 3) 90.0 else 0.0, turn = if (i == 3) Turn.right else Turn.straight)
        }
        val p = established(points)
        repeat(3) { p.observe(v(3), 2500 + it * 500L, 0.0, 5) }
        assertEquals(1, p.target)
        p.observe(v(3), 5000, 90.0, 5); p.observe(v(3), 5500, 90.0, 5)
        assertEquals(4, p.target)
    }
    @Test fun stationaryImageCannotConsumeSimilarFacades() {
        val points = route("r").path.waypoints.map { it.copy(embedding = v(0)) }
        val p = established(points)
        repeat(20) { p.observe(v(0), 3000 + it * 500L, 0.0, it) }
        assertEquals(1, p.target)
    }
    @Test fun choosesCorrespondingStartAcrossMultipleRoutes() {
        val locator = OutdoorRouteLocator(listOf(route("south"), route("north", 100)))
        locator.observe(v(100), 0.0, 1000)
        assertEquals("north", locator.observe(v(100), 0.0, 1500).fix!!.route.path.id)
    }
    @Test fun routesCompareOnlyFeaturesFromTheirOwnProcessingProfile() {
        val raw=route("raw")
        val processed=route("processed").copy(featureProfile="person-fill-v1")
        val locator=OutdoorRouteLocator(listOf(raw,processed))
        val vectors=mapOf("raw-v1" to v(99),"person-fill-v1" to v(0))
        locator.observe(v(0),0.0,1000,profileVectors=vectors)
        assertEquals("processed",locator.observe(v(0),0.0,1600,profileVectors=vectors).fix!!.route.path.id)
    }
    @Test fun missingProcessedFeaturesNeverBorrowTheRawVector() {
        val locator=OutdoorRouteLocator(listOf(route("processed").copy(featureProfile="person-fill-v1")))
        repeat(3) { assertNull(locator.observe(v(0),0.0,1000+it*800L,profileVectors=mapOf("raw-v1" to v(0))).fix) }
    }
    @Test fun recognizesMultipleStartAngles() {
        val locator = OutdoorRouteLocator(listOf(route("south")))
        locator.observe(v(30), 90.0, 1000)
        assertEquals(0, locator.observe(v(30), 90.0, 1500).fix!!.index)
    }
    @Test fun initialSelectionNeverUsesMiddleOfRoute() {
        val locator = OutdoorRouteLocator(listOf(route("south")))
        repeat(6) { assertNull(locator.observe(v(8), 0.0, 1000 + it * 500L).fix) }
    }
    @Test fun explicitRelocalizationCanRecognizeMiddle() {
        val locator = OutdoorRouteLocator(listOf(route("south")), allowMidroute = true)
        locator.observe(v(8), 0.0, 1000)
        assertEquals(8, locator.observe(v(8), 0.0, 1500).fix!!.index)
    }
    @Test fun ambiguousRouteDoesNotForceSelection() {
        val locator = OutdoorRouteLocator(listOf(route("a"), route("b")))
        repeat(3) {
            val result = locator.observe(v(0), 0.0, 1000 + it * 500L)
            assertTrue(result.ambiguous); assertNull(result.fix)
        }
    }
    @Test fun repeatedAndExpiredStartFramesCannotFinishSelection() {
        val locator = OutdoorRouteLocator(listOf(route("a")))
        locator.observe(v(0), 0.0, 1000)
        assertNull(locator.observe(v(0), 0.0, 1000).fix)
        assertNull(locator.observe(v(0), 0.0, 9000).fix)
    }
    @Test fun farGpsRejectsWrongStart() {
        val r = route("a").copy(startPosition = RoutePosition(34.0, 113.0, 10f))
        val locator = OutdoorRouteLocator(listOf(r))
        val far = RoutePosition(34.1, 113.1, 10f)
        repeat(3) { assertNull(locator.observe(v(0), 0.0, 1000 + it * 500L, far).fix) }
    }
    @Test fun recordingNormalIntervalAndStaticDedup() {
        val p = OutdoorCapturePolicy()
        assertTrue(p.shouldSave(1000, 0.0, listOf(.1, .2), false))
        assertFalse(p.shouldSave(2000, 0.0, listOf(.9, .8), false))
        assertFalse(p.shouldSave(4000, 0.0, listOf(.1, .2), false))
        assertTrue(p.shouldSave(4500, 0.0, listOf(.9, .8), false))
    }
    @Test fun turnUsesOneSecondAndRetainsExplicitTurn() {
        val p = OutdoorCapturePolicy()
        p.shouldSave(1000, 0.0, listOf(.1), false)
        assertFalse(p.shouldSave(1500, 30.0, listOf(.8), true))
        assertTrue(p.shouldSave(2000, 30.0, listOf(.8), true))
        assertTrue(p.shouldSave(3000, 50.0, listOf(.7), false))
    }
}
