package com.seaway.guideassistant.naviindoor.core

import org.junit.Assert.*
import org.junit.Test

class ReferenceAreasTest {
    private fun v(i: Int) = List(768) { if (it == i) 1.0 else 0.0 }
    private fun path(distance: Double=1.0)=IndoorPath("r","r","a","b",(0..6).map {
        Waypoint("p$it",it,v(0),0.0,distanceFromPrevious=if(it==0)null else distance)
    })
    @Test fun duplicateViewsBecomeSmallAreasWithoutCollapsingAnEntireStreet() {
        val result=referenceAreas(path())
        assertTrue(result.waypoints.size>=3)
        assertTrue(result.waypoints.any { !it.views.isNullOrEmpty() })
        assertEquals("p6",result.waypoints.last().id)
        assertEquals(6.0,result.waypoints.drop(1).sumOf { it.distanceFromPrevious!! },1e-9)
    }
    @Test fun processingRegionsAgainPreservesEveryViewAndDistance() {
        val once=referenceAreas(path());assertEquals(once,referenceAreas(once))
    }
    @Test fun threeCapturesStillProduceThreeSaveableRegions() {
        assertEquals(3,referenceAreas(path().copy(waypoints=path().waypoints.take(3))).waypoints.size)
    }
    @Test fun markedDoorDecisionAndTheViewBeforeItCannotBeMerged(){
        val base=path();val result=referenceAreas(base.copy(waypoints=base.waypoints.mapIndexed{i,p->p.copy(decision=i==3)}))
        assertTrue(result.waypoints.any{it.id=="p2"});assertTrue(result.waypoints.any{it.id=="p3" && it.decision})
    }
    @Test fun farApartIdenticalFacadesAreKeptSeparate() {
        assertEquals(7,referenceAreas(path(5.0)).waypoints.size)
    }
    @Test fun cornersAndTheViewBeforeThemAreNotMergedAway() {
        val base=path()
        val points=base.waypoints.mapIndexed { i,p -> p.copy(heading=if(i>=3)90.0 else 0.0,turn=if(i==3)Turn.right else Turn.straight) }
        val result=referenceAreas(base.copy(waypoints=points))
        assertTrue(result.waypoints.any { it.id=="p2" })
        assertTrue(result.waypoints.any { it.id=="p3" && it.turn==Turn.right })
    }
    @Test fun aCornerCanBeRecognizedFromItsIncomingViewWithoutChangingItsExitHeading() {
        val point=Waypoint("exit",0,v(1),90.0,Turn.right,views=listOf(WaypointView("approach",v(0),0.0)))
        assertEquals(1.0,waypointSimilarity(v(0),point,0.0),1e-9)
        assertEquals(90.0,point.heading,0.0)
    }
}
