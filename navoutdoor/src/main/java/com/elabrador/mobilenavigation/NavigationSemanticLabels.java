package com.elabrador.mobilenavigation;

/** Connects the checkpoint's navigation labels to the existing semantic map's color/cost table. */
final class NavigationSemanticLabels {
    private static final int[] TO_MAPILLARY = {
            6, 55, 52, 30, 3, 29, 19, 6, 6, 15, 13, 23, 11, 25, 27
    };

    private NavigationSemanticLabels() {}

    static void toMapillary(int[] navigationMask, int[] mapillaryMask) {
        for (int i = 0; i < navigationMask.length; i++) {
            int label = navigationMask[i];
            // Door and stairs have no Mapillary IDs. Use the wall cost for both.
            mapillaryMask[i] = label >= 0 && label < TO_MAPILLARY.length
                    ? TO_MAPILLARY[label] : -1;
        }
    }
}
