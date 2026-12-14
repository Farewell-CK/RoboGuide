package com.elabrador.mobilenavigation;

/** Source-compatible target projection with pedestrian-safe obstacle inflation. */
final class LocalPlannerGrid {
    static final int SAFETY_RADIUS_CELLS = 3;
    static final int SAFETY_COST = 20;

    private LocalPlannerGrid() {}
    static final class Target { final int row,col; Target(int row,int col){this.row=row;this.col=col;} }
    static Target boundaryTarget(int rows,int cols,float locRow,float locCol,float dirRow,float dirCol){
        float len=(float)Math.hypot(dirRow,dirCol); if(len<1e-6f) throw new IllegalArgumentException("Target direction has near-zero length.");
        dirRow/=len; dirCol/=len; float best=Float.POSITIVE_INFINITY;
        if(Math.abs(dirCol)>1e-6f){float t=dirCol>0?((cols-1)-locCol)/dirCol:(0-locCol)/dirCol;if(t>0)best=Math.min(best,t);}
        if(Math.abs(dirRow)>1e-6f){float t=dirRow>0?((rows-1)-locRow)/dirRow:(0-locRow)/dirRow;if(t>0)best=Math.min(best,t);}
        if(!Float.isFinite(best)) throw new IllegalArgumentException("Direction does not reach map boundary.");
        int row=Math.max(0,Math.min(rows-1,pythonRound(locRow+dirRow*best))); int col=Math.max(0,Math.min(cols-1,pythonRound(locCol+dirCol*best))); return new Target(row,col);
    }
    static int[][] preprocess(int[][] source){
        int rows=source.length,cols=source[0].length; int[][] result=new int[rows][cols];
        boolean[][] occupied=new boolean[rows][cols];
        for(int r=0;r<rows;r++)for(int q=0;q<cols;q++)
            occupied[r][q]=source[r][q]>0;

        // Exact source behavior: cv2.dilate(..., RECT(7,7)) followed by assigning
        // cost 20 only to newly occupied cells. This is a traversable warning band,
        // not an extra hard obstacle layer.
        for(int r=0;r<rows;r++)for(int q=0;q<cols;q++){
            boolean nearObstacle=false;
            for(int dr=-SAFETY_RADIUS_CELLS;dr<=SAFETY_RADIUS_CELLS && !nearObstacle;dr++)
                for(int dq=-SAFETY_RADIUS_CELLS;dq<=SAFETY_RADIUS_CELLS;dq++){
                    int rr=r+dr,qq=q+dq;
                    if(rr>=0&&rr<rows&&qq>=0&&qq<cols&&occupied[rr][qq]){
                        nearObstacle=true; break;
                    }
                }
            if(source[r][q]>0) result[r][q]=source[r][q];
            else if(nearObstacle) result[r][q]=SAFETY_COST;
            else result[r][q]=0;
            if(source[r][q]<0) result[r][q]=50;
        }
        return result;
    }

    static int[][] preprocessSource(int[][] source) {
        int rows = source.length, cols = source[0].length;
        int[][] horizontal = new int[rows][cols], out = new int[rows][cols];
        // A rectangular maximum is separable. Apply unknown/zero rules only
        // after both passes so an unknown cell cannot propagate a cost of 50.
        for (int r = 0; r < rows; r++) {
            int[] line = source[r];
            for (int c = 0; c < cols; c++) {
                int best = 0, end = Math.min(c + SAFETY_RADIUS_CELLS, cols - 1);
                for (int k = Math.max(c - SAFETY_RADIUS_CELLS, 0); k <= end; k++)
                    best = Math.max(best, line[k]);
                horizontal[r][c] = best;
            }
        }
        for (int r = 0; r < rows; r++) {
            int first = Math.max(r - SAFETY_RADIUS_CELLS, 0);
            int last = Math.min(r + SAFETY_RADIUS_CELLS, rows - 1);
            for (int c = 0; c < cols; c++) {
                int cost = source[r][c];
                if (cost < 0) { out[r][c] = 50; continue; }
                int best = 0;
                for (int k = first; k <= last; k++) best = Math.max(best, horizontal[k][c]);
                out[r][c] = cost == 0 && best > 0 ? SAFETY_COST : best;
            }
        }
        return out;
    }

    /** Python 3 round() uses ties-to-even, unlike Java Math.round(). */
    static int pythonRound(float value) { return (int)Math.rint(value); }
}
