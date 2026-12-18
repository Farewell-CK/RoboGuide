package com.seaway.guideassistant.naviindoor.core
import org.junit.Assert.*
import org.junit.Test
import kotlin.math.sqrt
class IndoorEnhancedNavigationTest {
    private fun v(i:Int)=List(768){if(it==i)1.0 else 0.0}
    private fun mix(i:Int,score:Double)=List(768){when(it){i->score;700->sqrt(1-score*score);else->0.0}}
    private fun points()=(0..8).map{Waypoint("p$it",it,v(it),0.0)}
    private fun pose(at:Long,x:Double)=VioObservation(at,VioState.tracking,VioPosition("walk",x,0.0,0.0),1.0,0.0,80)
    private fun geo(i:Int,state:GeometryState=GeometryState.verified)=mapOf(i to GeometryEvidence(state,40,32,.4,6,"p$i"))
    private fun session(points:List<Waypoint> = points())=NavigationSession(IndoorPath("r","r","a","b",points),"电梯").apply{orient(0.0)}
    private fun start(s:NavigationSession){s.observe(v(0),1000,0,0.0,pose(1000,0.0),geo(0));assertEquals(1,s.observe(v(0),1800,0,0.0,pose(1800,0.0),geo(0)).target)}
    @Test fun strongImagesAndOldStepsCannotPullAStationaryIndoorUserAhead(){
        val s=session();start(s)
        repeat(7){val at=2600+it*800L;assertEquals(1,s.observe(v(3),at,30,0.0,pose(at,0.0),geo(3)).target)}
    }
    @Test fun consecutiveVisualFramesAndMovementAdvanceWithoutAnyBackgroundResult(){
        val s=session();start(s)
        assertEquals(1,s.observeRoute(mix(1,.88),2600,4,0.0,pose(2600,.4)).target)
        assertEquals(2,s.observeRoute(mix(1,.89),3400,4,0.0,pose(3400,.6)).target)
    }
    @Test fun decisionDoorKeepsItsHighThresholdAndCannotBeSkipped(){
        val s=session(points().mapIndexed{i,p->p.copy(decision=i==1)});start(s)
        repeat(4){val at=2600+it*800L;assertEquals(1,s.observe(mix(1,.77),at,5,0.0,pose(at,2.0),geo(1)).target)}
        repeat(4){val at=6600+it*800L;assertEquals(1,s.observe(v(3),at,10,0.0,pose(at,3.0),geo(3)).target)}
    }
    @Test fun strictIndoorWindowCannotJumpAcrossAnUnconfirmedCorner(){
        val s=session(points().mapIndexed{i,p->p.copy(turn=if(i==2)Turn.right else Turn.straight,heading=if(i>=2)90.0 else 0.0)})
        start(s)
        repeat(5){val at=2600+it*800L;assertEquals(1,s.observe(v(3),at,10,90.0,pose(at,3.0),geo(3)).target)}
    }
    @Test fun ordinarySmallSkipStillNeedsThreeFramesAndRealDisplacement(){
        val s=session();start(s)
        assertEquals(1,s.observe(v(3),2600,5,0.0,pose(2600,2.0),geo(3)).target)
        assertEquals(1,s.observe(v(3),3400,5,0.0,pose(3400,2.0),geo(3)).target)
        assertEquals(4,s.observe(v(3),4200,5,0.0,pose(4200,2.0),geo(3)).target)
    }
    @Test fun acceptingOnePointDoesNotResetTheSessionDistanceBudget(){
        val points=points().mapIndexed{i,p->p.copy(distanceFromPrevious=if(i==0)null else 2.0)}
        val s=session(points);start(s)
        s.observe(v(1),2600,2,0.0,pose(2600,1.5),geo(1));assertEquals(2,s.observe(v(1),3400,2,0.0,pose(3400,1.5),geo(1)).target)
        repeat(5){val at=4200+it*800L;assertEquals(2,s.observe(v(2),at,20,0.0,pose(at,2.7),geo(2)).target)}
    }
    @Test fun incomingCornerViewDoesNotCompleteTheTurn(){
        val points=points().mapIndexed{i,p->p.copy(heading=if(i>=1)90.0 else 0.0,turn=if(i==1)Turn.right else Turn.straight,
            distanceFromPrevious=if(i==0)null else 1.5,views=if(i==1)listOf(WaypointView("approach",v(20),0.0)) else null)}
        val s=session(points);start(s)
        s.observe(v(20),2600,2,0.0,pose(2600,1.5),geo(1))
        val incoming=s.observe(v(20),3400,2,0.0,pose(3400,1.5),geo(1))
        assertEquals(1,incoming.target);assertEquals(OutdoorGuideMode.turnNow,incoming.guideMode)
        assertEquals(OutdoorGuideMode.turnNow,s.observe(v(20),4200,2,45.0,pose(4200,1.5),geo(1)).guideMode)
        s.observe(v(1),5000,2,90.0,pose(5000,1.5),geo(1))
        assertEquals(2,s.observe(v(1),5800,2,90.0,pose(5800,1.5),geo(1)).target)
    }
    @Test fun measuredCornerWithOnlyAnOutgoingPhotoCanCueBeforeUserTurns() {
        val points = points().mapIndexed { i, p -> p.copy(
            heading = if (i >= 1) 90.0 else 0.0,
            turn = if (i == 1) Turn.right else Turn.straight,
            distanceFromPrevious = if (i > 0) 2.0 else null)
        }
        val s = session(points); start(s)
        val approaching = s.observeRoute(v(0), 2600, 1, 0.0, pose(2600, .8))
        assertEquals("前方右转", approaching.text)
        val atCorner = s.observeRoute(v(0), 3400, 2, 0.0, pose(3400, 1.7))
        assertEquals(1, atCorner.target)
        assertEquals("右转", atCorner.text)
        val turned = s.observeRoute(v(1), 4200, 2, 90.0, pose(4200, 1.7))
        assertEquals(1, turned.target)
        assertEquals("正在确认转后位置", turned.text)
        assertEquals(2, s.observeRoute(v(1), 5000, 2, 90.0, pose(5000, 1.7)).target)
    }

    @Test fun endpointNeedsItsOwnThreeFreshHighScoreFrames(){
        val s=session(points().take(2));start(s)
        repeat(3){val at=2600+it*800L;assertEquals(NavigationPhase.navigating,s.observe(mix(1,.79),at,2,0.0,pose(at,.4),geo(1)).phase)}
        assertEquals(NavigationPhase.navigating,s.observe(v(1),5000,2,0.0,pose(5000,.4),geo(1)).phase)
        assertEquals(NavigationPhase.navigating,s.observe(v(1),5800,2,0.0,pose(5800,.4),geo(1,GeometryState.rejected)).phase)
        assertEquals(NavigationPhase.arrived,s.observe(v(1),6600,2,0.0,pose(6600,.4),geo(1,GeometryState.rejected)).phase)
    }
    @Test fun geometryRejectionAloneDoesNotTriggerLegacyCameraSwitch(){
        val s=session()
        repeat(5){val at=1000+it*800L;assertFalse(s.tryLegacyCapture(s.observe(v(0),at,0,0.0,pose(at,0.0),geo(0,GeometryState.rejected))))}
        assertEquals(RouteCaptureMode.native,s.captureMode)
    }
    @Test fun oldCameraCompatibilityStillAppliesToPersistentlyLowCoarseScores(){
        val s=session();var switched=false
        repeat(4){val at=1000+it*800L;switched=s.tryLegacyCapture(s.observe(v(700),at,0,0.0,pose(at,0.0),geo(0,GeometryState.rejected)))}
        assertTrue(switched);assertEquals(RouteCaptureMode.flutterMedium,s.captureMode)
    }
    @Test fun relocalizationCannotBypassAnUnconfirmedCorner(){
        val s=session(points().mapIndexed { i,p -> if (i == 1) p.copy(turn = Turn.right, heading = 90.0) else p });start(s);s.confirmPosition()
        repeat(4){val at=2600+it*800L;assertEquals(1,s.observe(v(1),at,0,0.0,pose(at,0.0),geo(1,GeometryState.rejected)).target)}
    }
    @Test fun missingLegacyPhotographsPermitOnlyConservativeSequentialProgress(){
        val s=session();start(s)
        repeat(4){val at=2600+it*800L;assertEquals(1,s.observe(v(3),at,8,0.0,null,geo(3,GeometryState.missing)).target)}
        s.observe(v(1),6600,8,0.0,null,geo(1,GeometryState.missing));s.observe(v(1),7400,8,0.0,null,geo(1,GeometryState.missing))
        assertEquals(2,s.observe(v(1),8200,8,0.0,null,geo(1,GeometryState.missing)).target)
    }
    @Test fun repeatedDistinctiveEarlierViewsCanCorrectAnOverestimatedPosition(){
        val s=session();start(s);var at=1800L
        for(i in 1..4)repeat(2){at+=800;s.observe(v(i),at,i,0.0,pose(at,i*.5),geo(i))}
        assertEquals(5,s.target)
        var result:NavigationUpdate?=null
        repeat(5){at+=800;result=s.observe(v(1),at,4,0.0,pose(at,2.0),geo(1)+geo(4,GeometryState.rejected))}
        assertEquals(2,result!!.target)
    }
    @Test fun interruptionDiscardsPendingVisualConfirmations(){
        val s=session();start(s)
        s.observe(v(1),2600,2,0.0,pose(2600,.4),geo(1));s.interrupt()
        assertEquals(1,s.observe(v(1),3400,2,0.0,pose(3400,.4),geo(1)).target)
    }
}
