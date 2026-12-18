package com.seaway.guideassistant.naviindoor.core
import org.junit.Assert.*
import org.junit.Test
class NavigationAnnouncementPolicyTest {
    @Test fun turnAndStopInterruptRecentStraightCueWithoutLongCooldown() {
        val p = NavigationAnnouncementPolicy()
        assertTrue(p.shouldSpeak("直行", 1000))
        assertTrue(p.shouldSpeak("前方右转", 1800))
        assertTrue(p.shouldSpeak("右转", 2600))
        assertTrue(p.shouldSpeak("请停下，正在定位", 3400))
    }
    @Test fun constantFrameUpdatesDoNotRepeatInstructions() {
        val p = NavigationAnnouncementPolicy()
        assertTrue(p.shouldSpeak("直行", 1000))
        for (at in 1800L..30000L step 800) assertFalse(p.shouldSpeak("直行", at))
        assertTrue(p.shouldSpeak("直行", 31000))
    }
    @Test fun arrivalIsSpokenOnceUntilReset() {
        val p = NavigationAnnouncementPolicy()
        assertTrue(p.shouldSpeak("到达目的地", 1000)); assertFalse(p.shouldSpeak("到达目的地", 1_000_000))
        p.reset(); assertTrue(p.shouldSpeak("到达目的地", 1_000_001))
    }
    @Test fun turnCueCanRepeatAfterTenSecondsAndPreTurnAfterFifteen() {
        val p = NavigationAnnouncementPolicy()
        assertTrue(p.shouldSpeak("右转", 1000)); assertFalse(p.shouldSpeak("右转", 10999)); assertTrue(p.shouldSpeak("右转", 11000))
        assertTrue(p.shouldSpeak("前方右转", 12000)); assertFalse(p.shouldSpeak("前方右转", 26999)); assertTrue(p.shouldSpeak("前方右转", 27000))
    }
}
