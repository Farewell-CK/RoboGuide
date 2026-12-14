package com.elabrador.mobilenavigation;

import static org.junit.Assert.*;
import java.util.*;
import org.junit.Test;

public class PhoneGridAlignmentTest {
    private static final Map<Integer,Float> COSTS =
            Collections.singletonMap(MapTransform.sourceLookupColor(200, 100, 50), 1f);

    @Test public void cameraFallsInPlannerCellAtAllHeadings() {
        assertEquals(40f, -MapTransform.PHONE_ORIGIN / MapTransform.RESOLUTION, 0f);
        float[] leaf = {1.3f, -2.1f, -.8f, .95f, 200f, 100f, 50f, .9f};
        for (int deg = -180; deg <= 180; deg += 5) {
            MapTransform.Grid g = MapTransform.sourcePlanningGrid(leaf, 1.3f, -2.1f, 0f, 1.3f, -2.1f,
                    (float)Math.toRadians(deg), COSTS, true, true);
            assertEquals(100, g.centerSemanticCost);
            assertEquals(100, g.displayCost[40 * 80 + 40]);
            assertEquals(0f, g.observedForwardMeters, 0f);
        }
    }

    @Test public void hardObstacleAtStartAndInFrontIsNeverErased() {
        float[] leaves = new float[5 * 10 * 8];
        int n = 0;
        for (int y = -2; y <= 7; y++) for (int x = -2; x <= 2; x++) {
            float[] leaf = {x*.2f, y*.2f, -.8f, .95f, 200f, 100f, 50f, .9f};
            System.arraycopy(leaf, 0, leaves, n, 8);
            n += 8;
        }
        MapTransform.Grid g = MapTransform.sourcePlanningGrid(leaves,0,0,0,0,0,0,COSTS,true,true);
        assertTrue(Env.isObstacleCost(g.cost[40*80+40]));
        assertTrue(Env.isObstacleCost(g.cost[45*80+40]));
        assertEquals(1.4f, g.observedForwardMeters, .00001f);
    }

    @Test public void inflationMatchesReferenceOnEdgesUnknownAndMixedCosts() {
        Random random = new Random(927L);
        int[] alphabet = {-1,-1,-1,0,1,20,50,90,91,100};
        for(int size: new int[]{1,2,4,7,15,80}) {
            int[][] source = new int[size][size+1];
            for(int[] row:source) for(int c=0;c<row.length;c++) row[c]=alphabet[random.nextInt(alphabet.length)];
            int[][] actual=LocalPlannerGrid.preprocessSource(source);
            for(int r=0;r<size;r++) for(int c=0;c<=size;c++) {
                int max=0;
                for(int i=Math.max(0,r-3);i<=Math.min(size-1,r+3);i++)
                    for(int j=Math.max(0,c-3);j<=Math.min(size,c+3);j++) max=Math.max(max,source[i][j]);
                int value=source[r][c];
                assertEquals(value<0 ? 50 : value==0 && max>0 ? 20 : max,actual[r][c]);
            }
        }
    }
}
