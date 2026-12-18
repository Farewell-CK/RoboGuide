package com.elabrador.mobilenavigation;

/** Time limits for pending camera observations and inputs already available to the planner. */
final class SemanticObservationPolicy {
    // Original acquisition age for the D455f and glasses paths and for unfused phone observations.
    static final long SWIN_MAP_MAX_MILLIS=10000;
    static final long PHONE_MAP_LIFE_MILLIS = 60_000;
    static final long PHONE_SEARCH_INPUT_LIFE_MILLIS = 10_000;

    static boolean phoneMapUsable(long readyAt, long now) {
        return readyAt >= 0 && now >= readyAt && now - readyAt < PHONE_MAP_LIFE_MILLIS;
    }

    static boolean phoneSearchInputUsable(long receivedAt, long now) {
        return receivedAt >= 0 && now >= receivedAt && now - receivedAt < PHONE_SEARCH_INPUT_LIFE_MILLIS;
    }
    static boolean usable(FrameEvidence frame,long now) {
        if(frame==null)return false;long age=frame.ageMillis(now);
        return age>=0 && age<SWIN_MAP_MAX_MILLIS;
    }
}
