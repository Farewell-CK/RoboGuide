package com.elabrador.mobilenavigation;

import java.util.*;
import org.junit.Test;
import static org.junit.Assert.*;

public class IsolatedGoalTest {
    private List<int[]> search(int n, int r, int c, Set<Long> walls) {
        return new AStar(new int[]{0,0},new int[]{r,c},new int[n][n],
                walls,AStar.Heuristic.EUCLIDEAN,3).searching();
    }
    @Test public void cannotCrossIsolatedDiagonalOrSolidWall() {
        Set<Long> walls=new HashSet<>(Arrays.asList(AStar.key(1,2), AStar.key(2,1)));
        assertTrue(search(3,2,2,walls).isEmpty());
        walls.clear();
        for(int x=0;x<20;x++) walls.add(AStar.key(x,15));
        assertTrue(search(20,18,18,walls).isEmpty());
        walls.remove(AStar.key(3,15));
        assertFalse(search(20,18,18,walls).isEmpty());
    }
    @Test public void fallbackRestoresLargeOpenMapAndTinyComponent() {
        assertEquals(80,search(80,79,79,Collections.singleton(AStar.key(0,79))).size());
        assertEquals(1,search(2,0,0,Collections.singleton(AStar.key(0,1))).size());
    }
}
