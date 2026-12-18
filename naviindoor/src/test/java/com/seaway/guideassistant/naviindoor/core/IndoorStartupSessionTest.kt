package com.seaway.guideassistant.naviindoor.core
import org.junit.Assert.*
import org.junit.Test
class IndoorStartupSessionTest {
    private fun v()=List(768){if(it==0)1.0 else 0.0}
    private val refs=listOf(LocationReference("r","n","办公室",v()))
    private fun local(state:GeometryState=GeometryState.verified)=mapOf("r" to GeometryEvidence(state,40,30,.4,6))
    private fun motion(at:Long,x:Double=0.0,steps:Int=0,heading:Double=0.0,segment:String="one")=
        LocalizationMotion(at,steps,heading,VioObservation(at,VioState.tracking,VioPosition(segment,x,0.0,0.0),1.0,0.0,80))
    @Test fun preparingReferencesNeverCountsAsAPositionObservation(){
        val s=IndoorStartupSession()
        assertEquals(StartupState.preparing,s.observe(v(),refs,local(),motion(1000),motion(11000),true).state)
        assertEquals(1,s.observe(v(),refs,local(),motion(12000),motion(12100)).confirmations)
        assertEquals(StartupState.confirming,s.observe(v(),refs,local(),motion(13000),motion(13100)).state)
        assertEquals(StartupState.located,s.observe(v(),refs,local(),motion(14000),motion(14100)).state)
    }
    @Test fun freshFramesDoNotRequireVio(){
        val s=IndoorStartupSession()
        assertEquals(StartupState.confirming,s.observe(v(),refs,local(),LocalizationMotion(1000),LocalizationMotion(1500)).state)
        assertEquals(StartupState.confirming,s.observe(v(),refs,local(),LocalizationMotion(2000),LocalizationMotion(2500)).state)
        assertEquals(StartupState.located,s.observe(v(),refs,local(),LocalizationMotion(3000),LocalizationMotion(3500)).state)
    }
    @Test fun slowFramesCannotAssumeStillnessFromOnlyUnchangedStepCount(){
        val s=IndoorStartupSession()
        val result=s.observe(v(),refs,local(),LocalizationMotion(1000,heading=0.0),LocalizationMotion(6000,heading=0.0))
        assertEquals(StartupState.slow,result.state);assertTrue(result.candidates.isEmpty())
    }
    @Test fun provenStationarySlowFramesCanCompleteThreeIndependentConfirmations(){
        val s=IndoorStartupSession()
        val first=s.observe(v(),refs,local(),motion(1000),motion(7500))
        assertEquals(StartupState.confirming,first.state);assertTrue(first.stationaryExtension)
        val second=s.observe(v(),refs,local(),motion(8000),motion(14500))
        assertEquals(StartupState.confirming,second.state)
        assertEquals(StartupState.located,s.observe(v(),refs,local(),motion(15000),motion(21500)).state)
    }
    @Test fun aSlowFrameAfterWalkingCannotLocalizeTheOldPlace(){
        val s=IndoorStartupSession()
        assertEquals(StartupState.moved,s.observe(v(),refs,local(),motion(1000),motion(6000,1.0,2)).state)
        assertEquals(1,s.observe(v(),refs,local(),motion(7000,1.0,2),motion(7500,1.0,2)).confirmations)
    }
    @Test fun changingTheViewDuringASlowRequestRequiresAFreshImage(){
        val result=IndoorStartupSession().observe(v(),refs,local(),motion(1000),motion(6000,heading=30.0))
        assertEquals(StartupState.slow,result.state)
    }
    @Test fun aVioResetCannotProveStillness(){
        val result=IndoorStartupSession().observe(v(),refs,local(),motion(1000),motion(6000,segment="two"))
        assertEquals(StartupState.slow,result.state)
    }
    @Test fun veryOldFramesAreDiscardedEvenWhenThePhoneStayedStill(){
        val result=IndoorStartupSession().observe(v(),refs,local(),motion(1000),motion(10000))
        assertEquals(StartupState.slow,result.state)
    }
    @Test fun walkingBetweenTwoOtherwiseValidFramesRestartsConfirmation(){
        val s=IndoorStartupSession();s.observe(v(),refs,local(),motion(1000),motion(1500))
        assertEquals(1,s.observe(v(),refs,local(),motion(2000,1.0,2),motion(2500,1.0,2)).confirmations)
        assertEquals(StartupState.confirming,s.observe(v(),refs,local(),motion(3000,1.0,2),motion(3500,1.0,2)).state)
        assertEquals(StartupState.located,s.observe(v(),refs,local(),motion(4000,1.0,2),motion(4500,1.0,2)).state)
    }
    @Test fun aSlowStationaryFrameCanContributeWithoutGeometry(){
        val result=IndoorStartupSession().observe(v(),refs,local(GeometryState.rejected),motion(1000),motion(6000))
        assertEquals(StartupState.confirming,result.state);assertTrue(result.candidates.isEmpty())
    }
    @Test fun futureCaptureTimestampsAreRejected(){
        val result=IndoorStartupSession().observe(v(),refs,local(),motion(2000),motion(1000))
        assertEquals(StartupState.slow,result.state)
    }
    @Test fun evenAFreshFrameIsRejectedAfterLargeMeasuredMovement(){
        val result=IndoorStartupSession().observe(v(),refs,local(),motion(1000),motion(1800,1.0))
        assertEquals(StartupState.moved,result.state)
    }
}
