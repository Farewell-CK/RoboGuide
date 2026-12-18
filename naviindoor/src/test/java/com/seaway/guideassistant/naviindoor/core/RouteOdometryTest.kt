package com.seaway.guideassistant.naviindoor.core
import org.junit.Assert.*
import org.junit.Test
class RouteOdometryTest {
    private fun pose(at:Long,x:Double,y:Double=0.0,fx:Double=1.0,fy:Double=0.0,segment:String="one") =
        VioObservation(at,VioState.tracking,VioPosition(segment,x,y,0.0),fx,fy,80)
    @Test fun smallTranslationsAccumulateAcrossFrames() {
        val o=RouteOdometry();o.rebase(pose(1000,0.0),0.0)
        for(i in 1..20)o.observe(pose(1000+i*100L,i*.02),1000+i*100L)
        assertTrue(o.distance!!>=.36);assertTrue(o.distance!!<=.40)
    }
    @Test fun stationaryJitterDoesNotAccumulateAsDistance() {
        val o=RouteOdometry();o.rebase(pose(1000,0.0),0.0)
        repeat(40){val at=1100+it*100L;o.observe(pose(at,if(it%2==0).02 else -.02),at)}
        assertEquals(0.0,o.distance!!,1e-9)
    }
    @Test fun turningInPlaceDoesNotBuyWalkingDistance() {
        val o=RouteOdometry();o.rebase(pose(1000,0.0),0.0)
        o.observe(pose(2000,0.0,fx=0.0,fy=1.0),2000)
        assertEquals(0.0,o.distance!!,1e-9)
        o.observe(pose(3000,0.0,.5,0.0,1.0),3000)
        assertEquals(.5,o.distance!!,1e-9)
    }
    @Test fun backwardsWalkingReducesTheCumulativeBudget() {
        val o=RouteOdometry();o.rebase(pose(1000,0.0),0.0)
        o.observe(pose(2000,1.0),2000);o.observe(pose(3000,.7),3000)
        assertEquals(.7,o.distance!!,1e-9)
    }
    @Test fun lateralMotionDoesNotConfirmForwardProgress() {
        val o=RouteOdometry();o.rebase(pose(1000,0.0),0.0)
        o.observe(pose(2000,.1,1.0),2000)
        assertEquals(0.0,o.distance!!,1e-9)
    }
    @Test fun newTrackingSessionDoesNotReuseOldCoordinates() {
        val o=RouteOdometry();o.rebase(pose(1000,0.0),0.0)
        assertNull(o.observe(pose(2000,2.0,segment="two"),2000))
        assertNull(o.observe(pose(3000,3.0,segment="two"),3000))
        o.rebase(pose(3000,3.0,segment="two"),2.0)
        assertEquals(2.5,o.observe(pose(4000,3.5,segment="two"),4000)!!,1e-9)
    }
    @Test fun longGapDisablesTheBudgetRatherThanInventingDistance() {
        val o=RouteOdometry();o.rebase(pose(1000,0.0),0.0)
        assertNull(o.observe(pose(6000,2.0),6000))
    }
    @Test fun cumulativeBudgetPreventsRepeatedShortHopsFromSpendingTheSameMeters() {
        val o=RouteOdometry();o.rebase(pose(1000,0.0),0.0)
        o.observe(pose(2000,1.0),2000)
        assertTrue(o.permits(1.5));assertFalse(o.permits(3.0))
        o.observe(pose(3000,1.0),3000)
        assertFalse(o.permits(3.0))
    }
}
