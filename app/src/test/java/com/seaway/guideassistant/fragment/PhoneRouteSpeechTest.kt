package com.seaway.guideassistant.fragment

import org.junit.Assert.*
import org.junit.Test

class PhoneRouteSpeechTest {
    private val route = PhoneRouteSpeech()
    private fun cue(t: Long, text: String) = route.update(text, false, true, t)
    private val danger = "请停下，前方有近障"

    @Test fun confirmedTurnDoesNotRestartForSmallAngleChangesAndLossStopsItImmediately() {
        assertNull(cue(0, "左转40度"))
        assertNull(cue(200, "左转50度"))
        assertEquals("左转", cue(450, "左转40度"))
        assertNull(cue(490, "左转60度"))
        assertEquals(PhoneRouteSpeech.REPLAN, cue(510, ""))
        assertNull(cue(550, ""))
        assertNull(cue(620, "左转50度"))
        assertNull(cue(740, ""))
    }

    @Test fun noMovementOnShortFlashesOrMissingConfirmation() {
        assertNull(route.update("", false, false, 0))
        assertNull(cue(100, "直走"))
        assertNull(cue(650, "直走"))
        assertEquals(PhoneRouteSpeech.REPLAN, cue(670, ""))
        assertNull(cue(700, "右转20度"))
        assertNull(cue(910, "原地右转90度"))
        assertNull(cue(1100, "原地左转90度"))
        assertNull(cue(1250, ""))
    }

    @Test fun independentDepthAlwaysPreemptsAndRearmsAfterRelease() {
        assertEquals(danger, route.update(danger,true,false,0))
        assertNull(route.update(danger,true,false,50))
        assertNull(cue(100,""))
        assertEquals(danger, route.update(danger,true,true,105))
        assertNull(cue(200,"直走"))
        assertNull(cue(400,"直走"))
        assertEquals("直走",cue(650,"直走"))
        assertEquals(danger,route.update(danger,true,true,660))
        route.reset()
        assertEquals(danger,route.update(danger,true,true,665))
    }

    @Test fun reversedActionOrLongObservationGapCancelsOldMovement() {
        assertNull(cue(0,"原地左转90度"))
        assertNull(cue(210,"原地左转90度"))
        assertEquals("原地左转",cue(460,"原地左转110度"))
        assertEquals("停止",cue(500,"原地右转90度"))
        assertNull(cue(710,"原地右转90度"))
        assertEquals("原地右转",cue(960,"原地右转90度"))
        assertEquals("停止",cue(1960,"原地右转90度"))
    }
}
