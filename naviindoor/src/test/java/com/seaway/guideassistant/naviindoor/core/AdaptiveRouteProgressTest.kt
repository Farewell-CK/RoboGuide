package com.seaway.guideassistant.naviindoor.core

import org.junit.Assert.*
import org.junit.Test

class AdaptiveRouteProgressTest {
    private fun vector(i: Int) = List(768) { if (it == i) 1.0 else 0.0 }
    private fun points(metric: Boolean = false) = (0..8).map { Waypoint("p$it", it, vector(it), 0.0,
        distanceFromPrevious = if (metric && it > 0) 2.0 else null) }
    private fun scores(index: Int, value: Double = .9) = (0..8).associateWith { if (it == index) value else .1 }
    private fun geometry(index: Int) = mapOf(index to GeometryEvidence(GeometryState.verified, 40, 32, .4, 6, "p$index"))
    private fun pose(at: Long, x: Double) = VioObservation(at, VioState.tracking, VioPosition("walk", x, 0.0, 0.0), 1.0, 0.0, 80)
    private fun established(metric: Boolean = false) = AdaptiveRouteProgress(points(metric)).apply {
        observe(scores(0), geometry(0), 1000, 0.0, 0, pose(1000, 0.0))
        assertEquals(1, observe(scores(0), geometry(0), 1800, 0.0, 0, pose(1800, 0.0)).target)
    }
    @Test fun aSingleDistantCandidateDoesNotChangeConfirmedProgress() {
        val p=established()
        val result=p.observe(scores(4),geometry(4),2600,0.0,0,pose(2600,0.0))
        assertEquals(1,result.target);assertFalse(result.decision.accepted)
        assertFalse(result.hypotheses.any { it.index==4 })
    }
    @Test fun stationaryPosePreventsAnImageAndStepCounterFromPullingLocationAhead() {
        val p=established()
        repeat(8) { val at=2600+it*800L
            assertEquals(1,p.observe(scores(4),geometry(4),at,0.0,20,pose(at,0.0)).target)
        }
    }
    @Test fun smallIndependentMovementCanAdvanceAfterTwoVisualConfirmations() {
        val p=established()
        assertEquals(1,p.observe(scores(1),geometry(1),2600,0.0,0,pose(2600,.25)).target)
        assertEquals(2,p.observe(scores(1),geometry(1),3400,0.0,0,pose(3400,.30)).target)
        repeat(3) { val at=4400+it*800L
            assertEquals(2,p.observe(scores(2),geometry(2),at,0.0,20,pose(at,.30)).target)
        }
    }
    @Test fun recordedDistanceStillRestrictsSimilarFartherViews() {
        val p=established(true)
        repeat(4) { val at=2600+it*800L
            assertEquals(1,p.observe(scores(3),geometry(3),at,0.0,10,pose(at,.5)).target)
        }
    }
    @Test fun highWholeImageSimilarityAndVerifiedTravelCanAdvanceDespiteLocalRejection() {
        val p = established()
        val local = mapOf(1 to GeometryEvidence(GeometryState.rejected, 50, 8, .3, 6))
        assertEquals(1, p.observe(scores(1, .89), local, 2600, 0.0, 4, pose(2600, .4)).target)
        assertEquals(2, p.observe(scores(1, .88), local, 3400, 0.0, 4, pose(3400, .6)).target)
    }
    @Test fun severalNearbyPositionHypothesesRemainWhenEvidenceIsAmbiguous() {
        val seq=RouteSequence()
        seq.reset(1)
        val scores=mapOf(1 to .9,2 to .9,3 to .9)
        val local=(1..3).associateWith { geometry(it).getValue(it) }
        val result=seq.observe(scores,local,1,2,2000,true)
        assertTrue(result.candidates.size>=3)
        assertNull(result.index)
    }
    @Test fun interruptedFramesCannotCompleteAConfirmation() {
        val p=established()
        p.observe(scores(1),geometry(1),2600,0.0,0,pose(2600,.3))
        p.interrupt()
        assertEquals(1,p.observe(scores(1),geometry(1),3400,0.0,0,pose(3400,.3)).target)
    }
    @Test fun distinctiveEarlierViewCanRecoverMoreThanTwoOldPoints() {
        val p=established()
        var at=1800L
        for (i in 1..5) repeat(2) {
            at+=800;p.observe(scores(i),geometry(i),at,0.0,i,pose(at,i*.5))
        }
        var result=p.observe(scores(1),geometry(1),at+800,0.0,5,pose(at+800,2.5))
        repeat(3) { at+=800;result=p.observe(scores(1),geometry(1),at+800,0.0,5,pose(at+800,2.5)) }
        assertEquals(2,result.target);assertEquals(1,result.anchor)
    }
    @Test fun strongerCoarseAnchorDoesNotYieldToRejectedGeometryAlone() {
        val p=established();var at=1800L
        for(i in 1..4) repeat(2){at+=800;p.observe(scores(i),geometry(i),at,0.0,i,pose(at,i*.5))}
        assertEquals(5,p.observe(scores(4),geometry(4),at+800,0.0,4,pose(at+800,2.0)).target)
        val scores=scores(1).toMutableMap().apply{put(4,.92)}
        val local=geometry(1)+mapOf(4 to GeometryEvidence(GeometryState.rejected,40,5,.1,3))
        var result:AdaptiveUpdate?=null
        repeat(5){at+=800;result=p.observe(scores,local,at+800,0.0,4,pose(at+800,2.0))}
        assertEquals(5,result!!.target)
    }
    @Test fun reachingTheRegionBeforeACornerDoesNotImmediatelyMeanTurnNow() {
        val points=points(true).mapIndexed{i,w->w.copy(heading=if(i>=1)90.0 else 0.0,turn=if(i==1)Turn.right else Turn.straight)}
        val p=AdaptiveRouteProgress(points)
        p.observe(scores(0),geometry(0),1000,0.0,0,pose(1000,0.0))
        p.observe(scores(0),geometry(0),1800,0.0,0,pose(1800,0.0))
        assertFalse(p.observe(scores(1),geometry(1),2600,0.0,0,pose(2600,.2)).turnReady)
        assertTrue(p.observe(scores(1),geometry(1),3400,0.0,0,pose(3400,1.5)).turnReady)
    }
    @Test fun weakOrClusteredLocalMatchesAreNotTrusted() {
        assertFalse(GeometryEvidence(GeometryState.verified,50,10,.5,6).reliable)
        assertFalse(GeometryEvidence(GeometryState.verified,40,30,.02,2).reliable)
        assertFalse(GeometryEvidence(GeometryState.verified,10,30,.5,6).reliable)
        assertFalse(GeometryEvidence(GeometryState.verified,40,30,Double.NaN,6).reliable)
    }
    @Test fun repeatingOneTimestampCannotConfirmAReference() {
        val p=established()
        repeat(5) { assertEquals(1,p.observe(scores(1),geometry(1),2600,0.0,0,pose(2600,.3)).target) }
    }
}
