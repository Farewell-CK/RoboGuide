package com.seaway.guideassistant.naviindoor.core
import org.junit.Assert.*
import org.junit.Test
class IndoorLocationTrackerTest {
    private fun v(i:Int)=List(768){if(it==i)1.0 else 0.0}
    private val refs=listOf(LocationReference("one","a","A",v(0)),LocationReference("two","b","B",v(1)))
    private fun geo(state:GeometryState=GeometryState.verified)=mapOf("one" to GeometryEvidence(state,40,30,.4,6))
    @Test fun threeIndependentFramesCanIdentifyAPlaceWithoutReferencePhotos() {
        val t = IndoorLocationTracker()
        assertTrue(t.observe(v(0), refs, emptyMap(), 1000).isEmpty())
        assertTrue(t.observe(v(0), refs, emptyMap(), 1800).isEmpty())
        assertEquals("a", t.observe(v(0), refs, emptyMap(), 2600).single { it.score >= .78 }.reference.nodeId)
    }
    @Test fun lowVisualSimilarityStillBlocksLocation() {
        val t = IndoorLocationTracker()
        repeat(4) { assertTrue(t.observe(v(2), refs, geo(), 1000 + it * 800L).isEmpty()) }
    }
    @Test fun repeatingATimestampCannotCompleteLocalization(){
        val t=IndoorLocationTracker();repeat(4){assertTrue(t.observe(v(0),refs,geo(),1000).isEmpty())}
    }
    @Test fun rejectedAndInsufficientGeometryDoNotResetVisualConfirmation(){
        for(state in listOf(GeometryState.rejected,GeometryState.insufficient)){
            val t=IndoorLocationTracker();repeat(2){assertTrue(t.observe(v(0),refs,geo(state),1000+it*800L).isEmpty())}
            assertEquals("a", t.observe(v(0),refs,geo(state),2600).first().reference.nodeId)
        }
    }
    @Test fun equallyPlausibleRoomsRemainUnconfirmed(){
        val same=refs.map{it.copy(embedding=v(0))};val t=IndoorLocationTracker()
        val local=geo()+mapOf("two" to geo().getValue("one"))
        repeat(4){assertTrue(t.observe(v(0),same,local,1000+it*800L).isEmpty())}
    }
    @Test fun legacyMissingPhotosNeedThreeIndependentHighScoreFrames(){
        val t=IndoorLocationTracker();val local=geo(GeometryState.missing)
        assertTrue(t.observe(v(0),refs,local,1000).isEmpty());assertTrue(t.observe(v(0),refs,local,1800).isEmpty())
        assertEquals("a",t.observe(v(0),refs,local,2600).first().reference.nodeId)
    }
    @Test fun aLongGapRestartsConfirmation(){
        val t=IndoorLocationTracker();t.observe(v(0),refs,geo(),1000)
        assertTrue(t.observe(v(0),refs,geo(),9000).isEmpty())
    }
}
